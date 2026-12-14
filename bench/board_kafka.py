"""The board's Kafka test (docs/BOARD_DESIGN.md §9): kill the board reader in the middle of a lecture, then replay.

Runs against whatever broker is on KAFKA_BOOTSTRAP; use an EMPTY one with its own storage, so no lecture is touched.
The board reader is the real process (python -m board.board_reader) and the sink's own apply_record writes the
database; only the source is replaced by SLOTS keyframes of the 8 Feb recording, one every PACE_S seconds.

  1. kill: the reader process is killed twice while a picture is being read, and started again
  2. flush, the final pictures are chosen and the other files deleted
  3. replay: the group's offsets are set back to 0 and everything is read again, with those files gone
Pass: every slot once in the database after 1-2, and the database unchanged by 3.

    .venv\\Scripts\\python -m bench.board_kafka
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from kafka import KafkaConsumer, TopicPartition
from kafka.structs import OffsetAndMetadata

from common import schemas
from common.config import FRAMES_DIR, GROUP_BOARD, TOPIC_BOARD_FRAMES, TOPIC_BOARD_TEXT, load
from common.kafka_utils import make_producer, send_and_wait
from storage.db import connect_writer
from storage.db_sink import apply_record

FEB = Path("data/frames/k1_0208")
VID, FIRST, SLOTS, PACE_S, KILL_AT = "board_kafka_test", 60, 30, 3.0, (6, 14)


def reader_process() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", "board.board_reader"], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def kill(p: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, check=False)
    p.wait()


class Text:
    """Everything on board_text, applied to the database the way the sink does."""

    def __init__(self, settings, conn) -> None:
        self.c = KafkaConsumer(bootstrap_servers=settings.kafka_bootstrap, group_id=None, enable_auto_commit=False,
                               auto_offset_reset="earliest", isolation_level="read_committed")
        tps = [TopicPartition(TOPIC_BOARD_TEXT, p) for p in self.c.partitions_for_topic(TOPIC_BOARD_TEXT)]
        self.c.assign(tps)
        self.c.seek_to_beginning(*tps)
        self.conn, self.records, self.outcomes = conn, [], {}

    def poll(self) -> None:
        for batch in self.c.poll(timeout_ms=500).values():
            for r in batch:
                p = schemas.decode(r.value, "board.v1")
                self.records.append(p)
                o = apply_record(self.conn, r.topic, r.value, r.partition, r.offset, r.key, 1, 30_000)
                self.outcomes[o] = self.outcomes.get(o, 0) + 1

    def until(self, done, timeout: float) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            self.poll()
            if done(self.records):
                return True
        return False


def database(conn) -> list:
    return [tuple(r) for r in conn.execute("SELECT slot, text, new_text, reason, final FROM board ORDER BY slot")]


def main() -> int:
    settings = load()
    folder = FRAMES_DIR / VID
    if folder.exists():
        raise SystemExit(f"{folder} exists: remove it first")
    pictures = sorted(FEB.glob("*.webp"))[FIRST:FIRST + SLOTS]
    folder.mkdir(parents=True)
    producer = make_producer(settings, "board-test-source")
    conn = connect_writer(Path(tempfile.mkdtemp()) / "board_test.db")
    text = Text(settings, conn)
    process, kills, report = reader_process(), list(KILL_AT), {}
    now = int(time.time() * 1000)
    try:
        for slot, picture in enumerate(pictures):
            path = folder / f"{slot:04d}.webp"
            shutil.copyfile(picture, path)
            frame = {"schema": "frame.v1", "type": "slot", "video_id": VID, "session_start": now, "event_ts": now,
                     "slot": slot, "t": slot * 10.0, "state": "keyframe", "page": 1 + slot // 10,
                     "path": f"dashboard/static/frames/{VID}/{path.name}",
                     "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "width": 942, "height": 606,
                     "changed": 0.1, "forced": False}
            send_and_wait(producer, TOPIC_BOARD_FRAMES, schemas.encode("frame.v1", frame), key=VID)
            text.until(lambda _: False, PACE_S)
            read = {p["slot"] for p in text.records if p["type"] == "slot"}
            if kills and len(read) >= kills[0]:
                kill(process)
                print(f"killed the reader after {len(read)} slots were out, {slot + 1} in", flush=True)
                kills.pop(0)
                process = reader_process()
        flush = {"schema": "frame.v1", "type": "flush", "video_id": VID, "session_start": now, "event_ts": now,
                 "last_slot": len(pictures) - 1}
        send_and_wait(producer, TOPIC_BOARD_FRAMES, schemas.encode("frame.v1", flush), key=VID)
        while kills:                                           # the reader was slower than the source
            text.until(lambda r: len({p["slot"] for p in r if p["type"] == "slot"}) >= kills[0], 300)
            kill(process)
            print(f"killed the reader at {kills.pop(0)} slots out, with everything sent", flush=True)
            process = reader_process()
        assert text.until(lambda r: any(p["type"] == "pictures" for p in r), 900), "no pictures record"
        time.sleep(3)
        text.poll()
        kill(process)
        slots = [p["slot"] for p in text.records if p["type"] == "slot"]
        before = database(conn)
        report |= {"slots_sent": len(pictures), "kills": len(KILL_AT), "records_out": len(slots),
                   "duplicates_out": len(slots) - len(set(slots)), "lost": sorted(set(range(len(pictures))) - set(slots)),
                   "rows": len(before), "read": sum(bool(r[1]) for r in before),
                   "superseded": sum(r[3] == "skipped_superseded" for r in before),
                   "reader_down": sum(r[3] == "reader_down" for r in before),
                   "final": sum(r[4] for r in before),
                   "files_kept": len(list(folder.glob("[0-9][0-9][0-9][0-9].webp")))}
        print(json.dumps(report), flush=True)

        c = KafkaConsumer(bootstrap_servers=settings.kafka_bootstrap, group_id=GROUP_BOARD, enable_auto_commit=False)
        parts = [TopicPartition(TOPIC_BOARD_FRAMES, p) for p in c.partitions_for_topic(TOPIC_BOARD_FRAMES)]
        time.sleep(12)                                         # the killed member leaves the group
        c.assign(parts)
        c.commit({tp: OffsetAndMetadata(0, None, -1) for tp in parts})
        c.close()
        n = len(text.records)
        process = reader_process()
        assert text.until(lambda r: any(p["type"] == "pictures" for p in r[n:]), 900), "the replay did not finish"
        again = text.records[n:]
        kill(process)
        report |= {"replayed": len(again), "replay_missing_files": sum(p.get("reason") == "missing_file" for p in again),
                   "database_unchanged": database(conn) == before, "outcomes": text.outcomes,
                   "same_final_pictures": [p["final_slots"] for p in text.records if p["type"] == "pictures"]}
        first, *rest = report["same_final_pictures"]
        report["same_final_pictures"] = all(r == first for r in rest)
    finally:
        kill(process)
        shutil.rmtree(folder)
    report["pass"] = bool(not report["lost"] and report["rows"] == len(pictures) and report["database_unchanged"]
                          and report["duplicates_out"] <= len(KILL_AT))
    Path("bench/results/board_kafka.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
