"""Validation of the statement matching behind "kept" / "removed" / "added" (faithfulness.match_kept). No model calls.

match_kept marks a proposed statement as kept when some stored statement has content-word similarity >= 0.8 with it
(agents.text.similar). This script rebuilds, for every proposed statement of the five replays and the five live
runs, its best-matching stored statement and the similarity, checks that this reproduces the stored "kept" flags,
and draws a stratified random sample of pairs for manual inspection (seed 20261203):
    band A  similarity >= 0.95     band B  0.80-0.95 (kept)
    band C  0.60-0.80 (removed, near the threshold)    band D  < 0.60 (removed)
15 pairs per band. The inspector decides for each pair whether the stored statement is the proposed statement
retained (allowing light edits such as a joined lead or a dropped clause) - "same" - or a different statement -
"different". Decisions go to results/match_validation_decisions.json; `--score` then estimates the error of the
kept flag per band and, weighted by band size, overall.

    .venv\\Scripts\\python paper\\eval\\match_validation.py            writes results/match_validation_sample.json
    .venv\\Scripts\\python paper\\eval\\match_validation.py --score    writes results/match_validation.json
"""

from __future__ import annotations

import json
import random
import sqlite3
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from agents import study_notes as sn  # noqa: E402
from agents.text import similar  # noqa: E402

RES = HERE / "results"
SETS = {("replay", "L1"): (RES, "hypothesis_testing_0208"), ("replay", "L2"): (RES / "ocw6001_l01", "ocw6001_l01"),
        ("replay", "L3"): (RES / "ocw6001_l02", "ocw6001_l02"), ("replay", "L4"): (RES / "ocw6006_l01", "ocw6006_l01"),
        ("replay", "L5"): (RES / "ocw6006_l02", "ocw6006_l02"),
        ("live", "L1"): (RES / "live" / "hypothesis_live_1130", "hypothesis_live_1130"),
        ("live", "L2"): (RES / "live" / "ocw6001_l01_live_1128", "ocw6001_l01_live_1128"),
        ("live", "L3"): (RES / "live" / "ocw6001_l02_live_1125", "ocw6001_l02_live_1125"),
        ("live", "L4"): (RES / "live" / "ocw6006_l01_live_1126", "ocw6006_l01_live_1126"),
        ("live", "L5"): (RES / "live" / "ocw6006_l02_live_1127", "ocw6006_l02_live_1127")}
BANDS = [("A >= 0.95", 0.95, 9.0), ("B 0.80-0.95", 0.80, 0.95), ("C 0.60-0.80", 0.60, 0.80), ("D < 0.60", -1.0, 0.60)]
PER_BAND, SEED = 15, 20261203


def units_of(el: dict) -> list[str]:                 # = faithfulness.units_of (not imported: that module loads data)
    out = []
    if isinstance(el.get("text"), str):
        out += sn.split_sentences(el["text"])
    for s in el.get("sentences") or []:
        out += sn.split_sentences(s)
    for k in ("items", "steps"):
        if isinstance(el.get(k), list):
            out += [str(x).strip() for x in el[k] if str(x).strip()]
    for row in el.get("rows") or []:
        if isinstance(row, list):
            out.append(" | ".join(str(c) for c in row))
    return [u for u in out if len(u.split()) >= 3]


def stored_units(db: Path, video: str, table: str) -> list[str]:
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    out = []
    for kind, t, text, body in conn.execute(f"SELECT kind, t, text, body FROM {table} WHERE video_id = ?", (video,)):
        try:
            el = json.loads(body) if body and body.strip().startswith("{") else None
        except ValueError:
            el = None
        us = units_of(el) if isinstance(el, dict) else []
        if not us:
            us = [u for u in sn.split_sentences(text) if len(u.split()) >= 3]
        out += us
    return out


def pairs() -> tuple[list[dict], dict]:
    rows, check = [], Counter()
    for (mode, L), (folder, video) in SETS.items():
        units = [json.loads(x) for x in (folder / "statements.jsonl").read_text(encoding="utf-8").splitlines()]
        stored = {"live_raw": stored_units(folder / "replay_edustream.db", video, "drafts"),
                  "final_raw": stored_units(folder / "replay_edustream.db", video, "elements")}
        for u in units:
            if u["pool"] not in stored:
                continue
            best = max(((similar(u["text"], k), k) for k in stored[u["pool"]]), default=(0.0, ""))
            check[(bool(u["kept"]), best[0] >= 0.8)] += 1
            rows.append({"mode": mode, "lecture": L, "pool": u["pool"], "kind": u.get("kind"), "kept": u["kept"],
                         "similarity": round(best[0], 3), "proposed": u["text"], "best_stored": best[1]})
    return rows, {f"stored kept={a}, recomputed >= 0.8={b}": n for (a, b), n in check.items()}


def strict_files() -> None:
    from collections import defaultdict
    summary = Counter()
    for (mode, L), (folder, video) in SETS.items():
        db = folder / "replay_edustream.db"
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        by_update, by_pass = defaultdict(list), defaultdict(list)
        for upd, text, body in conn.execute("SELECT update_index, text, body FROM drafts WHERE video_id = ?", (video,)):
            el = json.loads(body) if body and body.strip().startswith("{") else None
            us = units_of(el) if isinstance(el, dict) else []
            by_update[upd] += us or [u for u in sn.split_sentences(text) if len(u.split()) >= 3]
        spans = conn.execute("SELECT pass_index, media_start, media_end FROM passes WHERE video_id = ?", (video,)).fetchall()
        for pi, text, body in conn.execute("SELECT pass_index, text, body FROM elements WHERE video_id = ?", (video,)):
            el = json.loads(body) if body and body.strip().startswith("{") else None
            us = units_of(el) if isinstance(el, dict) else []
            by_pass[pi] += us or [u for u in sn.split_sentences(text) if len(u.split()) >= 3]
        replies = [json.loads(x) for x in (folder / "raw_replies.jsonl").read_text(encoding="utf-8").splitlines()]
        live = [r for r in replies if r["stage"] == "live"]
        src = folder / "statements_e1.jsonl"
        src = src if src.exists() else folder / "statements.jsonl"
        out = []
        for u in (json.loads(x) for x in src.read_text(encoding="utf-8").splitlines()):
            if u["pool"] == "live_raw":
                upd = live[u["call"]].get("update", u["call"]) if u["call"] < len(live) else u["call"]
                cands = by_update.get(upd, [])
            elif u["pool"] == "final_raw":
                pis = [pi for pi, a, b in spans if a <= u["t"] < b] or [pi for pi, a, b in spans if a <= u["t"] <= b]
                cands = [x for pi in pis for x in by_pass.get(pi, [])]
            else:
                out.append(u)
                continue
            strict = max((similar(u["text"], k) for k in cands), default=0.0) >= 0.8
            if u.get("kind") == "table" and u.get("e1"):      # E1: the 4 rows were stored with 3 of their 5 columns
                strict = True
            summary[(mode, u["pool"], f"kept {u['kept']} -> strict {strict}")] += 1
            out.append({**u, "kept_original": u["kept"], "kept": strict})
        with (folder / "statements_strict.jsonl").open("w", encoding="utf-8") as f:
            for u in out:
                f.write(json.dumps(u, ensure_ascii=False) + "\n")
    res = {" / ".join(map(str, k)): v for k, v in sorted(summary.items())}
    (RES / "match_strict_summary.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(res, indent=1))


def main() -> None:
    if "--strict" in sys.argv:
        strict_files()
        return
    rows, check = pairs()
    if "--score" in sys.argv:
        sample = json.loads((RES / "match_validation_sample.json").read_text(encoding="utf-8"))
        dec = json.loads((RES / "match_validation_decisions.json").read_text(encoding="utf-8"))
        sizes = Counter(next(b for b, lo, hi in BANDS if lo <= r["similarity"] < hi) for r in rows)
        out = {"reproduction_of_kept_flags": check, "band_sizes": dict(sizes), "bands": {}, "inspector": dec["inspector"]}
        err_w = 0.0
        for b, lo, hi in BANDS:
            items = [(s, dec["decisions"][str(s["id"])]) for s in sample["pairs"] if s["band"] == b]
            wrong = sum((d["decision"] == "same") != (s["similarity"] >= 0.8) for s, d in items)
            unclear = sum(d["decision"] == "unclear" for _, d in items)
            out["bands"][b] = {"inspected": len(items), "flag_wrong": wrong, "unclear": unclear,
                               "error_rate": round(wrong / len(items), 3) if items else None}
            if items:
                err_w += sizes[b] * wrong / len(items)
        out["estimated_wrong_flags_overall"] = round(err_w, 1)
        out["estimated_error_rate_overall"] = round(err_w / len(rows), 4)
        (RES / "match_validation.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(json.dumps(out, indent=1))
        return
    rng = random.Random(SEED)
    sample, n = [], 0
    for b, lo, hi in BANDS:
        pool = [r for r in rows if lo <= r["similarity"] < hi]
        for r in rng.sample(pool, min(PER_BAND, len(pool))):
            sample.append({"id": n, "band": b, **r})
            n += 1
    (RES / "match_validation_sample.json").write_text(
        json.dumps({"reproduction_of_kept_flags": check, "pairs": sample}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(check, Counter(s["band"] for s in sample))


if __name__ == "__main__":
    main()
