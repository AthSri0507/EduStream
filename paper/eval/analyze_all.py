"""RQ3 across all lectures: per-lecture rates, pooled rates with Wilson 95% intervals, Cochran-Mantel-Haenszel tests
stratified by lecture (raw vs checked; post-lecture baseline vs checked), the check as a detector, unsaid values, and
inter-judge agreement. Reads every finished lecture's statements.jsonl (combined judges). No model calls.

    .venv\\Scripts\\python paper\\eval\\analyze_all.py          writes paper/eval/results/analysis_all.json
"""
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
J1, J2 = "qwen/qwen3.8-27b", "openai/gpt-oss-120b"
sys.path.insert(0, str(HERE))
from faithfulness import kappa  # noqa: E402


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(100 * max(0.0, c - h), 1), round(100 * (c + h), 1)


def fisher(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher exact test for [[a, b], [c, d]]."""
    n1, n2, k = a + b, c + d, a + c
    total = math.comb(n1 + n2, k)

    def pr(x):
        return math.comb(n1, x) * math.comb(n2, k - x) / total
    obs = pr(a)
    lo, hi = max(0, k - n2), min(k, n1)
    return round(min(1.0, sum(pr(x) for x in range(lo, hi + 1) if pr(x) <= obs * (1 + 1e-9))), 5)


FILES = {"hypothesis": RES / "statements.jsonl"}
for d in sorted(p for p in RES.iterdir() if p.is_dir() and (p / "statements.jsonl").exists()):
    prog = json.loads((RES / "progress.json").read_text(encoding="utf-8")).get(d.name, {}) \
        if (RES / "progress.json").exists() else {}
    if prog.get("combined", {}).get("status") == "done":
        FILES[d.name] = d / "statements.jsonl"


def lab(u, m):
    return (u.get("labels") or {}).get(m)


def variants(units):
    pools = {}
    for u in units:
        pools.setdefault(u["pool"], []).append(u)
    return {"live_raw": pools.get("live_raw", []),
            "live_checked": [u for u in pools.get("live_raw", []) if u["kept"]] + pools.get("live_extra", []),
            "final_raw": pools.get("final_raw", []),
            "final_checked": [u for u in pools.get("final_raw", []) if u["kept"]] + pools.get("final_extra", []),
            "posthoc": pools.get("posthoc", []), "extractive": pools.get("extractive", [])}


def counts(us, m, what="UNSUPPORTED"):
    labelled = [u for u in us if lab(u, m)]
    return sum(lab(u, m) == what for u in labelled), len(labelled)


def cmh(strata):
    """strata: list of (a, n1, c, n2) = events/total in group 1 and group 2. Returns (pooled OR, p) with continuity."""
    num = den = s_a = s_e = s_v = 0.0
    for a, n1, c, n2 in strata:
        n = n1 + n2
        if n1 == 0 or n2 == 0 or n < 2:
            continue
        b, d = n1 - a, n2 - c
        num += a * d / n
        den += b * c / n
        m1 = a + c
        s_a += a
        s_e += n1 * m1 / n
        s_v += n1 * n2 * m1 * (n - m1) / (n * n * (n - 1))
    if s_v == 0:
        return None, None
    x2 = (abs(s_a - s_e) - 0.5) ** 2 / s_v
    return (round(num / den, 3) if den else None), round(math.erfc(math.sqrt(x2 / 2)), 5)


lectures = {k: [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] for k, f in FILES.items()}
out = {"lectures": list(lectures), "per_lecture": {}, "pooled": {}, "tests": []}
for k, units in lectures.items():
    v = variants(units)
    out["per_lecture"][k] = {name: {"n": len(us), **{m: dict(zip(("unsupported", "labelled"), counts(us, m)))
                                                     for m in (J1, J2)}} for name, us in v.items()}
allv = {name: [u for units in lectures.values() for u in variants(units)[name]] for name in variants([])}
for name, us in allv.items():
    row = {"n": len(us), "words": sum(len(u["text"].split()) for u in us)}
    for m in (J1, J2):
        k_u, n = counts(us, m)
        k_p, _ = counts(us, m, "PARTIAL")
        row[m] = {"labelled": n, "unsupported_pct": round(100 * k_u / n, 1) if n else None,
                  "unsupported_ci": wilson(k_u, n), "partial_pct": round(100 * k_p / n, 1) if n else None,
                  "supported_pct": round(100 * (n - k_u - k_p) / n, 1) if n else None}
    out["pooled"][name] = row
for g1, g2 in (("live_raw", "live_checked"), ("final_raw", "final_checked"), ("posthoc", "final_checked"),
               ("posthoc", "live_checked")):
    for m in (J1, J2):
        strata = []
        for units in lectures.values():
            v = variants(units)
            a, n1 = counts(v[g1], m)
            c, n2 = counts(v[g2], m)
            strata.append((a, n1, c, n2))
        a, n1, c, n2 = (sum(s[i] for s in strata) for i in range(4))
        orr, p = cmh(strata)
        out["tests"].append({"compare": f"{g1} vs {g2}", "judge": m, "unsupported": [a, n1, c, n2],
                             "cmh_odds_ratio": orr, "cmh_p": p, "pooled_fisher_p": fisher(a, n1 - a, c, n2 - c)})
raw = [u for units in lectures.values() for u in variants(units)["live_raw"] + variants(units)["final_raw"]]
for m in (J1, J2):
    us = [u for u in raw if lab(u, m)]
    tp = sum((not u["kept"]) and lab(u, m) == "UNSUPPORTED" for u in us)
    fp = sum((not u["kept"]) and lab(u, m) != "UNSUPPORTED" for u in us)
    fn = sum(u["kept"] and lab(u, m) == "UNSUPPORTED" for u in us)
    out.setdefault("check_as_detector", {})[m] = {
        "statements": len(us), "rejected": tp + fp, "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "recall": round(tp / (tp + fn), 3) if tp + fn else None,
        "rejected_but_supported": sum((not u["kept"]) and lab(u, m) == "SUPPORTED" for u in us)}
pairs = [(lab(u, J1), lab(u, J2)) for units in lectures.values() for u in units if lab(u, J1) and lab(u, J2)]
if pairs:
    out["agreement"] = {"pairs": len(pairs), "raw_pct": round(100 * sum(a == b for a, b in pairs) / len(pairs), 1),
                        "kappa_3class": kappa(*zip(*pairs)),
                        "kappa_binary": kappa(["S" if a == "SUPPORTED" else "N" for a, _ in pairs],
                                              ["S" if b == "SUPPORTED" else "N" for _, b in pairs])}
(RES / "analysis_all.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
print(json.dumps({"lectures": out["lectures"], "pooled": out["pooled"], "tests": out["tests"],
                  "detector": out.get("check_as_detector"), "agreement": out.get("agreement")}, indent=1))
