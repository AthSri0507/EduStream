"""db-sink: the only SQLite writer (docs/ARCHITECTURE.md §9, A10).

Consumes transcriptions, window_summaries, final_notes (the notebook: notes.v3 live updates and consolidation.v1
passes; notes.v1 still accepted for older records), alerts, dlq and the board (board_frames, board_text;
docs/BOARD_DESIGN.md) (group db-sink, read_committed, raw bytes).
For each poll batch:
  1. BEGIN; apply every record (first writer wins; see storage/schema.sql); COMMIT
  2. commit Kafka offsets explicitly: offset + 1 of the last record per partition
So a crash between 1 and 2 replays the batch, and the replay changes nothing (test D-1).

A record that fails its JSON Schema here goes straight to the SQLite dlq table with
stage='sink' (DLQ path 2); the sink never produces to Kafka dlq, so no loop is possible.
The same process runs the lag thread (storage/lag_monitor.py), which raises CONSUMER_LAG.

    .venv\\Scripts\\python -m storage.db_sink
"""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time

from kafka import TopicPartition
from kafka.errors import CommitFailedError
from kafka.structs import OffsetAndMetadata

from common import schemas
from agents.study_notes import text_of
from agents.text import numbers_in
from common.config import (TOPIC_ALERTS, TOPIC_BOARD_FRAMES, TOPIC_BOARD_TEXT, TOPIC_DLQ, TOPIC_NOTES,
                           TOPIC_TRANSCRIPTS, TOPIC_USER_NOTES, TOPIC_WINDOWS, load)
from common.kafka_utils import EXIT_PRODUCE_FAILED, make_consumer, raw_preview
from common.log import JsonLog
from storage.db import connect_writer

GROUP = "db-sink"
TOPICS = [TOPIC_TRANSCRIPTS, TOPIC_WINDOWS, TOPIC_NOTES, TOPIC_USER_NOTES, TOPIC_ALERTS, TOPIC_DLQ,
          TOPIC_BOARD_FRAMES, TOPIC_BOARD_TEXT]
SCHEMA_OF = {TOPIC_TRANSCRIPTS: "transcript.v1", TOPIC_WINDOWS: "window.v1", TOPIC_NOTES: "notes.v1",
             TOPIC_USER_NOTES: "addition.v1", TOPIC_ALERTS: "alert.v1", TOPIC_DLQ: "dlq.v1",
             TOPIC_BOARD_FRAMES: "frame.v1", TOPIC_BOARD_TEXT: "board.v1"}
NOTES_SCHEMAS = ("notes.v3", "consolidation.v1")      # by the payload's own name; notes.v1 otherwise
RETIRED = ("notes.v2",)              # the rev 6 notebook before NOTEBOOK_DESIGN §11: schema deleted 29 Oct, skipped unread
SQLITE_RETRIES = 5
EXIT_SQLITE_FAILED = 4


# --------------------------------------------------
# Applying one record (pure: a connection, a record; no Kafka). Tested by tests/test_db_sink.py
# --------------------------------------------------

def _window_index(conn: sqlite3.Connection, video_id: str, window_start: int, window_ms: int,
                  session_start: int | None) -> int | None:
    if session_start is None:
        row = conn.execute("SELECT session_start FROM lectures WHERE video_id = ?", (video_id,)).fetchone()
        session_start = row[0] if row else None
    return None if session_start is None else (window_start - session_start) // window_ms


def _notes_body(n: dict) -> str:
    terms = [f"{t['term']}: {t['definition']}" for t in n.get("terms", [])]
    return "\n".join([n["summary"], *n["key_points"], *terms, *n.get("questions", [])]).strip()


def _schema_name(topic: str, value: bytes | None) -> str:
    """final_notes carries notes.v3 and consolidation.v1 (and, from older runs, notes.v1/v2): route by name."""
    if topic == TOPIC_NOTES and value is not None:
        for name in NOTES_SCHEMAS + RETIRED:
            if f'"{name}"'.encode() in value[:200]:
                return name
    return SCHEMA_OF[topic]


def _apply_live_update(conn: sqlite3.Connection, p: dict, now: int) -> str:
    """notes.v3: the update row, its draft elements (indexed for search) and a course-info line."""
    cur = conn.execute(
        "INSERT INTO live_updates VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (p["video_id"], p["update_index"], p["media_start"], p["media_end"], json.dumps(p["window_starts"]),
         p["generator"], p.get("model"), json.dumps(p.get("quality_flags", [])), p.get("agent_ms"), p["created_ts"],
         now))
    if cur.rowcount != 1:
        return "duplicate"
    for seq, el in enumerate(p["elements"]):
        root = None
        if el["extends"]:
            row = conn.execute("SELECT root_t FROM drafts WHERE video_id = ? AND draft_id = ?",
                               (p["video_id"], el["extends"])).fetchone()
            root = row[0] if row else None
        text = text_of(el)
        conn.execute("INSERT INTO drafts VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                     (p["video_id"], p["update_index"], seq, el["id"], el["extends"],
                      el["t"] if root is None else root, el["kind"], el["t"], text,
                      json.dumps(el, ensure_ascii=False)))
        conn.execute("INSERT INTO notebook_fts VALUES (?,?,?,?,?)", (p["video_id"], el["id"], el["t"], "draft", text))
    if p.get("info"):
        conn.execute("INSERT INTO course_info VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                     (p["video_id"], p["update_index"], p["info"]["text"], p["info"]["t"]))
    return "stored"


def _apply_pass(conn: sqlite3.Connection, p: dict, now: int) -> str:
    """consolidation.v1: the pass row, new topics (an earlier topic it continues only grows), elements, glossary;
    the drafts it replaces leave the search index."""
    vid = p["video_id"]
    cur = conn.execute(
        "INSERT INTO passes VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (vid, p["pass_index"], p["media_start"], p["media_end"], int(p["final"]), p["generator"], p.get("model"),
         json.dumps(p.get("quality_flags", [])), p.get("agent_ms"), p["created_ts"], now))
    if cur.rowcount != 1:
        return "duplicate"
    for t in p["topics"]:
        q = t.get("question") or {}
        if t["new"]:
            conn.execute("INSERT INTO topics VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                         (vid, t["n"], t["title"], t["media_start"], t["media_end"], p["pass_index"], p["generator"],
                          q.get("q"), q.get("answer")))
        else:
            conn.execute("UPDATE topics SET media_end = MAX(media_end, ?), question = COALESCE(question, ?),"
                         " answer = COALESCE(answer, ?) WHERE video_id = ? AND topic_n = ?",
                         (t["media_end"], q.get("q"), q.get("answer"), vid, t["n"]))
    for seq, el in enumerate(p["elements"]):
        body = {k: v for k, v in el.items() if k != "topic"}
        text = text_of(body)
        conn.execute("INSERT INTO elements VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                     (vid, p["pass_index"], seq, el["topic"], el["kind"], el["t"], text,
                      json.dumps(body, ensure_ascii=False)))
        conn.execute("INSERT INTO notebook_fts VALUES (?,?,?,?,?)",
                     (vid, f"p{p['pass_index']}e{seq}", el["t"], el["kind"], text))
    for g in p["glossary"]:
        # The first general definition stays: a later one replaces it only when the stored one is bound to an example
        # and the new one is not. Live run 31 Oct: "The null hypothesis states that the mean net weight equals 4.54 g"
        # (the packaging example, 39:50) had replaced the definition from 07:30.
        old = conn.execute("SELECT definition FROM glossary WHERE video_id = ? AND term = ?",
                           (vid, g["term"])).fetchone()
        if old is None or (example_bound(old[0]) and not example_bound(g["definition"])):
            conn.execute("INSERT INTO glossary VALUES (?,?,?,?,?,?) ON CONFLICT(video_id, term) DO UPDATE SET"
                         " definition = excluded.definition, t = excluded.t, topic_n = excluded.topic_n,"
                         " pass_index = excluded.pass_index",
                         (vid, g["term"], g["definition"], g["t"], g["topic"], p["pass_index"]))
    conn.execute("DELETE FROM notebook_fts WHERE video_id = ? AND kind = 'draft' AND ref IN"
                 " (SELECT draft_id FROM drafts WHERE video_id = ? AND root_t < ?)", (vid, vid, p["media_end"]))
    return "stored"


def _apply_addition(conn: sqlite3.Connection, p: dict, now: int) -> str:
    """addition.v1: an addition is stored once (first writer wins); a removal only marks it."""
    if p["action"] == "remove":
        cur = conn.execute("UPDATE additions SET removed = 1 WHERE addition_id = ? AND video_id = ? AND removed = 0",
                           (p["addition_id"], p["video_id"]))
        return "stored" if cur.rowcount == 1 else "duplicate"
    span = p.get("span") or [None, None]
    cur = conn.execute(
        "INSERT INTO additions VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?) ON CONFLICT DO NOTHING",
        (p["video_id"], p["addition_id"], p["figure"]["shape"], p["figure"].get("title", ""),
         json.dumps(p["figure"], ensure_ascii=False), span[0], span[1], p.get("question"), p.get("topic_override"),
         int(bool(p.get("outside"))), p.get("model"), p["created_ts"], now))
    return "stored" if cur.rowcount == 1 else "duplicate"


def _apply_frame(conn: sqlite3.Connection, p: dict, now: int) -> str:
    """frame.v1: one board slot (first writer wins), or the end of the lecture's board."""
    if p["type"] == "flush":
        conn.execute("INSERT INTO board_lectures(video_id, last_slot, frames_flushed_ts) VALUES (?, ?, ?)"
                     " ON CONFLICT(video_id) DO UPDATE SET last_slot = COALESCE(board_lectures.last_slot,"
                     " excluded.last_slot), frames_flushed_ts = COALESCE(board_lectures.frames_flushed_ts,"
                     " excluded.frames_flushed_ts)", (p["video_id"], p["last_slot"], p["event_ts"]))
        return "stored"
    cur = conn.execute("INSERT INTO frames VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                       (p["video_id"], p["slot"], p["t"], p["state"], p.get("page"), p.get("path"), p.get("sha256"),
                        p.get("width"), p.get("height"), p.get("changed"), int(bool(p.get("forced"))),
                        p["event_ts"], now))
    return "stored" if cur.rowcount == 1 else "duplicate"


def _apply_board(conn: sqlite3.Connection, p: dict, now: int) -> str:
    """board.v1: what was read in one slot (first writer wins), or the lecture's final pictures."""
    if p["type"] == "pictures":
        finals = sorted(set(p["final_slots"]))
        cur = conn.execute("INSERT INTO board_lectures(video_id, last_slot, pictures_ts, final_slots) VALUES (?,?,?,?)"
                           " ON CONFLICT(video_id) DO UPDATE SET pictures_ts = excluded.pictures_ts,"
                           " final_slots = excluded.final_slots WHERE board_lectures.pictures_ts IS NULL",
                           (p["video_id"], p["last_slot"], p["created_ts"], json.dumps(finals)))
        if cur.rowcount != 1:
            return "duplicate"
        conn.execute("UPDATE board SET final = 0 WHERE video_id = ? AND path IS NOT NULL", (p["video_id"],))
        conn.executemany("UPDATE board SET final = 1 WHERE video_id = ? AND slot = ?",
                         [(p["video_id"], s) for s in finals])
        return "stored"
    cur = conn.execute("INSERT INTO board VALUES (?,?,?,?,?,?,?,?,?,?,NULL,?,?) ON CONFLICT DO NOTHING",
                       (p["video_id"], p["slot"], p["t"], p.get("page"), p.get("path"), p["text"], p["new_text"],
                        p["reader"], p["reason"], p.get("read_ms"), p["created_ts"], now))
    if cur.rowcount == 1 and p["new_text"].strip():
        conn.execute("INSERT INTO board_fts VALUES (?,?,?,?)", (p["video_id"], p["slot"], p["t"], p["new_text"]))
    return "stored" if cur.rowcount == 1 else "duplicate"


def apply_record(conn: sqlite3.Connection, topic: str, value: bytes | None, partition: int, offset: int,
                 key: bytes | None, now: int, window_ms: int) -> str:
    """Store one record. Returns what happened: 'stored', 'duplicate', 'invalid' or 'skipped' (a retired schema)."""
    name = _schema_name(topic, value)
    if name in RETIRED:
        return "skipped"
    try:
        p = schemas.decode(value, name)
    except schemas.ContractError as exc:
        cur = conn.execute(
            "INSERT INTO dlq(stage, source_topic, src_partition, src_offset, key, error, raw_value, failed_ts, sink_ts)"
            " VALUES ('sink', ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (topic, partition, offset, key.decode("utf-8", "replace") if key else None, str(exc)[:1000],
             raw_preview(value), now, now))
        return "invalid" if cur.rowcount == 1 else "duplicate"

    if topic == TOPIC_TRANSCRIPTS:
        if p["type"] == "flush":
            conn.execute(
                "INSERT INTO lectures(video_id, session_start, last_chunk_id, flushed_ts) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(video_id) DO UPDATE SET"
                "  session_start = COALESCE(lectures.session_start, excluded.session_start),"
                "  last_chunk_id = COALESCE(lectures.last_chunk_id, excluded.last_chunk_id),"
                "  flushed_ts = COALESCE(lectures.flushed_ts, excluded.flushed_ts)",
                (p["video_id"], p["session_start"], p["last_chunk_id"], p["event_ts"]))
            return "stored"
        conn.execute(
            "INSERT INTO lectures(video_id, title, src_partition, session_start, first_event_ts, last_seen_ts, speedup)"
            " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(video_id) DO UPDATE SET"
            "  title = COALESCE(lectures.title, excluded.title),"
            "  speedup = COALESCE(lectures.speedup, excluded.speedup),"
            "  src_partition = COALESCE(lectures.src_partition, excluded.src_partition),"
            "  session_start = COALESCE(lectures.session_start, excluded.session_start),"
            "  first_event_ts = MIN(COALESCE(lectures.first_event_ts, excluded.first_event_ts), excluded.first_event_ts),"
            "  last_seen_ts = MAX(COALESCE(lectures.last_seen_ts, excluded.last_seen_ts), excluded.last_seen_ts)",
            (p["video_id"], p.get("title"), p["src_partition"], p["session_start"], p["event_ts"], p["event_ts"],
             p.get("speedup")))
        cur = conn.execute(
            "INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (p["video_id"], p["chunk_id"], p["model"], p["start_time"], p["end_time"], p["text"], p["asr_score"],
             p.get("avg_logprob"), p.get("no_speech_prob"), p.get("compression_ratio"),
             int(bool(p.get("retried", False))), p.get("worker_id"), p["src_partition"], p["src_offset"],
             p["event_ts"], p.get("transcribed_ts"), p.get("proc_ms"), now))
        if cur.rowcount != 1:
            return "duplicate"
        if p["text"].strip():           # index only new chunks (first writer wins), in the same transaction
            conn.execute("INSERT INTO transcript_fts VALUES (?, ?, ?, ?)",
                         (p["video_id"], p["chunk_id"], p["start_time"], p["text"]))
        return "stored"

    if topic == TOPIC_WINDOWS:
        s = p["stats"]
        cur = conn.execute(
            "INSERT INTO window_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (p["video_id"], p["window_start"], p["revision"],
             _window_index(conn, p["video_id"], p["window_start"], window_ms, p.get("session_start")),
             p["window_end"], p.get("media_start"), p.get("media_end"), s["chunk_count"], s["covered_s"],
             s["word_count"], s["words_per_min"], s.get("score_avg"), s.get("score_min"), s.get("score_max"),
             s.get("no_speech_avg"), s.get("compression_ratio_max"), json.dumps(s.get("top_terms", [])),
             json.dumps(p["chunk_ids"]), p["transcript"], p.get("emitted_ts"), now))
        return "stored" if cur.rowcount == 1 else "duplicate"

    if topic == TOPIC_NOTES and p["schema"] == "notes.v3":
        return _apply_live_update(conn, p, now)

    if topic == TOPIC_NOTES and p["schema"] == "consolidation.v1":
        return _apply_pass(conn, p, now)

    if topic == TOPIC_USER_NOTES:
        return _apply_addition(conn, p, now)

    if topic == TOPIC_BOARD_FRAMES:
        return _apply_frame(conn, p, now)

    if topic == TOPIC_BOARD_TEXT:
        return _apply_board(conn, p, now)

    if topic == TOPIC_NOTES:
        cur = conn.execute(
            "INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (p["video_id"], p["window_start"], p["revision"],
             _window_index(conn, p["video_id"], p["window_start"], window_ms, None), p["window_end"],
             p.get("media_start"), p.get("media_end"), p["summary"], json.dumps(p["key_points"]),
             json.dumps(p.get("terms", [])), json.dumps(p.get("questions", [])), p["generator"],
             p.get("quality_flag"), p.get("model"), p.get("agent_ms"), p.get("created_ts"), now))
        if cur.rowcount != 1:
            return "duplicate"
        latest = conn.execute("SELECT MAX(revision) FROM notes WHERE video_id = ? AND window_start = ?",
                              (p["video_id"], p["window_start"])).fetchone()[0]
        if p["revision"] == latest:   # an older revision arriving late never touches the index
            conn.execute("DELETE FROM notes_fts WHERE video_id = ? AND window_start = ?",
                         (p["video_id"], p["window_start"]))
            conn.execute("INSERT INTO notes_fts(video_id, window_start, revision, body) VALUES (?, ?, ?, ?)",
                         (p["video_id"], p["window_start"], p["revision"], _notes_body(p)))
        return "stored"

    if topic == TOPIC_ALERTS:
        cur = conn.execute(
            "INSERT INTO alerts VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(alert_id) DO UPDATE SET"
            "  value = CASE WHEN excluded.value IS NULL THEN alerts.value WHEN alerts.value IS NULL THEN excluded.value"
            "               ELSE MAX(alerts.value, excluded.value) END",
            (p["alert_id"], p["type"], p["severity"], p.get("video_id"), p.get("window_start"), p.get("revision"),
             p.get("value"), p.get("threshold"), json.dumps(p.get("details", {})), p.get("source"),
             p["created_ts"], now))
        return "stored"

    # TOPIC_DLQ: poison found by another stage (DLQ path 1)
    cur = conn.execute(
        "INSERT INTO dlq(stage, source_topic, src_partition, src_offset, key, error, raw_value, failed_ts, sink_ts)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (p["stage"], p["source_topic"], p["src_partition"], p["src_offset"], p.get("key"), p["error"],
         p.get("raw_value", ""), p["failed_ts"], now))
    return "stored" if cur.rowcount == 1 else "duplicate"


def example_bound(definition: str) -> bool:
    """A glossary definition that carries an example's data ("equals 4.54 g", "12 children") rather than the general
    meaning: it holds a data number (agents.text.numbers_in: decimals and integers above 10)."""
    return bool(numbers_in(definition or ""))


def apply_batch(conn: sqlite3.Connection, records, now: int, window_ms: int) -> dict:
    """Apply records in ONE transaction; returns counts per outcome. Raises on SQLite errors (rolled back)."""
    outcomes: dict[str, int] = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for r in records:
            outcome = apply_record(conn, r.topic, r.value, r.partition, r.offset, r.key, now, window_ms)
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return outcomes


# --------------------------------------------------
# Main loop
# --------------------------------------------------

def main() -> int:
    from storage.lag_monitor import LagMonitorThread

    settings = load()
    log = JsonLog("db-sink")
    window_ms = settings.window_seconds * 1000
    conn = connect_writer()
    consumer = make_consumer(settings, GROUP, TOPICS, client_id="db-sink", max_poll_records=500)
    stop = threading.Event()
    lag_thread = LagMonitorThread(settings, stop, log)
    lag_thread.start()
    log.info("started", group=GROUP, topics=TOPICS)
    try:
        while not stop.is_set():
            batches = consumer.poll(timeout_ms=1000)
            records = [r for batch in batches.values() for r in batch]
            if not records:
                continue
            for attempt in range(1, SQLITE_RETRIES + 1):
                try:
                    outcomes = apply_batch(conn, records, int(time.time() * 1000), window_ms)
                    break
                except sqlite3.OperationalError as exc:      # e.g. database is locked: transient
                    log.warn("sqlite_retry", attempt=attempt, error=str(exc))
                    time.sleep(attempt)
            else:
                log.error("sqlite_failed_exiting", records=len(records))
                return EXIT_SQLITE_FAILED                      # offsets not committed: the batch replays
            offsets = {TopicPartition(tp.topic, tp.partition): OffsetAndMetadata(batch[-1].offset + 1, None, -1)
                       for tp, batch in batches.items() if batch}
            try:
                consumer.commit(offsets)
            except CommitFailedError:
                log.warn("commit_failed_revoked", partitions=len(offsets))   # replay is harmless (first writer wins)
            log.info("batch", records=len(records), **outcomes)
        log.error("lag_thread_failed_exiting")
        return EXIT_PRODUCE_FAILED
    except KeyboardInterrupt:
        return 0
    finally:
        stop.set()
        consumer.close()
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
