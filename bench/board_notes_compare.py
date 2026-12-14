"""How much the board changes the notes: every stored run of the 8 Feb hypothesis lecture, with and without the board.

The written numbers are those of the 22 reference pages of bench/board_r3.py (6 development + 16 held-out pages,
10-66 min; written by Claude (AI), not checked by a person). Integers below 10 are left out: they match by chance.
For each run the student's notes (Markdown export, no board pictures, no additions) are checked for:
  - written numbers present, split by whether the run's own transcript also has them (said) or not (written only);
  - numbers in the notes found in neither the transcript nor the run's board readings (unsupported).
The runs differ in date and code as well as in the board, so this is a before/after, not a controlled test.

    .venv/Scripts/python -m bench.board_notes_compare
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from bench.board_r3 import FEB, R3
from dashboard import export, queries

RUNS = [  # (label, database, video id, board)
    ("22 Nov", "data/snapshots/before-L3-redo-2026-11-24/edustream.db", "hypothesis_verifier_1122", False),
    ("30 Nov", "data/snapshots/before-fault-tests-2026-12-03/edustream.db", "hypothesis_live_1130", False),
    ("8 Dec", "data/snapshots/before-board-e1-2026-12-10/edustream.db", "hypothesis_live_1208", False),
    ("10 Dec", "data/edustream.db", "hypothesis_board_1210", True),
    ("13 Dec", "data/board_run_1213/edustream.db", "hypothesis_board_1213", True),
    ("14 Dec", "data/board_run_1214/edustream.db", "hypothesis_board_1214", True),
]
OUT = Path("bench/results/board_notes_compare.json")


def informative(text: str) -> set[str]:
    """Numbers of 10 or more, or with decimals, as values ("64.0" is 64). Times like 31:30 are not numbers, and
    "101, 102" is two numbers (bench.board_r2.numbers would join them)."""
    text = re.sub(r"\d+:\d\d(?::\d\d)?", " ", text)
    text = re.sub(r"(?<=\d) ?[·] ?(?=\d)|(?<=\d)\.(?=\d)", ".", text)
    found = set()
    for n in re.findall(r"(?<![\d.])\d+(?:\.\d+)?", text):
        n = n.rstrip("0").rstrip(".") if "." in n else n
        if "." in n or int(n) >= 10:
            found.add(n)
    return found


def written() -> set[str]:
    pages = json.loads((FEB / "r2_reference.json").read_text(encoding="utf-8"))["pages"]
    pages |= json.loads((R3 / "heldout_reference.json").read_text(encoding="utf-8"))["pages"]
    found: set[str] = set()
    for page in pages.values():
        found |= informative(page if isinstance(page, str) else page["text"])
    return found


def run(db: str, video_id: str) -> dict:
    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    nb = queries.notebook(conn, video_id)
    notes = export.to_markdown(nb, "x", include_additions=False, include_board=False)
    said = " ".join(r[0] or "" for r in conn.execute("select text from chunks where video_id=?", (video_id,)))
    try:
        board = " ".join(r[0] or "" for r in conn.execute("select text from board where video_id=?", (video_id,)))
    except sqlite3.OperationalError:
        board = ""
    elements = [e for t in nb["topics"] for e in t["elements"]]
    return {"notes": notes, "said": said, "board": board, "topics": len(nb["topics"]), "elements": len(elements),
            "examples": sum(e["kind"] == "example" for e in elements),
            "from_board": notes.count("written on the board"), "words": len(re.findall(r"\w+", notes))}


def main() -> None:
    key = written()
    rows = []
    for label, db, vid, board in RUNS:
        r = run(db, vid)
        in_notes = informative(r["notes"])
        said = {n for n in key if n in informative(r["said"])}
        only = key - said
        unsupported = sorted(in_notes - informative(r["said"]) - informative(r["board"]))
        rows.append({"run": label, "video_id": vid, "board": board, "topics": r["topics"], "elements": r["elements"],
                     "examples": r["examples"], "words": r["words"],
                     "written_said": f"{len(said & in_notes)}/{len(said)}",
                     "written_only": f"{len(only & in_notes)}/{len(only)}",
                     "written_only_found": sorted(only & in_notes), "unsupported": unsupported})
    OUT.write_text(json.dumps({"written_numbers": sorted(key), "runs": rows}, indent=1), encoding="utf-8")
    print(f"{len(key)} written numbers (integers below 10 left out)")
    for x in rows:
        print(f"{x['run']:>7} board={x['board']!s:5} topics={x['topics']} elements={x['elements']} "
              f"examples={x['examples']} words={x['words']} said={x['written_said']} "
              f"written-only={x['written_only']} {x['written_only_found']} unsupported={x['unsupported']}")


if __name__ == "__main__":
    main()
