"""Review item 8, analysis: the lexical transcript check against an LLM verifier (gpt-oss-20b), on the same raw model
statements of the five lectures, scored against each judge's labels. A check "rejects" a statement it would keep
out of the notes; it is right when the judge labelled that statement UNSUPPORTED.

    .venv\\Scripts\\python paper\\eval\\verifier_analysis.py           writes results/verifier_analysis.json
Set LABELS_DIR to read the judges' labels from another folder laid out like results/ (used for provisional numbers).
"""
import json
import math
import os
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
LAB = Path(os.environ["LABELS_DIR"]) if os.environ.get("LABELS_DIR") else RES
LECTURES = ["hypothesis", "ocw6001_l01", "ocw6001_l02", "ocw6006_l01", "ocw6006_l02"]
JUDGES = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"]


def folder(base: Path, lec: str) -> Path:
    return base if lec == "hypothesis" else base / lec


def wilson(k: int, n: int, z: float = 1.96):
    if n == 0:
        return None
    p, d = k / n, 1 + z * z / n
    c, h = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(100 * max(0.0, c - h), 1), round(100 * (c + h), 1)]


rows = []
for lec in LECTURES:
    vf = folder(RES, lec) / "verifier.jsonl"
    if not vf.exists():
        continue
    labels = {}
    for x in (folder(LAB, lec) / "statements.jsonl").read_text(encoding="utf-8").splitlines():
        u = json.loads(x)
        labels[(u["pool"], u["text"], u["t"])] = u.get("labels") or {}
    for x in vf.read_text(encoding="utf-8").splitlines():
        u = json.loads(x)
        rows.append({**u, "lecture": lec, "labels": labels.get((u["pool"], u["text"], u["t"]), {})})

checks = {
    "lexical check (EduStream)": lambda u: not u["kept"],
    "LLM verifier (gpt-oss-20b)": lambda u: u["verdict"] == "UNSUPPORTED",
    "either (lexical, then verifier)": lambda u: (not u["kept"]) or u["verdict"] == "UNSUPPORTED",
    "both must reject": lambda u: (not u["kept"]) and u["verdict"] == "UNSUPPORTED",
}
out = {"lectures": sorted({r["lecture"] for r in rows}), "statements": len(rows),
       "with_verdict": sum(bool(r["verdict"]) for r in rows), "by_judge": {}}
for j in JUDGES:
    us = [r for r in rows if r["verdict"] and r["labels"].get(j)]
    unsup = sum(r["labels"][j] == "UNSUPPORTED" for r in us)
    res = {"statements": len(us), "unsupported": unsup, "unsupported_pct": round(100 * unsup / len(us), 1) if us else None}
    for name, rej in checks.items():
        r_ = [u for u in us if rej(u)]
        kept = [u for u in us if not rej(u)]
        tp = sum(u["labels"][j] == "UNSUPPORTED" for u in r_)
        res[name] = {
            "rejected": len(r_), "rejected_pct": round(100 * len(r_) / len(us), 1) if us else None,
            "precision": round(tp / len(r_), 3) if r_ else None,
            "recall": round(tp / unsup, 3) if unsup else None,
            "rejected_but_supported": sum(u["labels"][j] == "SUPPORTED" for u in r_),
            "unsupported_left_pct": round(100 * sum(u["labels"][j] == "UNSUPPORTED" for u in kept) / len(kept), 1)
            if kept else None,
            "unsupported_left_ci": wilson(sum(u["labels"][j] == "UNSUPPORTED" for u in kept), len(kept)),
        }
    out["by_judge"][j] = res
calls = [json.loads(x) for x in (RES / "verifier_calls.jsonl").read_text(encoding="utf-8").splitlines()] \
    if (RES / "verifier_calls.jsonl").exists() else []
if calls:
    n = out["with_verdict"] or 1
    out["cost"] = {"calls": len(calls), "tokens": sum(c["tokens"] for c in calls),
                   "tokens_per_statement": round(sum(c["tokens"] for c in calls) / n, 1),
                   "median_call_latency_s": round(statistics.median(c["latency_s"] for c in calls), 2),
                   "share_of_daily_free_tier_per_lecture_pct":
                       round(100 * sum(c["tokens"] for c in calls) / max(1, len(out["lectures"])) / 200_000, 1)}
(RES / "verifier_analysis.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
print(json.dumps(out, indent=1))
