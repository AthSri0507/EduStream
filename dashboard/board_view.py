"""Board pictures in the notes, word for word and the exports (docs/BOARD_DESIGN.md §7, "Images in the notes").

Chosen by code, never by the model:
  * after the lecture, only the final pictures (one per page state; the others' files are deleted);
    during the lecture, every picture that was read (not the superseded ones, not the non-board ones);
  * in the notes, a picture goes into the topic whose time it falls in, and only when the topic's notes use it
    (they share at least MIN_SHARED words or numbers with what was read); under the last element said before it;
    and not when a later picture of the same topic shows the same writing again (REPEATED of its words and numbers:
    the lecturer scrolled, or a name tag covered a corner).
Pictures are served by Streamlit's static folder (common.config.FRAMES_DIR is dashboard/static/frames); a final
picture's copy cropped to its writing (board.keyframes.crop_path) is shown when there is one.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from agents.text import numbers_in
from board import keyframes as kf
from common.config import FRAMES_DIR, ROOT
from dashboard.notebook_html import board_figure_html as figure_html  # noqa: F401 (re-exported)

MIN_SHARED = 2
NEAR_S = 450.0           # the stretch a note's numbers are looked for in, either side (one consolidation pass + 90 s)
REPEATED = 0.8           # a picture whose reading a later picture of the same topic mostly repeats is left out
SHOWN_REASONS = (None, "reader_down", "empty")       # read, or kept although it could not be read
URL_ROOT = "/app/static/frames"


def url_of(path: str) -> str | None:
    """Static URL of a stored picture (paths are relative to the repository), or None outside FRAMES_DIR."""
    full = (ROOT / path).resolve()
    try:
        rel = full.relative_to(FRAMES_DIR.resolve()).as_posix()
    except ValueError:
        return None
    return f"{URL_ROOT}/{rel}"


def pictures(conn: sqlite3.Connection, video_id: str, check_files: bool = True) -> list[dict]:
    """The lecture's board pictures to show, in time order."""
    try:
        decided = conn.execute("SELECT pictures_ts IS NOT NULL FROM board_lectures WHERE video_id = ?",
                               (video_id,)).fetchone()
        rows = conn.execute("SELECT slot, t, page, path, text, reason, final FROM board WHERE video_id = ?"
                            " AND path IS NOT NULL ORDER BY slot", (video_id,)).fetchall()
    except sqlite3.OperationalError:                   # a database from before the board
        return []
    out = []
    for slot, t, page, path, text, reason, final in rows:
        if decided and decided[0] and not final:
            continue
        if reason not in SHOWN_REASONS:
            continue
        if check_files and not (ROOT / path).is_file():
            continue
        crop = kf.crop_path(Path(path))
        url = url_of(crop.as_posix() if (ROOT / crop).is_file() else path)
        if url:
            out.append({"slot": slot, "t": float(t), "page": page, "path": path, "text": text or "", "url": url})
    return out


WORD = re.compile(r"\d+(?:\.\d+)?|[A-Za-z]{4,}")
LATEX = re.compile(r"\\[A-Za-z]+")       # \frac, \quad, \text: how the reader writes maths, not what is written


def tokens(text: str) -> set[str]:
    return {w.lower() for w in WORD.findall(LATEX.sub(" ", text or ""))}


def attach(topics: list[dict], pics: list[dict], text_of) -> None:
    """topic["board"] = [{**picture, "after": element index}] for the pictures each topic uses."""
    for topic in topics:
        topic["board"] = []
        words = tokens(" ".join(text_of(el) for el in topic["elements"]))
        inside = [p for p in pics if topic["start"] <= p["t"] < topic["end"]]
        for i, pic in enumerate(inside):
            mine = tokens(pic["text"])
            if len(mine & words) < MIN_SHARED:
                continue
            if any(len(mine & tokens(later["text"])) >= REPEATED * len(mine) for later in inside[i + 1:]):
                continue
            before = [i for i, el in enumerate(topic["elements"]) if el["t"] <= pic["t"]]
            topic["board"].append({**pic, "after": before[-1] if before else 0})


def mark_written(conn: sqlite3.Connection, video_id: str, elements: list[dict], text_of) -> None:
    """element["written"] = the numbers it states that were written on the board but never said around then.

    Such a number rests on the board reader alone, which can misread, so the notes tell the student to compare it
    with the picture. Decided by code from what is stored; nothing is asked of a model."""
    try:
        board = conn.execute("SELECT t, new_text FROM board WHERE video_id = ? AND TRIM(new_text) <> ''",
                             (video_id,)).fetchall()
    except sqlite3.OperationalError:
        return
    if not board:
        return
    speech = [(r[0], r[1], numbers_in(r[2] or "")) for r in conn.execute(
        "SELECT start_time, end_time, text FROM chunks WHERE video_id = ?", (video_id,))]
    wrote = [(r[0], numbers_in(r[1])) for r in board]
    for el in elements:
        stated = numbers_in(text_of(el))
        if not stated:
            continue
        lo, hi = el["t"] - NEAR_S, el["t"] + NEAR_S
        said = set().union(*(n for a, b, n in speech if b > lo and a < hi))
        seen = set().union(*(n for t, n in wrote if lo <= t <= hi))
        only = sorted((stated - said) & seen, key=float)
        if only:
            el["written"] = only


def file_of(pic: dict) -> Path:
    return ROOT / pic["path"]
