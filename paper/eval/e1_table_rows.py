"""E1: the truth-table rows of the live L3 run, labelled again with their column names (approved 3 Dec 2026).

Background. faithfulness.units_of joins a table row's cells with " | " and drops the caption and column names, so
the judge saw "True | True | True | True | False". The only table in the evaluation is in live run
ocw6001_l02_live_1125, update 10 (16:00): the model proposed 4 rows x 5 columns (A, B, A and B, A or B, not A);
the check stored the 4 rows with 3 columns (A, B, A and B). Matching by content words cannot tell such rows apart,
so the 4 proposed rows were marked kept and 3 of the 4 stored rows were counted as statements the system added.

This script:
  1. builds each row as "<caption>: <col> = <value>, ..." for the 4 proposed rows and the 4 stored rows;
  2. labels them with both judges (same prompt, same segment context as the original labelling, temperature 0),
     and labels the header-less versions with the second judge and the stored 4th row with the primary judge, so
     both judges have an original and a corrected version;
  3. writes results/live/ocw6001_l02_live_1125/statements_e1.jsonl: the original file with the table corrected
     (proposed rows: header labels, kept; the 3 spurious "added" rows removed; the stored rows are kept as a
     separate pool "live_stored_table" for reference) and results/e1_table_rows.json.
The original statements.jsonl is not changed.

    .venv\\Scripts\\python paper\\eval\\e1_table_rows.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

os.environ["EVAL_LECTURE"] = "live:ocw6001_l02_live_1125"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import faithfulness as fx  # noqa: E402  (loads the live L3 transcript; .env is loaded by common.config, never read here)

VID = "ocw6001_l02_live_1125"
FOLDER = HERE / "results" / "live" / VID
J1, J2 = "qwen/qwen3.8-27b", "openai/gpt-oss-120b"


def with_headers(caption: str, columns: list[str], row: list[str]) -> str:
    return f"{caption}: " + ", ".join(f"{c} = {v}" for c, v in zip(columns, row))


def main() -> None:
    raw_el = None
    for x in (FOLDER / "raw_replies.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(x)
        if r["stage"] == "live" and isinstance(r.get("data"), dict):
            for el in r["data"].get("elements") or []:
                if el.get("kind") == "table":
                    raw_el = el
    conn = sqlite3.connect(f"file:{(FOLDER / 'replay_edustream.db').as_posix()}?mode=ro", uri=True)
    body = conn.execute("SELECT body FROM drafts WHERE video_id = ? AND kind = 'table'", (VID,)).fetchone()[0]
    st_el = json.loads(body)
    t = 960.0
    units = {
        "proposed_headers": [{"text": with_headers(raw_el["caption"], raw_el["columns"], r), "t": t} for r in raw_el["rows"]],
        "stored_headers": [{"text": with_headers(st_el["caption"], st_el["columns"], r), "t": t} for r in st_el["rows"]],
        "proposed_bare": [{"text": " | ".join(r), "t": t} for r in raw_el["rows"]],
        "stored_bare": [{"text": " | ".join(r), "t": t} for r in st_el["rows"]],
    }
    plan = [(J1, "proposed_headers"), (J1, "stored_headers"), (J2, "proposed_headers"), (J2, "stored_headers"),
            (J2, "proposed_bare"), (J2, "stored_bare"), (J1, "stored_bare")]
    for model, tag in plan:
        fx.judge(model, units[tag], f"{tag}")
    # original labels (primary judge, no headers) from the statements file
    orig = [json.loads(x) for x in (FOLDER / "statements.jsonl").read_text(encoding="utf-8").splitlines()]
    orig_rows = [u for u in orig if u.get("kind") == "table"]
    report = {"raw_element": {"caption": raw_el["caption"], "columns": raw_el["columns"], "rows": raw_el["rows"]},
              "stored_element": {"caption": st_el["caption"], "columns": st_el["columns"], "rows": st_el["rows"]},
              "original_statements_file": [{"pool": u["pool"], "text": u["text"], "kept": u.get("kept"),
                                            "J1": u["labels"].get(J1)} for u in orig_rows],
              "relabelled": {tag: [{"text": u["text"], "J1": u.get("labels", {}).get(J1),
                                    "J2": u.get("labels", {}).get(J2)} for u in us] for tag, us in units.items()}}
    # corrected statements file: proposed rows carry the header labels; spurious "added" rows dropped;
    # stored rows (3 columns) kept for reference in their own pool, not counted in any note set
    corrected, k = [], 0
    for u in orig:
        if u.get("kind") == "table" and u["pool"] == "live_raw":
            v = units["proposed_headers"][k]
            k += 1
            corrected.append({**u, "text_judged": v["text"], "labels": {J1: v["labels"].get(J1)},
                              "contradicts": {J1: v["contradicts"].get(J1)}, "e1": "relabelled with headers"})
        elif u.get("kind") == "table" and u["pool"] == "live_extra":
            continue
        else:
            corrected.append(u)
    for v in units["stored_headers"]:
        corrected.append({"pool": "live_stored_table", "text": v["text"], "t": t, "kind": "table",
                          "labels": {J1: v["labels"].get(J1)}, "e1": "stored version of a retained row"})
    with (FOLDER / "statements_e1.jsonl").open("w", encoding="utf-8") as f:
        for u in corrected:
            f.write(json.dumps(u, ensure_ascii=False) + "\n")
    (HERE / "results" / "e1_table_rows.json").write_text(json.dumps(report, indent=2, ensure_ascii=False),
                                                          encoding="utf-8")
    print(json.dumps(report["relabelled"], indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
