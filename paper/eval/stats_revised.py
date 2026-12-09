"""Revised inferential analysis for RQ3 (offline replays) and RQ4 (live runs). No model calls. Supersedes the
proposed-vs-stored CMH tests of analyze_all.py / analyze_live.py, which compared overlapping sets.

Question: do the checks remove unsupported statements selectively? Unit: a raw model statement (sentence, list
item or table row of >= 3 words) proposed by a note model; outcome: the judge's UNSUPPORTED label (PARTIAL is not
unsupported). Removed and retained proposed statements are disjoint, so the comparison counts no statement twice.

For every comparison (note stage x run mode x judge) the script reports:
  * per-lecture counts and rates (proposed, removed, retained, added by the system, stored);
  * removal composition (unsupported / partial / supported among removed and retained);
  * effect sizes: risk difference removed - retained (pooled and Mantel-Haenszel), Mantel-Haenszel odds ratio, and
    the change in the unsupported rate from proposed to stored notes (pp);
  * 95% CIs from a cluster bootstrap that resamples clusters with replacement within each lecture (10,000
    replicates): primary cluster = 6-minute judge segment; sensitivity = model call (update / pass) and 12 minutes;
  * tests: PRIMARY = two-sided permutation test with the removal flags shuffled within model calls (blocks), so
    a call-level tendency (a busy update, a dropped paragraph) cannot create an association; secondary = CMH with
    continuity correction, within-lecture permutation, within-segment permutation;
  * assumption checks: CMH expected counts and Breslow-Day homogeneity, intra-cluster correlation (ANOVA estimator)
    and design effects, bootstrap cluster counts, skewness, percentile vs normal intervals, leave-one-lecture-out;
  * Holm adjustment over one family: the six selective-removal tests (replay drafts / topics x two judges, live
    drafts / topics x primary judge), since all bear on the single claim that the checks remove unsupported
    statements selectively;
  * judge disagreement on the replay statements both judges labelled;
  * the post-lecture baseline against stored topic notes as an estimate with a CI only (no test, no equivalence);
  * sensitivity: table rows excluded (they were judged without their column headers).
Inference is conditional on the five lectures (statement level). Nothing here generalises to other lectures.

    .venv\\Scripts\\python paper\\eval\\stats_revised.py         writes results/stats_revised.json
"""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
J1, J2 = "qwen/qwen3.8-27b", "openai/gpt-oss-120b"
REPS, SEED = 10_000, 20261203
REPLAY = {"L1": RES / "statements.jsonl", "L2": RES / "ocw6001_l01" / "statements.jsonl",
          "L3": RES / "ocw6001_l02" / "statements.jsonl", "L4": RES / "ocw6006_l01" / "statements.jsonl",
          "L5": RES / "ocw6006_l02" / "statements.jsonl"}
LIVE = {"L1": "hypothesis_live_1130", "L2": "ocw6001_l01_live_1128", "L3": "ocw6001_l02_live_1125",
        "L4": "ocw6006_l01_live_1126", "L5": "ocw6006_l02_live_1127"}
CLUSTERS = {"segment_6min": lambda u: int(u["t"] // 360), "call": lambda u: ("c", u.get("call")),
            "block_12min": lambda u: int(u["t"] // 720)}


def read(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def lab(u, j):
    return (u.get("labels") or {}).get(j)


def is_u(u, j) -> int:
    return int(lab(u, j) == "UNSUPPORTED")


# ------------------------------------------------------------------------------------------------ distributions
def chi2_sf(x: float, df: int) -> float:
    """Upper tail of the chi-square distribution (regularised incomplete gamma, series / continued fraction)."""
    if x <= 0:
        return 1.0
    a, z = df / 2.0, x / 2.0
    if z < a + 1:
        term = s = 1.0 / a
        n = a
        for _ in range(500):
            n += 1
            term *= z / n
            s += term
            if term < s * 1e-14:
                break
        return max(0.0, 1.0 - s * math.exp(-z + a * math.log(z) - math.lgamma(a)))
    b, c, d = z + 1 - a, 1e300, 1 / (z + 1 - a)
    h = d
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = 1e-300 if abs(d) < 1e-300 else d
        c = b + an / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1 / d
        h *= d * c
        if abs(d * c - 1) < 1e-14:
            break
    return min(1.0, math.exp(-z + a * math.log(z) - math.lgamma(a)) * h)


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


def wilson(k: int, n: int) -> list:
    if not n:
        return [None, None]
    z, p = 1.959964, k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(100 * (c - h), 1), round(100 * (c + h), 1)]


# ------------------------------------------------------------------------------------------------ 2x2 statistics
def cmh(strata):
    """strata: (a = unsupported removed, n1 = removed, c = unsupported retained, n2 = retained)."""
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
    x2 = (max(0.0, abs(s_a - s_e) - 0.5)) ** 2 / s_v
    return (num / den if den else None), chi2_sf(x2, 1)


def mh_rd(strata):
    """Mantel-Haenszel risk difference, weights n1*n2/n."""
    num = den = 0.0
    for a, n1, c, n2 in strata:
        if n1 and n2:
            w = n1 * n2 / (n1 + n2)
            num += w * (a / n1 - c / n2)
            den += w
    return num / den if den else None


def breslow_day(strata, psi):
    """Breslow-Day statistic for homogeneity of the odds ratio across strata (df = informative strata - 1)."""
    if not psi or psi <= 0:
        return None
    stat, k = 0.0, 0
    for a, n1, c, n2 in strata:
        m1, n = a + c, n1 + n2
        if not n1 or not n2 or m1 == 0 or m1 == n:
            continue
        lo, hi = max(0, m1 - n2), min(n1, m1)
        # solve e(n2 - m1 + e) = psi (n1 - e)(m1 - e) for lo <= e <= hi
        A = 1 - psi
        B = (n2 - m1) + psi * (n1 + m1)
        C = -psi * n1 * m1
        if abs(A) < 1e-12:
            e = -C / B
        else:
            disc = math.sqrt(max(0.0, B * B - 4 * A * C))
            roots = [(-B + disc) / (2 * A), (-B - disc) / (2 * A)]
            e = next((r for r in roots if lo - 1e-9 <= r <= hi + 1e-9), roots[0])
        parts = [e, n1 - e, m1 - e, n2 - m1 + e]
        if min(parts) <= 0:
            continue
        var = 1 / sum(1 / x for x in parts)
        stat += (a - e) ** 2 / var
        k += 1
    if k < 2:
        return None
    return {"statistic": round(stat, 3), "df": k - 1, "p": round(chi2_sf(stat, k - 1), 4)}


def icc(groups: list[list[int]]) -> float | None:
    """One-way ANOVA estimator of the intra-cluster correlation of a 0/1 outcome."""
    groups = [g for g in groups if g]
    k, N = len(groups), sum(len(g) for g in groups)
    if k < 2 or N <= k:
        return None
    grand = sum(map(sum, groups)) / N
    ssb = sum(len(g) * (sum(g) / len(g) - grand) ** 2 for g in groups)
    ssw = sum(sum((x - sum(g) / len(g)) ** 2 for x in g) for g in groups)
    msb, msw = ssb / (k - 1), ssw / (N - k)
    m0 = (N - sum(len(g) ** 2 for g in groups) / N) / (k - 1)
    d = msb + (m0 - 1) * msw
    return (msb - msw) / d if d else None


def skew(xs: list[float]) -> float:
    m, s = statistics.fmean(xs), statistics.pstdev(xs)
    return sum((x - m) ** 3 for x in xs) / (len(xs) * s ** 3) if s else 0.0


# ------------------------------------------------------------------------------------------------ one comparison
def collect(lectures: dict, proposed: str, judge: str, drop_tables: bool = False) -> dict:
    extra_pool = proposed.replace("_raw", "_extra")
    out = {}
    for L, units in lectures.items():
        keep = (lambda u: u.get("kind") != "table") if drop_tables else (lambda u: True)
        prop = [u for u in units if u["pool"] == proposed and lab(u, judge) and keep(u)]
        extra = [u for u in units if u["pool"] == extra_pool and lab(u, judge) and keep(u)]
        out[L] = {"prop": prop, "removed": [u for u in prop if not u["kept"]],
                  "retained": [u for u in prop if u["kept"]], "extra": extra}
    return out


def comp(xs, j):
    c = Counter(lab(u, j) for u in xs)
    return {"n": len(xs), "unsupported": c["UNSUPPORTED"], "partial": c["PARTIAL"], "supported": c["SUPPORTED"]}


def rate(xs, j):
    return round(100 * sum(is_u(u, j) for u in xs) / len(xs), 1) if xs else None


def strata_of(data, j):
    return [(sum(is_u(u, j) for u in d["removed"]), len(d["removed"]),
             sum(is_u(u, j) for u in d["retained"]), len(d["retained"])) for d in data.values()]


def pooled_rd(data, j):
    r = [u for d in data.values() for u in d["removed"]]
    k = [u for d in data.values() for u in d["retained"]]
    return (sum(is_u(u, j) for u in r) / len(r) - sum(is_u(u, j) for u in k) / len(k)) if r and k else None


def stored_change(data, j):
    p = [u for d in data.values() for u in d["prop"]]
    s = [u for d in data.values() for u in d["retained"] + d["extra"]]
    return (sum(is_u(u, j) for u in p) / len(p) - sum(is_u(u, j) for u in s) / len(s)) if p and s else None


def permutation(data, j, block, rng, reps=REPS) -> float:
    """Two-sided: |T - E[T]| with T = unsupported among removed, removal flags shuffled within blocks."""
    blocks = []
    for d in data.values():
        g = defaultdict(lambda: ([], []))
        for u in d["prop"]:
            b = g[block(u)]
            b[0].append(is_u(u, j))
            b[1].append(0 if u["kept"] else 1)
        blocks += [b for b in g.values() if 0 < sum(b[1]) < len(b[1]) and 0 < sum(b[0]) < len(b[0])]
    if not blocks:
        return {"p": 1.0, "informative_blocks": 0}
    obs = sum(sum(x * r for x, r in zip(*b)) for b in blocks)
    exp = sum(sum(b[0]) * sum(b[1]) / len(b[0]) for b in blocks)
    ge = 0
    for _ in range(reps):
        s = 0
        for xs, rs in blocks:
            rs = rs[:]
            rng.shuffle(rs)
            s += sum(x * r for x, r in zip(xs, rs))
        ge += abs(s - exp) >= abs(obs - exp) - 1e-9
    return {"p": round((ge + 1) / (reps + 1), 5), "informative_blocks": len(blocks),
            "observed_minus_expected": round(obs - exp, 2)}


def bootstrap(data, j, cluster, rng, reps=REPS) -> dict:
    """Resample clusters within lecture; statistics recomputed on every replicate."""
    by_lec = []
    for d in data.values():
        g = defaultdict(lambda: {"removed": [], "retained": [], "extra": []})
        for key in ("removed", "retained", "extra"):
            for u in d[key]:
                cl = CLUSTERS[cluster](u) if (cluster != "call" or key != "extra") else int(u["t"] // 360)
                g[cl][key].append(is_u(u, j))
        by_lec.append(list(g.values()))
    rd, ch, orr, undefined = [], [], [], 0
    for _ in range(reps):
        ru = rn = ku = kn = eu = en = 0
        strata = []
        for cls in by_lec:
            a = n1 = c = n2 = 0
            for cl in (rng.choice(cls) for _ in cls):
                a += sum(cl["removed"])
                n1 += len(cl["removed"])
                c += sum(cl["retained"])
                n2 += len(cl["retained"])
                eu += sum(cl["extra"])
                en += len(cl["extra"])
            strata.append((a, n1, c, n2))
            ru, rn, ku, kn = ru + a, rn + n1, ku + c, kn + n2
        if not rn or not kn:
            undefined += 1
            continue
        rd.append(ru / rn - ku / kn)
        ch.append((ru + ku) / (rn + kn) - (ku + eu) / (kn + en))
        num = den = 0.0
        for a, n1, c, n2 in strata:
            n = n1 + n2
            if n1 and n2:
                num += a * (n2 - c) / n
                den += (n1 - a) * c / n
        if den and num:
            orr.append(math.log(num / den))
    def ci(xs, scale=100.0):
        xs = sorted(xs)
        lo, hi = xs[int(0.025 * len(xs))], xs[int(0.975 * len(xs)) - 1]
        m, s = statistics.fmean(xs), statistics.pstdev(xs)
        return {"pct": [round(scale * lo, 2), round(scale * hi, 2)], "se": round(scale * s, 2),
                "normal": [round(scale * (m - 1.96 * s), 2), round(scale * (m + 1.96 * s), 2)],
                "skewness": round(skew(xs), 2), "share_le_0": round(sum(x <= 0 for x in xs) / len(xs), 4),
                "p_two_sided": round(min(1.0, 2 * min(sum(x <= 0 for x in xs), sum(x >= 0 for x in xs)) / len(xs)), 4)}
    out = {"clusters_per_lecture": [len(c) for c in by_lec],
           "clusters_with_removed": sum(sum(bool(cl["removed"]) for cl in c) for c in by_lec),
           "replicates_undefined": undefined, "rd_removed_minus_retained": ci(rd),
           "change_proposed_minus_stored": ci(ch)}
    if orr:
        lo_hi = sorted(orr)
        out["mh_or_ci"] = [round(math.exp(lo_hi[int(0.025 * len(lo_hi))]), 2),
                           round(math.exp(lo_hi[int(0.975 * len(lo_hi)) - 1]), 2)]
        out["mh_or_replicates_undefined"] = reps - undefined - len(orr)
    return out


def compare(lectures: dict, proposed: str, j: str, rng: random.Random, drop_tables=False, full=True) -> dict:
    data = collect(lectures, proposed, j, drop_tables)
    strata = strata_of(data, j)
    orr, p_cmh = cmh(strata)
    res = {"per_lecture": {}, "pooled": {}, "effects": {}, "tests": {}, "assumptions": {}}
    pos = neg = 0
    for L, d in data.items():
        stored = d["retained"] + d["extra"]
        r_rem, r_ret = rate(d["removed"], j), rate(d["retained"], j)
        res["per_lecture"][L] = {"proposed": comp(d["prop"], j), "removed": comp(d["removed"], j),
                                 "retained": comp(d["retained"], j), "added": comp(d["extra"], j),
                                 "stored": comp(stored, j),
                                 "rate_proposed": rate(d["prop"], j), "rate_removed": r_rem,
                                 "rate_retained": r_ret, "rate_stored": rate(stored, j),
                                 "rd_removed_minus_retained_pp": (round(r_rem - r_ret, 1)
                                                                  if r_rem is not None and r_ret is not None else None)}
        if r_rem is not None and r_ret is not None:
            pos += r_rem > r_ret
            neg += r_rem < r_ret
    allp = [u for d in data.values() for u in d["prop"]]
    rem = [u for d in data.values() for u in d["removed"]]
    ret = [u for d in data.values() for u in d["retained"]]
    ext = [u for d in data.values() for u in d["extra"]]
    res["pooled"] = {"proposed": comp(allp, j), "removed": comp(rem, j), "retained": comp(ret, j),
                     "added": comp(ext, j), "stored": comp(ret + ext, j),
                     "rate_proposed": [rate(allp, j), wilson(sum(is_u(u, j) for u in allp), len(allp))],
                     "rate_removed": [rate(rem, j), wilson(sum(is_u(u, j) for u in rem), len(rem))],
                     "rate_retained": [rate(ret, j), wilson(sum(is_u(u, j) for u in ret), len(ret))],
                     "rate_added": [rate(ext, j), wilson(sum(is_u(u, j) for u in ext), len(ext))],
                     "rate_stored": [rate(ret + ext, j), wilson(sum(is_u(u, j) for u in ret + ext), len(ret + ext))],
                     "share_removed_pct": round(100 * len(rem) / len(allp), 1) if allp else None}
    rd = pooled_rd(data, j)
    res["effects"] = {"rd_pooled_pp": round(100 * rd, 2) if rd is not None else None,
                      "rd_mh_pp": round(100 * mh_rd(strata), 2) if mh_rd(strata) is not None else None,
                      "mh_or": round(orr, 2) if orr else None,
                      "change_proposed_minus_stored_pp": round(100 * stored_change(data, j), 2)}
    res["lectures"] = {"removed_higher": pos, "removed_lower": neg, "sign_test_p": round(sign_test(pos, neg), 4),
                       "note": "5 lectures: the smallest attainable two-sided sign-test p is 0.0625"}
    if not full:
        res["bootstrap_segment"] = bootstrap(data, j, "segment_6min", rng, 2000)
        return res
    res["tests"] = {
        "perm_within_call_two_sided (primary)": permutation(data, j, lambda u: u.get("call"), rng),
        "perm_within_segment_two_sided": permutation(data, j, lambda u: int(u["t"] // 360), rng),
        "perm_within_lecture_two_sided": permutation(data, j, lambda u: 0, rng),
        "cmh_cc_p": round(p_cmh, 5) if p_cmh is not None else None}
    res["bootstrap"] = {c: bootstrap(data, j, c, rng) for c in CLUSTERS}
    # assumption checks
    exp_cells = []
    for a, n1, c, n2 in strata:
        n = n1 + n2
        if n1 and n2:
            m1 = a + c
            exp_cells.append(round(min(n1 * m1, n1 * (n - m1), n2 * m1, n2 * (n - m1)) / n, 2))
    loo = {}
    for L in data:
        sub = {k: v for k, v in data.items() if k != L}
        x = pooled_rd(sub, j)
        loo[L] = round(100 * x, 2) if x is not None else None
    groups_seg = defaultdict(list)
    groups_call = defaultdict(list)
    groups_rem_call = defaultdict(list)
    for L, d in data.items():
        for u in d["prop"]:
            groups_seg[(L, int(u["t"] // 360))].append(is_u(u, j))
            groups_call[(L, u.get("call"))].append(is_u(u, j))
            groups_rem_call[(L, u.get("call"))].append(0 if u["kept"] else 1)
    def deff(groups):
        r = icc(list(groups.values()))
        sizes = [len(g) for g in groups.values()]
        return {"icc": round(r, 3) if r is not None else None, "mean_cluster": round(statistics.fmean(sizes), 1),
                "design_effect": round(1 + (statistics.fmean(sizes) - 1) * r, 2) if r is not None else None}
    res["assumptions"] = {
        "cmh_min_expected_cell_per_lecture": exp_cells,
        "cmh_lectures_min_expected_below_5": sum(e < 5 for e in exp_cells),
        "breslow_day_homogeneity": breslow_day(strata, orr),
        "unsupported_by_segment": deff(groups_seg), "unsupported_by_call": deff(groups_call),
        "removal_by_call": deff(groups_rem_call),
        "leave_one_lecture_out_rd_pp": loo}
    return res


def judge_agreement(lectures: dict) -> dict:
    """Replay statements labelled by both judges: model-written pools only (the human check used the same)."""
    pools = ("live_raw", "final_raw", "live_extra", "final_extra", "posthoc")
    both = [u for units in lectures.values() for u in units if u["pool"] in pools and lab(u, J1) and lab(u, J2)]
    cats = ["SUPPORTED", "PARTIAL", "UNSUPPORTED"]
    m = {a: {b: 0 for b in cats} for a in cats}
    for u in both:
        m[lab(u, J1)][lab(u, J2)] += 1
    n = len(both)

    def kappa(f):
        agree = sum(f(lab(u, J1)) == f(lab(u, J2)) for u in both) / n
        c1, c2 = Counter(f(lab(u, J1)) for u in both), Counter(f(lab(u, J2)) for u in both)
        pe = sum(c1[k] * c2[k] for k in set(c1) | set(c2)) / n / n
        return round(100 * agree, 1), round((agree - pe) / (1 - pe), 3)
    a3, k3 = kappa(lambda x: x)
    ab, kb = kappa(lambda x: x == "UNSUPPORTED")
    by_pool = {}
    for p in pools:
        xs = [u for u in both if u["pool"] == p]
        if xs:
            by_pool[p] = {"n": len(xs), "J1_unsupported_pct": rate(xs, J1), "J2_unsupported_pct": rate(xs, J2),
                          "both_unsupported": sum(is_u(u, J1) and is_u(u, J2) for u in xs),
                          "only_J1": sum(is_u(u, J1) and not is_u(u, J2) for u in xs),
                          "only_J2": sum(is_u(u, J2) and not is_u(u, J1) for u in xs)}
    removed = [u for u in both if u["pool"] in ("live_raw", "final_raw") and not u["kept"]]
    return {"statements": n, "confusion_J1_rows_J2_cols": m, "agreement_3_labels_pct": a3, "kappa_3_labels": k3,
            "agreement_unsupported_vs_not_pct": ab, "kappa_unsupported_vs_not": kb, "by_pool": by_pool,
            "removed_statements": {"n": len(removed), "J1_unsupported": sum(is_u(u, J1) for u in removed),
                                   "J2_unsupported": sum(is_u(u, J2) for u in removed),
                                   "both": sum(is_u(u, J1) and is_u(u, J2) for u in removed)}}


def posthoc(lectures: dict, j: str, rng: random.Random) -> dict:
    """Post-lecture baseline vs stored topic notes: two separately generated sets; estimate and CI only."""
    segs = []
    A_all, B_all = [], []
    for units in lectures.values():
        g = defaultdict(lambda: ([], []))
        for u in units:
            if not lab(u, j):
                continue
            if u["pool"] == "posthoc":
                g[int(u["t"] // 360)][0].append(is_u(u, j))
                A_all.append(is_u(u, j))
            elif (u["pool"] == "final_raw" and u["kept"]) or u["pool"] == "final_extra":
                g[int(u["t"] // 360)][1].append(is_u(u, j))
                B_all.append(is_u(u, j))
        segs.append(list(g.values()))
    boots = []
    for _ in range(REPS):
        a = an = b = bn = 0
        for cls in segs:
            for cl in (rng.choice(cls) for _ in cls):
                a, an, b, bn = a + sum(cl[0]), an + len(cl[0]), b + sum(cl[1]), bn + len(cl[1])
        if an and bn:
            boots.append(a / an - b / bn)
    boots.sort()
    return {"posthoc": [sum(A_all), len(A_all)], "stored_topics": [sum(B_all), len(B_all)],
            "difference_pp": round(100 * (sum(A_all) / len(A_all) - sum(B_all) / len(B_all)), 2),
            "ci95_pp": [round(100 * boots[int(0.025 * len(boots))], 2),
                        round(100 * boots[int(0.975 * len(boots)) - 1], 2)],
            "note": "estimate only; the interval includes differences of several points in either direction"}


def main() -> None:
    rng = random.Random(SEED)
    replay = {L: read(p) for L, p in REPLAY.items()}
    strict = "--strict" in sys.argv          # kept recomputed within the statement's own reply (match_validation.py)
    e1 = "--e1" in sys.argv or strict

    def pick(p: Path) -> Path:
        for name in (["statements_strict.jsonl"] if strict else []) + (["statements_e1.jsonl"] if e1 else []):
            q = p.with_name(name)
            if q.exists():
                return q
        return p
    replay = {L: read(pick(p)) for L, p in REPLAY.items()}
    live = {L: read(pick(RES / "live" / vid / "statements.jsonl")) for L, vid in LIVE.items()}
    out = {"e1_corrected": e1, "strict_matching": strict, "settings": {"replicates": REPS, "seed": SEED, "outcome": "UNSUPPORTED (PARTIAL not counted)",
                        "primary_cluster": "6-minute judge segment, resampled within lecture",
                        "primary_test": "two-sided permutation of removal flags within model calls",
                        "holm_family": "selective removal: replay drafts/topics x J1, J2; live drafts/topics x J1"},
           "comparisons": {}}
    plan = [("replay drafts J1", replay, "live_raw", J1), ("replay topics J1", replay, "final_raw", J1),
            ("replay drafts J2", replay, "live_raw", J2), ("replay topics J2", replay, "final_raw", J2),
            ("live drafts J1", live, "live_raw", J1), ("live topics J1", live, "final_raw", J1)]
    for name, lec, pool, j in plan:
        out["comparisons"][name] = compare(lec, pool, j, rng)
        print("done", name, flush=True)
    fam = {k: v["tests"]["perm_within_call_two_sided (primary)"]["p"] for k, v in out["comparisons"].items()}
    out["holm"] = {"raw_p": fam, "holm_p": holm(fam)}
    out["holm_sensitivity"] = {
        "perm_within_segment": holm({k: v["tests"]["perm_within_segment_two_sided"]["p"]
                                     for k, v in out["comparisons"].items()}),
        "segment_bootstrap": holm({k: max(v["bootstrap"]["segment_6min"]["rd_removed_minus_retained"]["p_two_sided"],
                                          1 / REPS) for k, v in out["comparisons"].items()})}
    out["holm_secondary_cmh"] = holm({k: v["tests"]["cmh_cc_p"] for k, v in out["comparisons"].items()})
    out["judge_agreement_replay"] = judge_agreement(replay)
    out["posthoc_vs_stored_topics"] = {"J1": posthoc(replay, J1, rng), "J2": posthoc(replay, J2, rng)}
    out["sensitivity_tables_excluded"] = {
        name: compare(lec, pool, j, rng, drop_tables=True, full=False)
        for name, lec, pool, j in plan if name.startswith("live")}
    (RES / ("stats_revised_e1_strict.json" if strict else "stats_revised_e1.json" if e1 else "stats_revised.json")).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("holm", "holm_secondary_cmh", "holm_sensitivity")}, indent=1))
    for k, v in out["comparisons"].items():
        print(k, {t: x if isinstance(x, (int, float)) else (x["p"], x["informative_blocks"]) for t, x in v["tests"].items()})


if __name__ == "__main__":
    main()
