"""Word for word: everything EduStream heard, as readable text beside the notes (docs/UI_DESIGN.md §5).

The stored 10 s pieces of speech are joined into paragraphs (a new one at the first sentence end after 40 s, always by
70 s, and at a silence), set under the notes' topic titles. Nothing is reworded: pieces EduStream was unsure of are
faded. Silences are not marked (owner, 9 Dec: the markers read as lost text); they only start a new paragraph. Its own 2 s fragment (the fragment rule): it never shares one with the notes or the
assistant. A time chip in the notes scrolls this panel to that moment (the page script in status.py).
With the board on (docs/BOARD_DESIGN.md), the board pictures sit between the paragraphs at their time, small; a
click opens the full picture.
"""

from __future__ import annotations

import html
import re
import sqlite3

import streamlit as st

from agents.text import mmss
from dashboard import board_view
from dashboard import notebook_html as nbh
from dashboard.shared import mode
from storage.db import connect_readonly, db_path

UNSURE_BELOW = 0.45          # recognition score under which a piece is faded (about 1 piece in 6 on the 8 Feb lecture)
PARA_MIN_S = 40              # a paragraph ends at the first sentence end after this long
PARA_MAX_S = 70              # and always by this long
HEIGHT_PX = 680

CSS = """
.nb .wfw .para{display:grid;grid-template-columns:58px minmax(0,1fr);gap:6px;margin:0 0 14px;padding-left:8px;
border-left:3px solid transparent;scroll-margin-top:56px}
.nb .wfw .para p{margin:0}
.nb .wfw .para .ts{justify-self:start;cursor:default}
.nb .wfw .para.target{border-left-color:var(--accent)}
.nb .wfw h3{margin:6px 0 10px;font:600 16px/1.4 var(--ui);display:flex;justify-content:space-between;gap:12px}
.nb .wfw h3 span{font-weight:400;color:var(--muted);white-space:nowrap}
.nb .wfw .unsure{color:var(--muted);text-decoration:underline dotted;text-underline-offset:4px}
.nb .wfw mark.hit{background:var(--tint);color:inherit;border-bottom:2px solid var(--accent);border-radius:2px}
"""


def pieces(conn: sqlite3.Connection, video_id: str) -> list[dict]:
    """One row per stored piece, in order (the first copy when a piece was stored twice)."""
    rows = conn.execute("SELECT chunk_id, start_time, end_time, text, asr_score FROM chunks WHERE video_id = ?"
                        " ORDER BY chunk_id, sink_ts", (video_id,)).fetchall()
    out, seen = [], set()
    for cid, start, end, text, score in rows:
        if cid not in seen:
            seen.add(cid)
            out.append({"start": start, "end": end, "text": (text or "").strip(), "score": score})
    return out


def topic_spans(conn: sqlite3.Connection, video_id: str) -> list[dict]:
    return [{"n": n, "title": t, "start": s, "end": e} for n, t, s, e in conn.execute(
        "SELECT topic_n, title, media_start, media_end FROM topics WHERE video_id = ? ORDER BY media_start",
        (video_id,))]


def paragraphs(items: list[dict], topics: list[dict] | None = None) -> list[dict]:
    """10 s pieces into paragraphs. An empty piece (no speech detected) adds nothing but ends the paragraph, so text
    from either side of a silence is not run together. A paragraph also ends where a topic of the notes begins, so
    every heading sits at its topic's first words."""
    out: list[dict] = []
    cur = None
    starts = {tp["start"] for tp in topics or []}
    for p in items:
        if cur and any(cur["start"] < s <= p["start"] for s in starts):
            out.append(cur)
            cur = None
        if not p["text"]:
            if cur:
                out.append(cur)
                cur = None
            continue
        if cur is None:
            cur = {"start": p["start"], "end": p["end"], "parts": []}
        cur["parts"].append((p["text"], p["score"]))
        cur["end"] = p["end"]
        took = cur["end"] - cur["start"]
        if (took >= PARA_MIN_S and p["text"][-1:] in ".?!") or took >= PARA_MAX_S:
            out.append(cur)
            cur = None
    if cur:
        out.append(cur)
    return out


def section_of(t: float, topics: list[dict]) -> tuple:
    """The heading a moment belongs to: its topic, before the first one, or after the last (notes still coming)."""
    for tp in topics:
        if tp["start"] <= t < tp["end"]:
            return tp["n"], nbh.sentence_case(tp["title"]), tp["start"], tp["end"]
    if topics and t < topics[0]["start"]:
        return 0, "Before the first topic", 0.0, topics[0]["start"]
    if topics:
        return -1, "After the last topic", topics[-1]["end"], None
    return None


def _highlight(text: str, find: str) -> str:
    """Escaped text with every case-insensitive match of find marked (matched on the raw text, escaped piecewise)."""
    if not find:
        return nbh.e(text)
    out, last = [], 0
    for m in re.finditer(re.escape(find), text, re.I):
        out += [nbh.e(text[last:m.start()]), f'<mark class="hit">{nbh.e(m.group(0))}</mark>']
        last = m.end()
    return "".join(out) + nbh.e(text[last:])


def body_html(items: list[dict], topics: list[dict], find: str = "", live: bool = False,
              pics: list[dict] | None = None) -> tuple[str, int]:
    """The panel's text and the number of places find matched; board pictures before the paragraph after them."""
    find = find.strip()
    out, last, hits = [], object(), 0
    pics = list(pics or [])
    for p in paragraphs(items, topics):
        while pics and pics[0]["t"] < p["start"]:
            out.append(nbh.board_figure_html(pics.pop(0), small=True))
        sec = section_of(p["start"], topics)
        if sec is not None and sec[0] != last:
            last = sec[0]
            end = mmss(sec[3]) if sec[3] is not None else ("now" if live else mmss(items[-1]["end"]))
            out.append(f'<h3>{nbh.e(sec[1])}<span>{mmss(sec[2])} to {end}</span></h3>')
        words = []
        for text, score in p["parts"]:
            if find:
                hits += len(re.findall(re.escape(find), text, re.I))
            h = _highlight(text, find)
            words.append(f'<span class="unsure" title="EduStream was not sure it heard this right">{h}</span>'
                         if score is not None and score < UNSURE_BELOW else h)
        out.append(f'<div class="para" data-start="{p["start"]:.0f}" data-end="{p["end"]:.0f}">'
                   f'<span class="ts">{mmss(p["start"])}</span><p>{" ".join(words)}</p></div>')
    out += [nbh.board_figure_html(pic, small=True) for pic in pics]
    if not out:
        out.append('<p class="pending">What the lecturer says appears here about 10 seconds after they say it.</p>')
    return f'<div class="wfw" data-find="{html.escape(find)}">{"".join(out)}</div>', hits


def plain_text(title: str, items: list[dict], topics: list[dict]) -> str:
    """The download: headings and timed paragraphs, words exactly as stored."""
    lines = [f"{title}: word for word", "Exactly as EduStream heard it; it can mishear words.", ""]
    last = object()
    for p in paragraphs(items, topics):
        sec = section_of(p["start"], topics)
        if sec is not None and sec[0] != last:
            last = sec[0]
            lines += ["", f"## {sec[1]}", ""]
        lines += [f"[{mmss(p['start'])}] " + " ".join(t for t, _ in p["parts"]), ""]
    return "\n".join(lines).strip() + "\n"


def _load(video_id: str) -> tuple[list[dict], list[dict], bool, str, list[dict]]:
    conn = connect_readonly(db_path())
    try:
        row = conn.execute("SELECT COALESCE(title, video_id), flushed_ts FROM lectures WHERE video_id = ?",
                           (video_id,)).fetchone()
        return pieces(conn, video_id), topic_spans(conn, video_id), bool(row and row[1] is None), \
            (row[0] if row else video_id), board_view.pictures(conn, video_id)
    finally:
        conn.close()


@st.fragment(run_every="2s")
def panel(video_id: str) -> None:
    try:
        items, topics, live, title, pics = _load(video_id)
    except sqlite3.Error:
        return
    with st.container(key="wfw_card", border=True):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.markdown("**Word for word**")
            follow = st.toggle("Follow live", value=True, key=f"wfw_follow_{video_id}") if live else False
        st.caption("Exactly as EduStream heard it. Faded words: it was not sure.")
        with st.container(horizontal=True, vertical_alignment="center"):
            find = st.text_input("Find in what was said", key=f"wfw_find_{video_id}", placeholder="Find in what was said",
                                 label_visibility="collapsed", icon=":material/search:")
            st.download_button("Download", lambda: plain_text(title, items, topics).encode("utf-8"),
                               file_name=f"{re.sub(r'[^A-Za-z0-9]+', '_', title).strip('_')}_word_for_word.txt",
                               mime="text/plain", key=f"wfw_dl_{video_id}", on_click="ignore",
                               icon=":material/download:", disabled=not items)
        body, hits = body_html(items, topics, find or "", live, pics)
        if (find or "").strip():
            st.caption(f"Found in {hits} place{'s' if hits != 1 else ''}." if hits else "Not found.")
        with st.container(key="wfw_text", height=HEIGHT_PX, border=False, autoscroll=bool(follow and not find)):
            st.html(nbh.wrap(body, mode()).replace("</style>", CSS + "</style>", 1))
