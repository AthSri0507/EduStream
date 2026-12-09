"""Audit of the five-rule comparison (paper, RQ4 offline, tab:verifier). No model calls.

Rebuilds, from stored artefacts only, every rule of the comparison on the raw model statements of the five replays:
  * results[/<lecture>]/verifier.jsonl     raw statements (live_raw, final_raw), their "kept" flag and the offline
                                           verifier verdict (gpt-oss-20b, judges' context)
  * results[/<lecture>]/statements.jsonl   judge labels
  * results[/<lecture>]/replay_edustream.db the agent's quality flags (why a sentence was removed)
  * data/<lecture>_chunks.jsonl            the transcript the replay used

Two versions of the rules are computed side by side:
  ORIGINAL     the method behind the manuscript table (reconstructed from the analysis session; it was never saved):
               "value rule" = the evaluation measure (number not said within +-450 s of the statement time),
               lexical rejections = statements whose removal the agent logged as sentence/item_unsupported
               (matched by the first 40 characters of the statement).
  OPERATIONAL  the rules as the agent applies them, recomputed for every statement:
               evidence E = the update's 90 s block (drafts) or the anchor chunk +-9 chunks (topic passes),
               lexical rule = share of distinct content words in E >= 0.40, value rule = numbers_in(x) - numbers_in(E).
               Approximation: the anchor is the statement's recorded time t (the quote's first chunk), so a quote
               spanning several chunks gets a slightly smaller E than the agent used.

"kept" (full check as run) is OBSERVED: the statement is near-identical (content-word similarity >= 0.8) to a
statement in the replay's stored notes. Every other rule is a COUNTERFACTUAL estimate.

    .venv\\Scripts\\python paper\\eval\\audit_verifier_rules.py      writes results/audit_verifier_rules.json
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from agents import study_notes as sn  # noqa: E402
from agents.text import numbers_in  # noqa: E402

RES = HERE / "results"
LECTURES = {"hypothesis": "run3_chunks.jsonl", "ocw6001_l01": "ocw6001_l01_chunks.jsonl",
            "ocw6001_l02": "ocw6001_l02_chunks.jsonl", "ocw6006_l01": "ocw6006_l01_chunks.jsonl",
            "ocw6006_l02": "ocw6006_l02_chunks.jsonl"}
JUDGES = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"]
SEG, PAD = 360.0, 90.0
STRICT = "--strict" in sys.argv      # kept from match_validation.py --strict (own-reply matching)
SENT_FLAGS = ("sentence_unsupported", "item_unsupported", "number_unsaid", "filler", "cascade", "repeat")


def folder(lec: str) -> Path:
    return RES if lec == "hypothesis" else RES / lec


def text_between(chunks, a: float, b: float) -> str:
    return " ".join(c.get("text") or "" for c in chunks if c["end_time"] > a and c["start_time"] < b)


def load(lec: str) -> list[dict]:
    chunks = [json.loads(x) for x in (HERE / "data" / LECTURES[lec]).read_text(encoding="utf-8").splitlines()]
    labels = {}
    for x in (folder(lec) / "statements.jsonl").read_text(encoding="utf-8").splitlines():
        u = json.loads(x)
        labels[(u["pool"], u["text"], u["t"])] = u.get("labels") or {}
    conn = sqlite3.connect(f"file:{(folder(lec) / 'replay_edustream.db').as_posix()}?mode=ro", uri=True)
    flags = []
    for table in ("live_updates", "passes"):
        for (q,) in conn.execute(f"SELECT quality_flags FROM {table}"):
            flags += json.loads(q or "[]")
    strict_kept = {}
    sp = folder(lec) / "statements_strict.jsonl"
    if STRICT and sp.exists():
        for x in sp.read_text(encoding="utf-8").splitlines():
            v = json.loads(x)
            if "kept_original" in v:
                strict_kept[(v["pool"], v["text"], v["t"])] = v["kept"]
    rows = []
    for x in (folder(lec) / "verifier.jsonl").read_text(encoding="utf-8").splitlines():
        u = json.loads(x)
        u["kept"] = strict_kept.get((u["pool"], u["text"], u["t"]), u["kept"])
        t = float(u["t"])
        # ORIGINAL value measure: +-450 s around t (paper/eval/faithfulness.py, unsaid())
        eval_ev = text_between(chunks, t - PAD - SEG, t + SEG + PAD)
        # OPERATIONAL evidence E
        if u["pool"] == "live_raw":
            k = int(t // 90)
            op_ev = text_between(chunks, k * 90.0, (k + 1) * 90.0)
        else:
            op_ev = text_between(chunks, t - 90.0, t + 100.0)
        reason = "kept"
        if not u["kept"]:
            key = u["text"][:40]
            hits = [f for f in flags if key in f and f.startswith(SENT_FLAGS)]
            if not hits:
                reason = "element-level"
            else:
                kinds = {re.match(r"[a-z_]+", h).group(0) for h in hits}
                reason = next(k for k in ("number_unsaid", "filler", "repeat", "cascade", "sentence_unsupported",
                                          "item_unsupported") if k in kinds)
        rows.append({"lecture": lec, "pool": u["pool"], "text": u["text"], "t": t, "kept": u["kept"],
                     "verdict": u.get("verdict"), "labels": labels.get((u["pool"], u["text"], u["t"]), {}),
                     "reason": reason,
                     "unsaid_eval": bool(numbers_in(u["text"]) - numbers_in(eval_ev)),
                     "unsaid_op": bool(numbers_in(u["text"]) - numbers_in(op_ev)),
                     "lexical_op": sn.grounded(u["text"], op_ev)})
    return rows


OTHER = ("filler", "repeat", "cascade", "element-level", "number_unsaid")
RULES = {
    "ORIGINAL lexical + value": lambda r: r["reason"] in ("sentence_unsupported", "item_unsupported") or r["unsaid_eval"],
    "verifier alone": lambda r: r["verdict"] == "UNSUPPORTED",
    "ORIGINAL verifier + value": lambda r: r["unsaid_eval"] or r["verdict"] == "UNSUPPORTED",
    "full check as run (observed)": lambda r: not r["kept"],
    "ORIGINAL full check with verifier": lambda r: r["reason"] in OTHER or r["unsaid_eval"] or r["verdict"] == "UNSUPPORTED",
    "OPERATIONAL lexical + value": lambda r: r["lexical_op"] < sn.SENTENCE_MIN or r["unsaid_op"],
    "OPERATIONAL verifier + value": lambda r: r["unsaid_op"] or r["verdict"] == "UNSUPPORTED",
    "OPERATIONAL full check with verifier": lambda r: r["reason"] in OTHER or r["unsaid_op"] or r["verdict"] == "UNSUPPORTED",
}


def score(rows: list[dict], judge: str) -> dict:
    us = [r for r in rows if r["labels"].get(judge)]
    n_unsup = sum(r["labels"][judge] == "UNSUPPORTED" for r in us)
    out = {"statements": len(us), "unsupported": n_unsup, "rules": {}}
    for name, rej in RULES.items():
        R = [r for r in us if rej(r)]
        K = [r for r in us if not rej(r)]
        lab = Counter(r["labels"][judge] for r in R)
        out["rules"][name] = {
            "rejected": len(R), "rejected_pct": round(100 * len(R) / len(us), 1),
            "rejected_unsupported": lab["UNSUPPORTED"], "rejected_partial": lab["PARTIAL"],
            "rejected_supported": lab["SUPPORTED"],
            "precision": round(lab["UNSUPPORTED"] / len(R), 3) if R else None,
            "recall": round(lab["UNSUPPORTED"] / n_unsup, 3) if n_unsup else None,
            "retained": len(K),
            "unsupported_retained_pct": round(100 * sum(r["labels"][judge] == "UNSUPPORTED" for r in K) / len(K), 1),
            "unsaid_eval_retained": sum(r["unsaid_eval"] for r in K),
            "unsaid_op_retained": sum(r["unsaid_op"] for r in K)}
    return out


def main() -> None:
    rows = [r for lec in LECTURES for r in load(lec)]
    out = {"statements_total": len(rows), "by_pool": dict(Counter(r["pool"] for r in rows)),
           "removal_reasons": dict(Counter(r["reason"] for r in rows)),
           "with_verdict": sum(bool(r["verdict"]) for r in rows),
           "unsaid_eval": sum(r["unsaid_eval"] for r in rows), "unsaid_op": sum(r["unsaid_op"] for r in rows),
           "unsaid_eval_not_op": sum(r["unsaid_eval"] and not r["unsaid_op"] for r in rows),
           "unsaid_op_not_eval": sum(r["unsaid_op"] and not r["unsaid_eval"] for r in rows),
           "by_judge": {j: score(rows, j) for j in JUDGES}}
    (RES / ("audit_verifier_rules_strict.json" if STRICT else "audit_verifier_rules.json")).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print({k: v for k, v in out.items() if k != "by_judge"})
    for j in JUDGES:
        s = out["by_judge"][j]
        print(f"\n== {j}: {s['statements']} statements, {s['unsupported']} unsupported")
        print(f"{'rule':40s} {'rej':>4s} {'rej%':>5s} {'U':>3s} {'P':>3s} {'S':>3s} {'prec':>5s} {'rec':>5s} "
              f"{'Uleft%':>6s} {'valE':>4s} {'valOp':>5s}")
        for name, m in s["rules"].items():
            print(f"{name:40s} {m['rejected']:4d} {m['rejected_pct']:5.1f} {m['rejected_unsupported']:3d} "
                  f"{m['rejected_partial']:3d} {m['rejected_supported']:3d} {m['precision']:5.2f} {m['recall']:5.2f} "
                  f"{m['unsupported_retained_pct']:6.1f} {m['unsaid_eval_retained']:4d} {m['unsaid_op_retained']:5d}")


if __name__ == "__main__":
    main()
