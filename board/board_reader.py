"""Board reader (docs/BOARD_DESIGN.md §6): board_frames -> local vision model -> board_text.

  * Group board-readers, raw bytes, read_committed, one record per poll; the commit protocol of the transcription
    worker (§6.3): the output is acknowledged, then exactly offset + 1 is committed; a failed produce exits.
    At most one duplicate per crash; the sink keeps the first (lecture, slot).
  * Every input slot gives exactly one board.v1 record on the same partition number, in order. "same", "off" and
    the no-picture states pass straight through, so board_text keeps up with time.
  * Keyframes: one call to Ollama (board/reader.py). Backlog rule: when the next keyframe is already waiting in the
    topic and its picture contains this one (board/keyframes.same_page_later, scrolls included), this one is not read
    (reason skipped_superseded): it shows nothing the later one lacks. Live, this keeps the reader near real time
    however slow the model is.
  * new_text: the lines not in any earlier reading of the same page, LaTeX layout ignored (code, not the model). The
    lines of each page are rebuilt from board_text on every partition assignment, so a restart does not repeat lines.
  * The lecture's flush: the final pictures are chosen (board/keyframes.final_pictures: no later keyframe contains
    them), published as a board.v1 "pictures" record, and only then are the other keyframe files deleted (owner's
    decision, 9 Dec: keep only each page's final picture). Each final picture also gets a copy cropped to its
    writing (<slot>.crop.webp, kf.crop_path) for the notes; the original stays as it was saved, so a replay
    chooses the same finals and frame.v1's sha256 still matches.
  * Fallbacks (B7): Ollama down or too slow -> reader "none", reason reader_down; the picture stays attached.
    A picture file that cannot be opened -> reason missing_file (after the clean-up a replay finds it deleted).

    .venv\\Scripts\\python -m board.board_reader
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from kafka import ConsumerRebalanceListener, KafkaConsumer, TopicPartition
from PIL import Image, UnidentifiedImageError

from board import keyframes as kf
from board import reader
from common import schemas
from common.config import FRAMES_DIR, GROUP_BOARD, ROOT, TOPIC_BOARD_FRAMES, TOPIC_BOARD_TEXT, load
from common.kafka_utils import (EXIT_PRODUCE_FAILED, ProduceFailed, commit_record, make_consumer, make_producer,
                                poll_one, send_and_wait, send_to_dlq)
from common.log import JsonLog

PEEK_MAX = 30
NOT_SHOWN = ("not_board", "empty")


def now_ms() -> int:
    return int(time.time() * 1000)


def slot_record(frame: dict, text: str = "", new_text: str = "", model: str = "none", reason: str | None = None,
                read_ms: float | None = None) -> dict:
    out = {"schema": "board.v1", "type": "slot", "video_id": frame["video_id"], "slot": frame["slot"],
           "t": frame["t"], "page": frame.get("page"), "path": frame.get("path"), "text": text,
           "new_text": new_text, "reader": model, "reason": reason, "created_ts": now_ms()}
    if read_ms is not None:
        out["read_ms"] = read_ms
    return out


def choose_finals(video_id: str, frames_dir: Path = FRAMES_DIR,
                  not_board: frozenset | set = frozenset()) -> tuple[list[int], list[Path]]:
    """(final slots, files to delete) for a lecture's saved keyframes. Pictures the reader found not to be the board
    (faces, the participant list, an empty page) are never shown, so they are deleted too."""
    files = sorted((frames_dir / video_id).glob("[0-9][0-9][0-9][0-9].webp"))
    pages, keep, delete = [], [], []
    for path in files:
        if int(path.stem) in not_board:
            delete.append(path)
            continue
        try:
            with Image.open(path) as image:
                pages.append(kf.Page.of(image))
            keep.append(path)
        except (OSError, UnidentifiedImageError):
            continue
    finals = kf.final_pictures(pages)
    final_slots = [int(p.stem) for p, f in zip(keep, finals) if f]
    delete += [p for p, f in zip(keep, finals) if not f]
    return final_slots, delete


CROP_GAIN = 0.85          # crop only when the writing fills less than this share of the picture


def crop_final(path: Path) -> bool:
    """Write path's cropped copy (blank board around the writing removed) when that saves enough; True if written."""
    try:
        with Image.open(path) as image:
            image.load()
            box = kf.ink_box(image)
            if not box or (box[2] - box[0]) * (box[3] - box[1]) > CROP_GAIN * image.width * image.height:
                return False
            out = kf.crop_path(path)
            part = out.with_name(out.name + ".part")
            image.crop(box).save(part, "WEBP", quality=80)
        part.replace(out)
        return True
    except (OSError, UnidentifiedImageError):
        return False


def contains(later: dict, earlier: dict) -> bool:
    try:
        with Image.open(ROOT / earlier["path"]) as a, Image.open(ROOT / later["path"]) as b:
            return kf.same_page_later(a, b)
    except (OSError, UnidentifiedImageError, KeyError):
        return False


class BoardReader:
    def __init__(self, settings, log, model: str = reader.DEFAULT_MODEL) -> None:
        self.settings, self.log, self.model = settings, log, model
        self.consumer: KafkaConsumer | None = None
        self.producer = None
        self.page_text: dict[tuple[str, int], str] = {}       # (video_id, page) -> every line read on it so far
        self.not_board: dict[str, set[int]] = {}               # video_id -> slots whose picture is not the board
        self.peeker: KafkaConsumer | None = None

    # ------------------------------------------------------------------ rebuild
    def rebuild(self, partitions: list[int]) -> None:
        if not partitions:
            return
        tps = [TopicPartition(TOPIC_BOARD_TEXT, p) for p in partitions]
        replay = KafkaConsumer(bootstrap_servers=self.settings.kafka_bootstrap, client_id="board-reader-rebuild",
                               group_id=None, enable_auto_commit=False, isolation_level="read_committed")
        count = 0
        try:
            replay.assign(tps)
            replay.seek_to_beginning(*tps)
            ends = replay.end_offsets(tps)
            while any(replay.position(tp) < ends[tp] for tp in tps):
                for batch in replay.poll(timeout_ms=1000).values():
                    for r in batch:
                        try:
                            p = schemas.decode(r.value, "board.v1")
                        except schemas.ContractError:
                            continue
                        if p.get("reason") in NOT_SHOWN:
                            self.not_board.setdefault(p["video_id"], set()).add(p["slot"])
                        if p["type"] == "slot" and p.get("page") and p["new_text"]:
                            key = (p["video_id"], p["page"])
                            self.page_text[key] = f"{self.page_text.get(key, '')}\n{p['new_text']}".strip()
                            count += 1
        finally:
            replay.close()
        self.log.info("pages_rebuilt", partitions=partitions, readings=count)

    # ------------------------------------------------------------------ backlog rule
    def superseded(self, record, frame: dict) -> bool:
        """A later keyframe of the same lecture and page is already waiting in this partition."""
        tp = TopicPartition(record.topic, record.partition)
        end = self.consumer.end_offsets([tp])[tp]
        if end <= record.offset + 1:
            return False
        if self.peeker is None:
            self.peeker = KafkaConsumer(bootstrap_servers=self.settings.kafka_bootstrap, group_id=None,
                                        client_id="board-reader-peek", enable_auto_commit=False,
                                        isolation_level="read_committed")
        self.peeker.assign([tp])
        self.peeker.seek(tp, record.offset + 1)
        seen = 0
        while seen < PEEK_MAX and self.peeker.position(tp) < end:
            batch = self.peeker.poll(timeout_ms=500).get(tp, [])
            if not batch:
                break
            for r in batch:
                seen += 1
                try:
                    later = schemas.decode(r.value, "frame.v1")
                except schemas.ContractError:
                    continue
                if later["video_id"] != frame["video_id"] or later["type"] != "slot":
                    continue
                if later["state"] == "keyframe":
                    return contains(later, frame)
                if later["state"] in ("off", "hidden", "minimised", "closed"):
                    return False
        return False

    # ------------------------------------------------------------------ one record
    def handle(self, record) -> None:
        try:
            frame = schemas.decode(record.value, "frame.v1")
            if record.key is not None and record.key.decode("utf-8", "replace") != frame["video_id"]:
                raise schemas.ContractError("record key does not match video_id")
        except schemas.ContractError as exc:
            send_to_dlq(self.producer, "board-reader", record, str(exc), log=self.log)
            return
        if frame["type"] == "flush":
            out = self.finish(frame)
        elif frame["state"] != "keyframe":
            out = slot_record(frame, reason=frame["state"])
        elif self.superseded(record, frame):
            out = slot_record(frame, reason="skipped_superseded")
        else:
            out = self.read(frame)
        send_and_wait(self.producer, TOPIC_BOARD_TEXT, schemas.encode("board.v1", out), key=frame["video_id"],
                      partition=record.partition)
        if frame["type"] == "flush":
            self.clean_up(frame["video_id"], out["final_slots"])
        self.log.info("board", video_id=frame["video_id"], slot=frame.get("slot"), type=out["type"],
                      reason=out.get("reason"), read_ms=out.get("read_ms"),
                      new_lines=len(out.get("new_text", "").splitlines()) if out["type"] == "slot" else None,
                      finals=len(out.get("final_slots", [])) if out["type"] == "pictures" else None)

    def read(self, frame: dict) -> dict:
        path = ROOT / frame["path"]
        if not path.is_file():
            return slot_record(frame, reason="missing_file")
        r = reader.read(path, model=self.model)
        if r.reason:
            if r.reason in NOT_SHOWN:
                self.not_board.setdefault(frame["video_id"], set()).add(frame["slot"])
            return slot_record(frame, model=r.model if r.reason != "reader_down" else "none", reason=r.reason,
                               read_ms=r.read_ms)
        key = (frame["video_id"], frame["page"])
        new = reader.new_lines(self.page_text.get(key, ""), r.text)
        if new:
            self.page_text[key] = f"{self.page_text.get(key, '')}\n{new}".strip()
        return slot_record(frame, text=r.text, new_text=new, model=r.model, read_ms=r.read_ms)

    def finish(self, flush: dict) -> dict:
        finals, self._delete = choose_finals(flush["video_id"],
                                            not_board=self.not_board.get(flush["video_id"], set()))
        return {"schema": "board.v1", "type": "pictures", "video_id": flush["video_id"],
                "last_slot": flush["last_slot"], "final_slots": finals, "created_ts": now_ms()}

    def clean_up(self, video_id: str, finals: list[int]) -> None:
        removed = 0
        for path in getattr(self, "_delete", []):
            if int(path.stem) not in finals:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        self._delete = []
        cropped = sum(crop_final(FRAMES_DIR / video_id / f"{slot:04d}.webp") for slot in finals)
        self.log.info("pictures_kept", video_id=video_id, kept=len(finals), removed=removed, cropped=cropped)


class Rebalance(ConsumerRebalanceListener):
    def __init__(self, agent: BoardReader) -> None:
        self.agent = agent

    def on_partitions_revoked(self, revoked):
        pass

    def on_partitions_assigned(self, assigned):
        self.agent.rebuild(sorted(tp.partition for tp in assigned))


def main() -> int:
    settings = load()
    log = JsonLog("board-reader")
    agent = BoardReader(settings, log)
    log.info("started", group=GROUP_BOARD, model=agent.model, model_available=reader.available(agent.model))
    agent.producer = make_producer(settings, client_id="board-reader")
    consumer = make_consumer(settings, GROUP_BOARD, None, client_id="board-reader")
    consumer.subscribe([TOPIC_BOARD_FRAMES], listener=Rebalance(agent))
    agent.consumer = consumer
    try:
        while True:
            record = poll_one(consumer)
            if record is None:
                continue
            agent.handle(record)
            if not commit_record(consumer, record):
                log.warn("commit_failed_revoked", partition=record.partition, offset=record.offset)
    except ProduceFailed as exc:
        log.error("produce_failed_exiting", error=str(exc))
        agent.producer.close(timeout=0)
        return EXIT_PRODUCE_FAILED
    except KeyboardInterrupt:
        return 0
    finally:
        consumer.close()
        if agent.peeker is not None:
            agent.peeker.close()


if __name__ == "__main__":
    sys.exit(main())
