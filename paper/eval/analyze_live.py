"""Live series (paper, RQ4 in live use): the five lectures run live with the split check under one set of settings
(30 Nov 2026). Per-lecture and pooled unsupported rates under the primary judge, Wilson 95% intervals, Cochran-Mantel-
Haenszel tests stratified by lecture, the check as a detector, and the operating figures of each run. No model calls.

    .venv\\Scripts\\python paper\\eval\\analyze_live.py      writes paper/eval/results/live/analysis_live.json
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE = HERE / "results" / "live"
sys.path.insert(0, str(HERE))
from analyze_all import J1, cmh, counts, lab, variants, wilson  # noqa: E402

RUNS = {"L1": "hypothesis_live_1130", "L2": "ocw6001_l01_live_1128", "L3": "ocw6001_l02_live_1125",
        "L4": "ocw6006_l01_live_1126", "L5": "ocw6006_l02_live_1127"}
REPLAY = {"L1": "hypothesis", "L2": "ocw6001_l01", "L3": "ocw6001_l02", "L4": "ocw6006_l01", "L5": "ocw6006_l02"}

out = {"runs": RUNS, "per_lecture": {}, "pooled": {}, "tests": [], "detector": {}, "operations": {}}
lectures = {}
for label, vid in RUNS.items():
    units = [json.loads(x) for x in (LIVE / vid / "statements.jsonl").read_text(encoding="utf-8").splitlines()]
    lectures[label] = variants(units)
    out["per_lecture"][label] = {name: dict(zip(("unsupported", "labelled"), counts(us, J1)))
                                 for name, us in lectures[label].items() if us}
    s = json.loads((LIVE / vid / "summary.json").read_text(encoding="utf-8"))
    out["operations"][label] = {
        "lecture_min": s["lecture_min"], "small_pct": s["share_of_daily_allowance_pct"].get("gpt-oss-20b"),
        "large_pct": s["share_of_daily_allowance_pct"].get("gpt-oss-120b"),
        "verifier": [s["verifier"]["answered"], s["verifier"]["calls"]], "verifier_tokens": s["verifier"]["tokens"],
        "verifier_latency_s": s["verifier"]["median_latency_s"], "delays": s["delays_s"],
        "generators": s["checks"]["generators"], "updates": s["notes"]["updates"], "passes": s["notes"]["passes"]}
for name in ("live_raw", "live_checked", "final_raw", "final_checked"):
    k = sum(counts(v[name], J1)[0] for v in lectures.values())
    n = sum(counts(v[name], J1)[1] for v in lectures.values())
    out["pooled"][name] = {"unsupported": k, "labelled": n, "pct": round(100 * k / n, 1), "ci": wilson(k, n)}
for g1, g2 in (("live_raw", "live_checked"), ("final_raw", "final_checked")):
    strata = [(*counts(v[g1], J1), *counts(v[g2], J1)) for v in lectures.values()]
    orr, p = cmh(strata)
    out["tests"].append({"compare": f"{g1} vs {g2}", "cmh_odds_ratio": orr, "cmh_p": p})
raw = [u for v in lectures.values() for u in v["live_raw"] + v["final_raw"] if lab(u, J1)]
rej = [u for u in raw if not u["kept"]]
unsup = [u for u in raw if lab(u, J1) == "UNSUPPORTED"]
out["detector"] = {"raw": len(raw), "rejected": len(rej),
                   "rejected_supported": sum(lab(u, J1) == "SUPPORTED" for u in rej),
                   "rejected_partial": sum(lab(u, J1) == "PARTIAL" for u in rej),
                   "rejected_unsupported": sum(lab(u, J1) == "UNSUPPORTED" for u in rej),
                   "unsupported_raw": len(unsup), "unsupported_caught": sum(not u["kept"] for u in unsup)}
replay = json.loads((HERE / "results" / "analysis_all.json").read_text(encoding="utf-8"))["per_lecture"]
out["replay_per_lecture"] = {lab_: {n: replay[k][n][J1] for n in ("live_raw", "live_checked", "final_raw", "final_checked")}
                             for lab_, k in REPLAY.items() if k in replay}
(LIVE / "analysis_live.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
print(json.dumps({k: out[k] for k in ("per_lecture", "pooled", "tests", "detector", "replay_per_lecture")}, indent=1))
for label, o in out["operations"].items():
    print(label, o["lecture_min"], o["small_pct"], o["large_pct"], o["verifier"], o["verifier_latency_s"],
          o["delays"]["chunk_to_transcript"]["median"], o["delays"]["block_to_draft"]["median"],
          o["delays"]["stretch_to_topic"], o["generators"], o["updates"], o["passes"])
