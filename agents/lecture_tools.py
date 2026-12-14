"""Deterministic, read-only tools over SQLite for the Lecture Assistant (docs/ARCHITECTURE.md §8.2, §8.5).

"The code makes the tool calls; the LLM writes the language": every fact the assistant shows comes
from one of these functions. All take an open read-only connection (storage.db.connect_readonly).
A "line" is one transcribed chunk: {t, end, text}; evidence is always a list of lines in time order.
"""

from __future__ import annotations

import re
import sqlite3

from agents.mathtext import plain
from agents.text import STOP, content_words, norm

BOARD_TAG = "(written on the board) "          # the same mark as in the notes' prompts (agents/notebook.py)
MAX_LINES = 60          # about 10 minutes of transcript: more is summarised from the notebook instead


def lecture_info(conn: sqlite3.Connection, video_id: str) -> dict | None:
    row = conn.execute(
        "SELECT l.video_id, COALESCE(l.title, l.video_id), l.session_start, l.flushed_ts, COALESCE(l.speedup, 1),"
        " (SELECT MAX(end_time) FROM chunks c WHERE c.video_id = l.video_id)"
        " FROM lectures l WHERE l.video_id = ?", (video_id,)).fetchone()
    if row is None:
        return None
    return {"video_id": row[0], "title": row[1], "session_start": row[2], "finished": row[3] is not None,
            "speedup": row[4], "covered_s": row[5] or 0.0}


def transcript(conn: sqlite3.Connection, video_id: str, start: float, end: float, before: int = 1) -> list[dict]:
    """Chunks overlapping [start, end], plus `before` chunk(s) of context (chunks cut words at their edges)."""
    rows = conn.execute(
        "SELECT start_time, end_time, text FROM chunks WHERE video_id = ? AND end_time > ? AND start_time < ?"
        " ORDER BY start_time", (video_id, start - before * 10.0, end)).fetchall()
    lines = [{"t": r[0], "end": r[1], "text": r[2]} for r in rows if (r[2] or "").strip()]
    written = board_lines(conn, video_id, start, end)
    return sorted(lines + written, key=lambda ln: ln["t"]) if written else lines


BOARD_LINE_CHARS = 400          # one reading's new lines in the evidence
BOARD_SPAN_CHARS = 2400         # all of them in one span (about 600 tokens)


def board_lines(conn: sqlite3.Connection, video_id: str, start: float, end: float) -> list[dict]:
    """What the lecturer wrote in [start, end), as lines marked BOARD_TAG (docs/BOARD_DESIGN.md §12)."""
    try:
        rows = conn.execute("SELECT t, new_text FROM board WHERE video_id = ? AND t >= ? AND t < ?"
                            " AND TRIM(new_text) <> '' ORDER BY slot", (video_id, start, end)).fetchall()
    except sqlite3.OperationalError:                   # a database from before the board
        return []
    out, used = [], 0
    for t, text in rows:
        text = " ; ".join(x.strip() for x in plain(text, board=True).splitlines() if x.strip())[:BOARD_LINE_CHARS]
        if used + len(text) > BOARD_SPAN_CHARS:
            break
        used += len(text)
        out.append({"t": t, "end": t + 10, "text": BOARD_TAG + text, "board": True})
    return out


def consolidated_to(conn: sqlite3.Connection, video_id: str) -> float:
    """Everything before this media time is in finished topics; later notes are live drafts (NOTEBOOK_DESIGN §4.4)."""
    return conn.execute("SELECT COALESCE(MAX(media_end), 0) FROM passes WHERE video_id = ?", (video_id,)).fetchone()[0]


def outline(conn: sqlite3.Connection, video_id: str) -> list[dict]:
    """The finished topics, then (while there are drafts after them) the live notes as the next entry."""
    topics = [{"id": r[0], "title": r[1], "t": r[2]} for r in conn.execute(
        "SELECT topic_n, title, media_start FROM topics WHERE video_id = ? ORDER BY topic_n", (video_id,))]
    since = consolidated_to(conn, video_id)
    if conn.execute("SELECT 1 FROM drafts WHERE video_id = ? AND root_t >= ? LIMIT 1", (video_id, since)).fetchone():
        topics.append({"id": len(topics) + 1, "title": "Live notes (not organised into a topic yet)", "t": since})
    return topics


def notebook_points(conn: sqlite3.Connection, video_id: str, start: float = 0.0, end: float = 1e9) -> list[dict]:
    """The notes as lines: finished elements, plus the live drafts after the last consolidation (section None)."""
    since = consolidated_to(conn, video_id)
    rows = conn.execute(
        "SELECT t, text, kind, topic_n, pass_index, seq FROM elements WHERE video_id = ? AND t >= ? AND t <= ?"
        " UNION ALL SELECT t, text, kind, NULL, 1e9 + update_index, seq FROM drafts"
        "   WHERE video_id = ? AND root_t >= ? AND t >= ? AND t <= ?"
        " ORDER BY 5, 6", (video_id, start, end, video_id, since, start, end)).fetchall()
    return [{"t": r[0], "text": r[1], "kind": r[2], "section_id": r[3]} for r in rows]


MAX_NOTEBOOK_LINES = 120          # about 3,000 words: long ranges are trimmed evenly across their sections


def notebook_digest(conn: sqlite3.Connection, video_id: str, start: float, end: float,
                    limit: int = MAX_NOTEBOOK_LINES) -> list[dict]:
    """A long range of the lecture as notebook lines with section headings, trimmed EVENLY across sections (a
    2-hour summary must cover every section, not just the first ones). Lines: {t, end, text}."""
    points = notebook_points(conn, video_id, start, end)
    titles = {s["id"]: s for s in outline(conn, video_id)}
    by_section: dict = {}
    for p in points:
        by_section.setdefault(p["section_id"], []).append(p)
    per_section = max(1, (limit - len(by_section)) // max(1, len(by_section)))
    lines = []
    for sid, pts in by_section.items():
        sec = titles.get(sid, {"title": "Live notes" if sid is None else f"Section {sid}"})
        lines.append({"t": pts[0]["t"], "end": pts[0]["t"],
                      "text": sec["title"] if sid is None else f"Section {sid}: {sec['title']}"})
        step = max(1, len(pts) / per_section)
        lines += [{"t": p["t"], "end": p["t"] + 10, "text": p["text"]}
                  for p in (pts[int(i * step)] for i in range(min(per_section, len(pts))))]
    return lines


def glossary(conn: sqlite3.Connection, video_id: str, term: str) -> list[dict]:
    """Exact (case-insensitive) match first, then terms containing the word."""
    rows = conn.execute("SELECT term, definition, 'lecture', t FROM glossary WHERE video_id = ? AND term = ?",
                        (video_id, term)).fetchall()
    if not rows:
        rows = conn.execute("SELECT term, definition, 'lecture', t FROM glossary WHERE video_id = ? AND term LIKE ?",
                            (video_id, f"%{term}%")).fetchall()
    return [{"term": r[0], "definition": r[1], "source": r[2], "t": r[3]} for r in rows]


def _fts_query(text: str) -> str | None:
    words = [w for w in norm(text).split() if w not in STOP and len(w) > 1]
    words = list(dict.fromkeys(words))[:12]
    return " OR ".join(f'"{w}"' for w in words) or None


def bm25_moments(conn: sqlite3.Connection, video_id: str, query: str, until: float | None = None) -> list[float]:
    """Keyword (BM25) ranking over the transcript and the notebook: the start times of the hits, best first."""
    q = _fts_query(query)
    if q is None:
        return []
    until = 1e9 if until is None else until
    hits: list[tuple[float, float]] = []          # (start_time, rank)
    try:
        hits += [(r[0], r[1]) for r in conn.execute(
            "SELECT start_time, bm25(transcript_fts) FROM transcript_fts WHERE transcript_fts MATCH ? AND video_id = ?"
            " ORDER BY bm25(transcript_fts) LIMIT 20", (q, video_id))]
        hits += [(r[0], r[1]) for r in conn.execute(
            "SELECT t, bm25(notebook_fts) FROM notebook_fts WHERE notebook_fts MATCH ? AND video_id = ?"
            " ORDER BY bm25(notebook_fts) LIMIT 10", (q, video_id))]
    except sqlite3.OperationalError:
        return []
    try:
        hits += [(r[0], r[1]) for r in conn.execute(
            "SELECT t, bm25(board_fts) FROM board_fts WHERE board_fts MATCH ? AND video_id = ?"
            " ORDER BY bm25(board_fts) LIMIT 10", (q, video_id))]
    except sqlite3.OperationalError:                   # a database from before the board index
        pass
    return [float(s) for s, _ in sorted(hits, key=lambda h: h[1]) if float(s) <= until]   # bm25: lower is better


def passages_around(conn: sqlite3.Connection, video_id: str, moments: list[float], limit: int = 5,
                    until: float | None = None) -> list[dict]:
    """Ranked moments -> passages of -10..+20 s, overlapping or adjacent ones merged (the same moment)."""
    until = 1e9 if until is None else until
    passages: list[dict] = []
    for rank, start in enumerate(moments):
        lo, hi = start - 10, start + 20
        for p in passages:
            if lo <= p["end"] and hi >= p["t"]:
                p["t"], p["end"] = min(p["t"], lo), max(p["end"], hi)
                break
        else:
            passages.append({"t": lo, "end": hi, "rank": rank})
    out = []
    for p in passages[:limit]:
        lines = transcript(conn, video_id, max(0.0, p["t"]), min(p["end"], until), before=0)
        if lines:
            out.append({"t": lines[0]["t"], "end": lines[-1]["end"], "lines": lines, "rank": p["rank"]})
    return out


def search(conn: sqlite3.Connection, video_id: str, query: str, limit: int = 5, until: float | None = None) -> list[dict]:
    """Keyword-only search (BM25): passages [{t, end, lines, rank}] best first; `until` hides anything later.
    agents/retrieval.py adds the vector half and fuses both (§8.5)."""
    return passages_around(conn, video_id, bm25_moments(conn, video_id, query, until), limit, until)


def speaking_stats(conn: sqlite3.Connection, video_id: str, start: float, end: float) -> dict:
    row = conn.execute(
        "SELECT COUNT(*), SUM(word_count), SUM(covered_s), AVG(score_avg) FROM window_latest"
        " WHERE video_id = ? AND media_end > ? AND media_start < ?", (video_id, start, end)).fetchone()
    words, covered = row[1] or 0, row[2] or 0.0
    alerts = conn.execute("SELECT type, COUNT(*) FROM alerts WHERE video_id = ? GROUP BY type",
                          (video_id,)).fetchall()
    return {"windows": row[0], "words": words, "covered_s": covered,
            "words_per_min": round(60 * words / covered, 1) if covered else None,
            "score_avg": round(row[3], 3) if row[3] is not None else None, "alerts": dict(alerts)}


def lines_text(lines: list[dict]) -> list[str]:
    return [ln["text"] for ln in lines]


def term_mentions(conn: sqlite3.Connection, video_id: str, term: str, until: float | None = None,
                  limit: int = 3) -> list[dict]:
    """Passages where a term is said, earliest first (a definition is usually given on first use)."""
    words = [w for w in content_words(term)]
    if not words:
        return []
    passages = search(conn, video_id, term, limit=8, until=until)
    pattern = re.compile(re.escape(norm(term)))
    said = [p for p in passages if any(pattern.search(norm(ln["text"])) for ln in p["lines"])]
    return sorted(said, key=lambda p: p["t"])[:limit]
