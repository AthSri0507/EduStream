"""Audit of the value rule against the "unsaid value" measure (paper, RQ3 and RQ4). No model calls.

Operational value rule (agents/study_notes.py): numbers_in(statement) must occur in E, where E is the update's own
90 s block for drafts and the anchor chunk +-9 chunks within the stretch for topic passes. It is applied to paragraph
and example sentences and list items, not to table rows or code.
Evaluation measure (paper/eval/faithfulness.py, unsaid()): numbers_in(statement) must occur within t +- 450 s.

For every statement set this script counts statements with a data value, how many fail each window, and which
element kinds (table rows, added statements) bypass the operational rule.

    .venv\\Scripts\\python paper\\eval\\audit_values.py        writes results/audit_values.json
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from agents.text import numbers_in  # noqa: E402

RES = HERE / "results"
SETS = {"L1": ("statements.jsonl", "run3_chunks.jsonl"), "L2": ("ocw6001_l01/statements.jsonl", "ocw6001_l01_chunks.jsonl"),
        "L3": ("ocw6001_l02/statements.jsonl", "ocw6001_l02_chunks.jsonl"),
        "L4": ("ocw6006_l01/statements.jsonl", "ocw6006_l01_chunks.jsonl"),
        "L5": ("ocw6006_l02/statements.jsonl", "ocw6006_l02_chunks.jsonl")}


def between(chunks, a, b):
    return " ".join(c.get("text") or "" for c in chunks if c["end_time"] > a and c["start_time"] < b)


def main() -> None:
    out = {}
    tally = Counter()
    examples = []
    for L, (sf, cf) in SETS.items():
        chunks = [json.loads(x) for x in (HERE / "data" / cf).read_text(encoding="utf-8").splitlines()]
        for x in (RES / sf).read_text(encoding="utf-8").splitlines():
            u = json.loads(x)
            pool, t = u["pool"], float(u["t"])
            stored = (pool in ("live_raw", "final_raw") and u.get("kept")) or pool.endswith("_extra")
            group = {"live_raw": "drafts", "final_raw": "topics", "live_extra": "drafts", "final_extra": "topics"}.get(pool, pool)
            nums = numbers_in(u["text"])
            if not nums:
                tally[(group, "stored" if stored else "proposed", "no value")] += 1
                continue
            ev_eval = between(chunks, t - 450, t + 450)
            if pool in ("live_raw", "live_extra"):
                k = int(t // 90)
                ev_op = between(chunks, k * 90.0, (k + 1) * 90.0)
            else:
                ev_op = between(chunks, t - 90.0, t + 100.0)
            fail_eval, fail_op = bool(nums - numbers_in(ev_eval)), bool(nums - numbers_in(ev_op))
            is_row = " | " in u["text"]
            for scope in (["proposed"] if pool.endswith("_raw") else []) + (["stored"] if stored else []):
                key = (group, scope)
                tally[key + ("with value",)] += 1
                tally[key + ("fails eval window",)] += fail_eval
                tally[key + ("fails operational window",)] += fail_op
                tally[key + ("table row with value",)] += is_row
            if pool not in ("live_raw", "final_raw", "live_extra", "final_extra"):
                tally[(pool, "all", "with value")] += 1
                tally[(pool, "all", "fails eval window")] += fail_eval
                tally[(pool, "all", "fails operational-like 90 s window")] += bool(
                    nums - numbers_in(between(chunks, t - 90, t + 100)))
            if stored and (fail_op or is_row):
                examples.append({"lecture": L, "pool": pool, "t": t, "text": u["text"][:160], "row": is_row,
                                 "fails_op": fail_op, "fails_eval": fail_eval, "label": (u.get("labels") or {}).get("qwen/qwen3.8-27b")})
    out["counts"] = {" / ".join(k): v for k, v in sorted(tally.items())}
    out["stored_examples_bypassing_or_failing_operational_window"] = examples
    (RES / "audit_values.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    for k, v in out["counts"].items():
        print(f"{k:60s} {v}")
    print("\nstored statements that are table rows with a value, or fail the reconstructed operational window:")
    for e in examples:
        print(" ", e)


if __name__ == "__main__":
    main()
