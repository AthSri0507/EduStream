"""Audit of the inferential statistics for RQ3 (offline replays) and RQ4 (live runs). No model calls.

The manuscript compares proposed ("raw") and stored ("checked") statements with Cochran-Mantel-Haenszel (CMH) tests
stratified by lecture. The stored set is NOT independent of the proposed set: it consists of the proposed statements
that survived the checks (same statement, same judge label) plus a few statements the agent added (carried over
from drafts, or a lead joined to a sentence). This script reports, for every comparison:

  1. the original test (reproduced) and the overlap between the two sets;
  2. a disjoint reformulation: removed vs retained proposed statements, CMH stratified by lecture plus a
     within-lecture permutation test (10,000 shuffles of the removal labels). Removal lowers the rate among
     retained statements exactly when removed statements are more often unsupported, so this tests the same
     question without counting a statement twice;
  3. a cluster bootstrap of the difference in pooled rates (proposed - stored), resampling six-minute segments
     with replacement within each lecture (10,000 replicates), which allows for correlation within segments;
  4. per-lecture rates, the direction of change and a sign test over lectures;
  5. Holm adjustment over the family of tests the manuscript reports.
The outcome is an UNSUPPORTED label (PARTIAL counts as not unsupported), as in the manuscript.

    .venv\\Scripts\\python paper\\eval\\audit_statistics.py         writes results/audit_statistics.json
"""

from __future__ import annotations

import json
import math
import random
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
J1, J2 = "qwen/qwen3.8-27b", "openai/gpt-oss-120b"
SEG = 360.0
REPS, SEED = 10_000, 20261203
REPLAY = {"L1": RES / "statements.jsonl", "L2": RES / "ocw6001_l01" / "statements.jsonl",
          "L3": RES / "ocw6001_l02" / "statements.jsonl", "L4": RES / "ocw6006_l01" / "statements.jsonl",
          "L5": RES / "ocw6006_l02" / "statements.jsonl"}
LIVE = {"L1": "hypothesis_live_1130", "L2": "ocw6001_l01_live_1128", "L3": "ocw6001_l02_live_1125",
        "L4": "ocw6006_l01_live_1126", "L5": "ocw6006_l02_live_1127"}


def read(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def lab(u, j):
    return (u.get("labels") or {}).get(j)


def cmh(strata):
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


def sign_test(pos: int, neg: int) -> float:
    n, k = pos + neg, min(pos, neg)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0


def holm(ps: dict) -> dict:
    items = sorted(ps.items(), key=lambda kv: kv[1])
    m, out, running = len(items), {}, 0.0
    for i, (k, p) in enumerate(items):
        running = max(running, min(1.0, (m - i) * p))
        out[k] = round(running, 4)
    return out


def compare(lectures: dict, proposed: str, judge: str, rng: random.Random) -> dict:
    """lectures: label -> units; proposed pool, e.g. live_raw; stored = kept proposed + <pool>_extra."""
    extra_pool = proposed.replace("_raw", "_extra")
    res = {"per_lecture": {}, "original": {}, "removed_vs_retained": {}, "bootstrap": {}}
    strata_orig, strata_rr = [], []
    seg_counts = {}                       # lecture -> segment -> [u_prop, n_prop, u_stored, n_stored]
    perm_data = []
    tot = dict(prop_u=0, prop_n=0, sto_u=0, sto_n=0, shared=0, extra=0, rem_u=0, rem_n=0, ret_u=0, ret_n=0)
    pos = neg = 0
    for L, units in lectures.items():
        prop = [u for u in units if u["pool"] == proposed and lab(u, judge)]
        retained = [u for u in prop if u["kept"]]
        removed = [u for u in prop if not u["kept"]]
        extra = [u for u in units if u["pool"] == extra_pool and lab(u, judge)]
        stored = retained + extra
        U = lambda xs: sum(lab(u, judge) == "UNSUPPORTED" for u in xs)  # noqa: E731
        a, n1, c, n2 = U(prop), len(prop), U(stored), len(stored)
        strata_orig.append((a, n1, c, n2))
        strata_rr.append((U(removed), len(removed), U(retained), len(retained)))
        perm_data.append([lab(u, judge) == "UNSUPPORTED" for u in prop] and
                         ([lab(u, judge) == "UNSUPPORTED" for u in prop], [not u["kept"] for u in prop]))
        r_p, r_s = (a / n1 if n1 else None), (c / n2 if n2 else None)
        if r_p is not None and r_s is not None:
            pos += r_p > r_s
            neg += r_p < r_s
        res["per_lecture"][L] = {"proposed": [a, n1], "stored": [c, n2], "removed": [U(removed), len(removed)],
                                 "retained": [U(retained), len(retained)], "extra": [U(extra), len(extra)]}
        segs = defaultdict(lambda: [0, 0, 0, 0])
        for u in prop:
            s = segs[int(u["t"] // SEG)]
            s[0] += lab(u, judge) == "UNSUPPORTED"
            s[1] += 1
        for u in stored:
            s = segs[int(u["t"] // SEG)]
            s[2] += lab(u, judge) == "UNSUPPORTED"
            s[3] += 1
        seg_counts[L] = list(segs.values())
        for k, v in (("prop_u", a), ("prop_n", n1), ("sto_u", c), ("sto_n", n2), ("shared", len(retained)),
                     ("extra", len(extra)), ("rem_u", U(removed)), ("rem_n", len(removed)),
                     ("ret_u", U(retained)), ("ret_n", len(retained))):
            tot[k] += v
    orr, p = cmh(strata_orig)
    res["original"] = {"proposed": [tot["prop_u"], tot["prop_n"]], "stored": [tot["sto_u"], tot["sto_n"]],
                       "cmh_or": orr, "cmh_p": p,
                       "stored_shared_with_proposed": tot["shared"], "stored_added": tot["extra"],
                       "share_of_stored_also_in_proposed": round(tot["shared"] / tot["sto_n"], 3) if tot["sto_n"] else None}
    orr2, p2 = cmh(strata_rr)
    # within-lecture permutation of the removal labels: statistic = total unsupported among removed
    obs = sum(sum(x and r for x, r in zip(*d)) for d in perm_data if d)
    ge = 0
    for _ in range(REPS):
        s = 0
        for d in perm_data:
            if not d:
                continue
            flags = d[1][:]
            rng.shuffle(flags)
            s += sum(x and r for x, r in zip(d[0], flags))
        ge += s >= obs
    res["removed_vs_retained"] = {"removed": [tot["rem_u"], tot["rem_n"]], "retained": [tot["ret_u"], tot["ret_n"]],
                                  "cmh_or": orr2, "cmh_p": p2,
                                  "permutation_p_one_sided": round((ge + 1) / (REPS + 1), 4)}
    # cluster bootstrap over segments within lecture
    def diff(segs_by_lec):
        pu = pn = su = sn_ = 0
        for segs in segs_by_lec:
            for s in segs:
                pu, pn, su, sn_ = pu + s[0], pn + s[1], su + s[2], sn_ + s[3]
        return (pu / pn - su / sn_) if pn and sn_ else None
    point = diff(seg_counts.values())
    boots = []
    for _ in range(REPS):
        sample = [[rng.choice(segs) for _ in segs] for segs in seg_counts.values() if segs]
        d = diff(sample)
        if d is not None:
            boots.append(d)
    boots.sort()
    res["bootstrap"] = {"difference_pp": round(100 * point, 2),
                        "ci95_pp": [round(100 * boots[int(0.025 * len(boots))], 2),
                                    round(100 * boots[int(0.975 * len(boots)) - 1], 2)],
                        "share_le_zero": round(sum(b <= 0 for b in boots) / len(boots), 4),
                        "segments": sum(len(v) for v in seg_counts.values())}
    res["lecture_direction"] = {"lower_after_check": pos, "higher_after_check": neg,
                                "sign_test_p_two_sided": round(sign_test(pos, neg), 4)}
    return res


def between(lectures: dict, a_pool: str, b_proposed: str, judge: str, rng: random.Random) -> dict:
    """Post-lecture baseline vs stored notes: separately generated sets on the same segments."""
    extra_pool = b_proposed.replace("_raw", "_extra")
    strata, seg_counts = [], {}
    for L, units in lectures.items():
        A = [u for u in units if u["pool"] == a_pool and lab(u, judge)]
        B = [u for u in units if ((u["pool"] == b_proposed and u["kept"]) or u["pool"] == extra_pool) and lab(u, judge)]
        U = lambda xs: sum(lab(u, judge) == "UNSUPPORTED" for u in xs)  # noqa: E731
        strata.append((U(A), len(A), U(B), len(B)))
        segs = defaultdict(lambda: [0, 0, 0, 0])
        for u in A:
            s = segs[int(u["t"] // SEG)]
            s[0] += lab(u, judge) == "UNSUPPORTED"
            s[1] += 1
        for u in B:
            s = segs[int(u["t"] // SEG)]
            s[2] += lab(u, judge) == "UNSUPPORTED"
            s[3] += 1
        seg_counts[L] = list(segs.values())
    orr, p = cmh(strata)
    boots = []
    for _ in range(REPS):
        pu = pn = su = sn_ = 0
        for segs in seg_counts.values():
            for s in (rng.choice(segs) for _ in segs):
                pu, pn, su, sn_ = pu + s[0], pn + s[1], su + s[2], sn_ + s[3]
        if pn and sn_:
            boots.append(pu / pn - su / sn_)
    boots.sort()
    tu, tn = sum(s[0] for s in strata), sum(s[1] for s in strata)
    bu, bn = sum(s[2] for s in strata), sum(s[3] for s in strata)
    return {"a": [tu, tn], "b": [bu, bn], "cmh_or": orr, "cmh_p": p,
            "difference_pp": round(100 * (tu / tn - bu / bn), 2),
            "bootstrap_ci95_pp": [round(100 * boots[int(0.025 * len(boots))], 2),
                                  round(100 * boots[int(0.975 * len(boots)) - 1], 2)]}


def main() -> None:
    rng = random.Random(SEED)
    replay = {L: read(p) for L, p in REPLAY.items()}
    live = {L: read(RES / "live" / vid / "statements.jsonl") for L, vid in LIVE.items()}
    out = {"replay": {}, "live": {}}
    for j in (J1, J2):
        out["replay"][j] = {"drafts": compare(replay, "live_raw", j, rng),
                            "topics": compare(replay, "final_raw", j, rng),
                            "posthoc_vs_topics_stored": between(replay, "posthoc", "final_raw", j, rng),
                            "posthoc_vs_drafts_stored": between(replay, "posthoc", "live_raw", j, rng)}
    out["live"][J1] = {"drafts": compare(live, "live_raw", J1, rng), "topics": compare(live, "final_raw", J1, rng)}
    family = {}
    for j in (J1, J2):
        r = out["replay"][j]
        family[f"replay drafts {j}"] = r["drafts"]["original"]["cmh_p"]
        family[f"replay topics {j}"] = r["topics"]["original"]["cmh_p"]
        family[f"posthoc vs topics {j}"] = r["posthoc_vs_topics_stored"]["cmh_p"]
        family[f"posthoc vs drafts {j}"] = r["posthoc_vs_drafts_stored"]["cmh_p"]
    family["live drafts"] = out["live"][J1]["drafts"]["original"]["cmh_p"]
    family["live topics"] = out["live"][J1]["topics"]["original"]["cmh_p"]
    out["holm_original_family"] = {"raw_p": family, "holm_p": holm(family)}
    fam2 = {k.replace("replay ", "replay ") + " (removed vs retained)": None for k in []}
    for j in (J1, J2):
        fam2[f"replay drafts {j}"] = out["replay"][j]["drafts"]["removed_vs_retained"]["cmh_p"]
        fam2[f"replay topics {j}"] = out["replay"][j]["topics"]["removed_vs_retained"]["cmh_p"]
    fam2["live drafts"] = out["live"][J1]["drafts"]["removed_vs_retained"]["cmh_p"]
    fam2["live topics"] = out["live"][J1]["topics"]["removed_vs_retained"]["cmh_p"]
    out["holm_removed_vs_retained"] = {"raw_p": fam2, "holm_p": holm(fam2)}
    (RES / "audit_statistics.json").write_text(json.dumps(out, indent=2), encoding="utf-8")

    def show(name, r):
        o, rr, b, d = r["original"], r["removed_vs_retained"], r["bootstrap"], r["lecture_direction"]
        print(f"  {name}: proposed {o['proposed']} stored {o['stored']} (shared {o['stored_shared_with_proposed']}, "
              f"added {o['stored_added']}) | original CMH OR {o['cmh_or']} p {o['cmh_p']}")
        print(f"     removed {rr['removed']} vs retained {rr['retained']}: CMH OR {rr['cmh_or']} p {rr['cmh_p']}, "
              f"permutation p(one-sided) {rr['permutation_p_one_sided']}")
        print(f"     cluster bootstrap ({b['segments']} segments): diff {b['difference_pp']} pp, 95% CI {b['ci95_pp']}, "
              f"share<=0 {b['share_le_zero']} | lectures lower/higher {d['lower_after_check']}/{d['higher_after_check']} "
              f"sign p {d['sign_test_p_two_sided']}")
    for j in (J1, J2):
        print("== replay,", j)
        show("drafts", out["replay"][j]["drafts"])
        show("topics", out["replay"][j]["topics"])
        for k in ("posthoc_vs_topics_stored", "posthoc_vs_drafts_stored"):
            print(f"  {k}: {out['replay'][j][k]}")
    print("== live,", J1)
    show("drafts", out["live"][J1]["drafts"])
    show("topics", out["live"][J1]["topics"])
    print("Holm (original family):", out["holm_original_family"]["holm_p"])
    print("Holm (removed vs retained):", out["holm_removed_vs_retained"]["holm_p"])


if __name__ == "__main__":
    main()
