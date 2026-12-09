"""Verifier against the lexical rule in the verifier's ACTUAL live context (RQ4). No model calls.

The offline comparison (verifier_baseline.py, audit_verifier_rules.py) sent the replay statements to the verifier
with the judges' context, not with the context the verifier reads live. The five counted live runs logged every
verifier prompt and reply (raw_replies.jsonl, stage "verifier"), so the verdicts the verifier gave live, in its own
context (CONTEXT_S = 360 s ending at the update; the stretch for a topic pass), can be attached to the live
statements without a new call.

Per statement (raw model statements of the live runs, primary-judge labels):
  verdict     OBSERVED  the live verifier's verdict, matched by exact statement text to the numbered statements of
                        the verifier prompt (normalised whitespace as a fallback); table rows have none by design
  kept        OBSERVED  the statement survived the full check as run (verifier + value rule + other rules)
  lexical_op  COUNTERFACTUAL  sn.grounded(statement, E) with E = the reply's own transcript span (drafts: exactly
                        the update's 90 s block, read from the prompt) or, for topic passes, the stretch chunks within
                        [t - 90 s, t + 100 s) (approximation: anchor = recorded time t)
  unsaid_op   COUNTERFACTUAL  numbers_in(statement) - numbers_in(E)
  reason      the agent's logged removal reason, matched by the first 40 characters of the statement (approximation)

    .venv\\Scripts\\python paper\\eval\\verifier_live_context.py      writes results/verifier_live_context.json
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from agents import study_notes as sn  # noqa: E402
from agents import verifier as vf  # noqa: E402
from agents.text import numbers_in  # noqa: E402

RES = HERE / "results" / "live"
LIVE = {"L1": "hypothesis_live_1130", "L2": "ocw6001_l01_live_1128", "L3": "ocw6001_l02_live_1125",
        "L4": "ocw6006_l01_live_1126", "L5": "ocw6006_l02_live_1127"}
J1 = "qwen/qwen3.8-27b"
STRICT = "--strict" in sys.argv  # kept recomputed within the statement's own reply (match_validation.py --strict)
E1 = "--e1" in sys.argv          # use statements_e1.jsonl (E1 correction of the L3 table rows) where it exists
SENT_FLAGS = ("sentence_unsupported", "item_unsupported", "number_unsaid", "filler", "cascade", "repeat")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def span_of(user: str) -> tuple[float, float]:
    """The reply's transcript span, as paper/eval/faithfulness.py computes it (statement times use the same)."""
    head = user.split("NOTE STATEMENTS:")[0]
    m = re.search(r"Transcript, (\d+):(\d{2})-(\d+):(\d{2})", head)
    if m:
        return int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    ts = [int(a) * 60 + int(b) for a, b in re.findall(r"\[(\d+):(\d{2})\]", head)]
    return (min(ts), max(ts) + 10) if ts else (0.0, 1e9)


def load(L: str, vid: str) -> tuple[list[dict], dict]:
    folder = RES / vid
    replies = [json.loads(x) for x in (folder / "raw_replies.jsonl").read_text(encoding="utf-8").splitlines()]
    conn = sqlite3.connect(f"file:{(folder / 'replay_edustream.db').as_posix()}?mode=ro", uri=True)
    chunks = [dict(zip(("start_time", "end_time", "text"), r)) for r in
              conn.execute("SELECT start_time, end_time, text FROM chunks WHERE video_id = ? ORDER BY start_time", (vid,))]
    flags = []
    for table in ("live_updates", "passes"):
        for (q,) in conn.execute(f"SELECT quality_flags FROM {table}"):
            flags += json.loads(q or "[]")

    # live verdicts by statement text (stage of the verified reply: update or pass)
    verdicts: dict[tuple[str, str], str] = {}
    for r in replies:
        if r["stage"] != "verifier" or not r["ok"] or not isinstance(r["data"], dict):
            continue
        stage = "live" if r.get("update") is not None else "consolidation"
        listed = r["user"].split("NOTE STATEMENTS:\n", 1)[-1].splitlines()
        texts = {}
        for line in listed:
            m = re.match(r"(\d+)\. (.*)$", line)
            if m:
                texts[int(m[1])] = m[2]
        for x in r["data"].get("verdicts") or []:
            try:
                j, v = int(x["id"]), str(x.get("verdict", "")).upper()
            except (KeyError, TypeError, ValueError):
                continue
            if j in texts and v in ("SUPPORTED", "UNSUPPORTED"):
                verdicts[(stage, texts[j])] = v
                verdicts[(stage, "~" + norm(texts[j]))] = v

    # calls: same enumeration as faithfulness.raw_units
    calls = {}
    for stage in ("live", "consolidation"):
        for i, r in enumerate(x for x in replies if x["stage"] == stage):
            a, b = span_of(r["user"]) if stage == "live" else (None, None)
            complete = None
            if r["ok"] and isinstance(r["data"], dict):
                cands = vf.candidates(r["data"])
                complete = all((stage, c) in verdicts or (stage, "~" + norm(c)) in verdicts for c in cands)
            calls[(stage, i)] = {"span": (a, b), "verifier_complete": complete}

    sfile = folder / ("statements_strict.jsonl" if STRICT else "statements_e1.jsonl")
    if not ((E1 or STRICT) and sfile.exists()):
        sfile = folder / "statements.jsonl"
    units = [json.loads(x) for x in sfile.read_text(encoding="utf-8").splitlines()]
    rows = []
    for u in units:
        if u["pool"] not in ("live_raw", "final_raw") or not (u.get("labels") or {}).get(J1):
            continue
        stage = "live" if u["pool"] == "live_raw" else "consolidation"
        t = float(u["t"])
        if stage == "live":
            a, b = calls[(stage, u["call"])]["span"]
        else:
            a, b = t - 90.0, t + 100.0
        ev = " ".join(c["text"] or "" for c in chunks if c["end_time"] > a and c["start_time"] < b)
        v = verdicts.get((stage, u["text"])) or verdicts.get((stage, "~" + norm(u["text"])))
        reason = "kept"
        if not u["kept"]:
            hits = [f for f in flags if u["text"][:40] in f and f.startswith(SENT_FLAGS)]
            if not hits:
                reason = "element-level"
            else:
                kinds = {re.match(r"[a-z_]+(\(verifier\))?", h).group(0) for h in hits}
                reason = next((k for k in ("number_unsaid", "filler", "repeat", "cascade",
                                           "sentence_unsupported(verifier)", "item_unsupported(verifier)",
                                           "sentence_unsupported", "item_unsupported") if k in kinds), "other")
        rows.append({"lecture": L, "pool": u["pool"], "kind": u.get("kind"), "text": u["text"], "t": t,
                     "call": u["call"], "kept": u["kept"], "label": u["labels"][J1], "verdict": v,
                     "verifier_complete": calls[(stage, u["call"])]["verifier_complete"], "reason": reason,
                     "lexical_op": sn.grounded(u["text"], ev),
                     "unsaid_op": bool(numbers_in(u["text"]) - numbers_in(ev))})
    return rows, {"verifier_calls": sum(r["stage"] == "verifier" for r in replies),
                  "verifier_calls_ok": sum(r["stage"] == "verifier" and r["ok"] for r in replies),
                  "calls_verified_completely": sum(bool(c["verifier_complete"]) for c in calls.values()),
                  "calls_with_reply": sum(c["verifier_complete"] is not None for c in calls.values())}


OTHER = ("filler", "repeat", "cascade", "element-level", "number_unsaid", "other")
RULES = {
    "full check as run: verifier + value + other rules (OBSERVED)": lambda r: not r["kept"],
    "verifier alone, live context (OBSERVED verdicts)": lambda r: r["verdict"] == "UNSUPPORTED",
    "verifier + value rule (verdicts observed, value rule recomputed)":
        lambda r: r["verdict"] == "UNSUPPORTED" or r["unsaid_op"],
    "lexical + value rule (COUNTERFACTUAL)": lambda r: r["lexical_op"] < sn.SENTENCE_MIN or r["unsaid_op"],
    "full check with the lexical rule in place of the verifier (COUNTERFACTUAL)":
        lambda r: r["reason"] in OTHER or r["lexical_op"] < sn.SENTENCE_MIN or r["unsaid_op"],
}


def score(rows: list[dict]) -> dict:
    n_u = sum(r["label"] == "UNSUPPORTED" for r in rows)
    out = {"statements": len(rows), "unsupported": n_u, "rules": {}}
    for name, rej in RULES.items():
        R = [r for r in rows if rej(r)]
        K = [r for r in rows if not rej(r)]
        c = Counter(r["label"] for r in R)
        out["rules"][name] = {
            "rejected": len(R), "rejected_pct": round(100 * len(R) / len(rows), 1),
            "unsupported": c["UNSUPPORTED"], "partial": c["PARTIAL"], "supported": c["SUPPORTED"],
            "precision": round(c["UNSUPPORTED"] / len(R), 2) if R else None,
            "recall": round(c["UNSUPPORTED"] / n_u, 2) if n_u else None,
            "unsupported_retained_pct": round(100 * sum(r["label"] == "UNSUPPORTED" for r in K) / len(K), 1),
            "value_unsaid_retained": sum(r["unsaid_op"] for r in K)}
    return out


def main() -> None:
    rows, meta = [], {}
    for L, vid in LIVE.items():
        r, m = load(L, vid)
        rows += r
        meta[L] = m
    checkable = [r for r in rows if r["kind"] != "table"]
    out = {"meta": meta,
           "coverage": {"statements": len(rows), "with_live_verdict": sum(bool(r["verdict"]) for r in rows),
                        "table_rows": sum(r["kind"] == "table" for r in rows),
                        "non_table_without_verdict": sum(not r["verdict"] for r in checkable),
                        "in_calls_without_complete_verdicts": sum(r["verifier_complete"] is False for r in rows)},
           "removal_reasons": dict(Counter(r["reason"] for r in rows)),
           "removed_by_reason_and_label": {f"{k} / {lab}": n for (k, lab), n in sorted(
               Counter((r["reason"], r["label"]) for r in rows if not r["kept"]).items())},
           "all": score(rows), "drafts": score([r for r in rows if r["pool"] == "live_raw"]),
           "topics": score([r for r in rows if r["pool"] == "final_raw"]),
           "verdict_vs_lexical": dict(Counter((r["verdict"], r["lexical_op"] >= sn.SENTENCE_MIN) for r in checkable
                                              if r["verdict"]).items()) and
           {f"{v} / lexical {'pass' if ok else 'fail'}": n for (v, ok), n in
            Counter((r["verdict"], r["lexical_op"] >= sn.SENTENCE_MIN) for r in checkable if r["verdict"]).items()}}
    (HERE / "results" / ("verifier_live_context_e1_strict.json" if STRICT else "verifier_live_context_e1.json" if E1 else "verifier_live_context.json")).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("coverage", "removed_by_reason_and_label", "verdict_vs_lexical")}, indent=1))
    for part in ("all", "drafts", "topics"):
        s = out[part]
        print(f"\n== {part}: {s['statements']} statements, {s['unsupported']} unsupported")
        for name, m in s["rules"].items():
            print(f"  {name[:75]:75s} rej {m['rejected']:4d} ({m['rejected_pct']:4.1f}%) U/P/S {m['unsupported']}/"
                  f"{m['partial']}/{m['supported']} prec {m['precision']} rec {m['recall']} "
                  f"U-left {m['unsupported_retained_pct']}% val-left {m['value_unsaid_retained']}")


if __name__ == "__main__":
    main()
