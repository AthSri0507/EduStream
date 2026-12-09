"""Statistics for RQ3 from paper/eval/results/statements.jsonl (written by faithfulness.py with both judges):
  * Wilson 95% intervals for the unsupported share of every variant
  * Fisher exact tests: raw vs checked, post-lecture baseline vs checked
  * the check as a detector: precision and recall of "rejected" against the judges' labels, and a sweep of the
    lexical threshold (sensitivity analysis), using statements both judges labelled
No model calls.

    .venv\\Scripts\\python paper\\eval\\analyze.py          writes paper/eval/results/analysis.json
"""
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import faithfulness as F  # noqa: E402

PRIMARY, SECOND = "qwen/qwen3.8-27b", "openai/gpt-oss-120b"
S = [json.loads(x) for x in (HERE / "results" / "statements.jsonl").read_text(encoding="utf-8").splitlines()]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(100 * (c - h), 1), round(100 * (c + h), 1)


def fisher(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher exact test for [[a, b], [c, d]]."""
    n1, n2, k = a + b, c + d, a + c
    total = math.comb(n1 + n2, k)

    def p(x):
        return math.comb(n1, x) * math.comb(n2, k - x) / total
    obs = p(a)
    lo, hi = max(0, k - n2), min(k, n1)
    return round(min(1.0, sum(p(x) for x in range(lo, hi + 1) if p(x) <= obs * (1 + 1e-9))), 5)


def lab(u, m):
    return (u.get("labels") or {}).get(m)


def bad(u, m) -> bool:          # not fully supported
    return lab(u, m) in ("UNSUPPORTED", "PARTIAL")


def unsup(u, m) -> bool:
    return lab(u, m) == "UNSUPPORTED"


pools = {}
for u in S:
    pools.setdefault(u["pool"], []).append(u)
variants = {
    "live_raw": pools["live_raw"],
    "live_checked": [u for u in pools["live_raw"] if u["kept"]] + pools.get("live_extra", []),
    "final_raw": pools["final_raw"],
    "final_checked": [u for u in pools["final_raw"] if u["kept"]] + pools.get("final_extra", []),
    "posthoc": pools["posthoc"],
    "extractive": pools["extractive"],
}
out = {"variants": {}}
for name, us in variants.items():
    row = {"n": len(us)}
    for m in (PRIMARY, SECOND):
        lab_us = [u for u in us if lab(u, m)]
        k_u, k_b, n = sum(unsup(u, m) for u in lab_us), sum(bad(u, m) for u in lab_us), len(lab_us)
        row[m] = {"n": n, "unsupported": k_u, "unsupported_pct": round(100 * k_u / n, 1) if n else None,
                  "unsupported_ci": wilson(k_u, n), "not_fully_supported": k_b,
                  "not_fully_supported_pct": round(100 * k_b / n, 1) if n else None,
                  "not_fully_supported_ci": wilson(k_b, n)}
    out["variants"][name] = row


def test(v1, v2, m, what):
    a = out["variants"][v1][m][what]
    n1 = out["variants"][v1][m]["n"]
    c = out["variants"][v2][m][what]
    n2 = out["variants"][v2][m]["n"]
    return {"compare": f"{v1} vs {v2}", "judge": m, "measure": what, "p": fisher(a, n1 - a, c, n2 - c)}


out["tests"] = [test(a, b, m, w) for a, b in (("live_raw", "live_checked"), ("final_raw", "final_checked"),
                                               ("posthoc", "final_checked"), ("posthoc", "live_checked"))
                for m in (PRIMARY, SECOND) for w in ("unsupported", "not_fully_supported")]

# the check as a detector of unsupported content, on raw statements both judges agree on
raw = pools["live_raw"] + pools["final_raw"]
for m in (PRIMARY, SECOND):
    us = [u for u in raw if lab(u, m)]
    tp = sum((not u["kept"]) and unsup(u, m) for u in us)
    fp = sum((not u["kept"]) and not unsup(u, m) for u in us)
    fn = sum(u["kept"] and unsup(u, m) for u in us)
    out.setdefault("check_as_detector", {})[m] = {
        "statements": len(us), "rejected": tp + fp, "unsupported": tp + fn,
        "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "recall": round(tp / (tp + fn), 3) if tp + fn else None,
        "rejected_but_supported": sum((not u["kept"]) and lab(u, m) == "SUPPORTED" for u in us)}

# sensitivity of the lexical threshold (lexical support against the segment, as in faithfulness.py)
sweep = []
both = [u for u in raw if lab(u, PRIMARY) and lab(u, SECOND)]
for u in both:
    u["lex"] = F.lexical(u)
for tau in (0.2, 0.3, 0.4, 0.5, 0.6):
    row = {"tau": tau}
    for m in (PRIMARY, SECOND):
        rej = [u for u in both if u["lex"] < tau]
        kept = [u for u in both if u["lex"] >= tau]
        row[m] = {"kept_pct": round(100 * len(kept) / len(both), 1),
                  "unsupported_in_kept_pct": round(100 * sum(unsup(u, m) for u in kept) / len(kept), 1) if kept else None,
                  "supported_rejected_pct": round(100 * sum(lab(u, m) == "SUPPORTED" for u in rej)
                                                  / max(1, sum(lab(u, m) == "SUPPORTED" for u in both)), 1)}
    sweep.append(row)
out["threshold_sweep_raw_statements"] = {"n": len(both), "rows": sweep}

# agreement
pairs = [(lab(u, PRIMARY), lab(u, SECOND)) for u in S if lab(u, PRIMARY) and lab(u, SECOND)]
out["agreement"] = {"pairs": len(pairs), "raw_agreement_pct": round(100 * sum(a == b for a, b in pairs) / len(pairs), 1),
                    "kappa_3class": F.kappa([a for a, _ in pairs], [b for _, b in pairs]),
                    "kappa_supported_vs_not": F.kappa(["S" if a == "SUPPORTED" else "N" for a, _ in pairs],
                                                      ["S" if b == "SUPPORTED" else "N" for _, b in pairs]),
                    "kappa_unsupported_vs_not": F.kappa(["U" if a == "UNSUPPORTED" else "N" for a, _ in pairs],
                                                        ["U" if b == "UNSUPPORTED" else "N" for _, b in pairs])}
(HERE / "results" / "analysis.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
print(json.dumps(out, indent=2))
