"""Live run of L1 with the LLM verifier on (22 Nov 2026), against the 31 Oct live run with the lexical rule only.

Reads the run's raw replies (data/raw_replies/<video_id>.jsonl), the note agent's log (run/logs/note-agent.log) and
the database (data/edustream.db). Reports token use per stage, how often the verifier answered, how many proposed
sentences each check removed in both runs, delays, and the size of the notes. No model calls.

    .venv\\Scripts\\python paper\\eval\\live_verifier_run.py      writes paper/eval/results/live_verifier_run.json
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import statistics
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NEW, OLD = "hypothesis_verifier_1122", "hypothesis_testing_0208"
OLD_DAY = dt.date(2026, 10, 31)                  # the third live run (paper, RQ2 and RQ6)
DAILY = 200_000


def pct(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 2) if xs else None


def log_events(video_id: str, day: dt.date | None = None) -> list[dict]:
    out = []
    for line in (ROOT / "run" / "logs" / "note-agent.log").read_text(encoding="utf-8", errors="replace").splitlines():
        if video_id not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("video_id") != video_id:
            continue
        if day and dt.datetime.fromtimestamp(e["ts"] / 1000).date() != day:
            continue
        out.append(e)
    return out


def check_stats(events: list[dict]) -> dict:
    res = {}
    for kind in ("update", "consolidated"):
        c = Counter()
        for e in events:
            if e["event"] == kind:
                c.update({k: v for k, v in (e.get("stats") or {}).items() if isinstance(v, (int, float))})
        res["drafts" if kind == "update" else "topics"] = dict(sorted(c.items()))
    gen = Counter((e["event"], e.get("generator")) for e in events if e["event"] in ("update", "consolidated"))
    res["generators"] = {f"{k[0]}:{k[1]}": v for k, v in gen.items()}
    return res


# ---------------------------------------------------------------------------------------------- tokens and verifier
raw = [json.loads(x) for x in (ROOT / "data" / "raw_replies" / f"{NEW}.jsonl").read_text(encoding="utf-8").splitlines()]
tokens, calls, failed = defaultdict(int), Counter(), Counter()
for r in raw:
    key = f"{r['stage']} ({(r.get('model') or 'no model').split('/')[-1]})"
    tokens[key] += r.get("tokens") or 0
    calls[key] += 1
    failed[r["stage"]] += not r["ok"]
by_model = defaultdict(int)
for r in raw:
    if r.get("model"):
        by_model[r["model"].split("/")[-1]] += r.get("tokens") or 0
verifier_rows = [r for r in raw if r["stage"] == "verifier"]
live_ver = [r for r in verifier_rows if "update" in r]
pass_ver = [r for r in verifier_rows if "pass_end" in r]

# ---------------------------------------------------------------------------------------------- delays and notes
db = sqlite3.connect(f"file:{ROOT / 'data' / 'edustream.db'}?mode=ro", uri=True)
start = db.execute("SELECT session_start FROM lectures WHERE video_id = ?", (NEW,)).fetchone()[0]
chunk_delay = [(s - (start + e * 1000)) / 1000 for e, s in
               db.execute("SELECT end_time, sink_ts FROM chunks WHERE video_id = ?", (NEW,))]
draft_delay = [(s - (start + e * 1000)) / 1000 for e, s in
               db.execute("SELECT media_end, sink_ts FROM live_updates WHERE video_id = ?", (NEW,))]
pass_delay = [(s - (start + e * 1000)) / 1000 for e, s, f in
              db.execute("SELECT media_end, sink_ts, final FROM passes WHERE video_id = ?", (NEW,)) if not f]
flags = Counter()
for (q,) in db.execute("SELECT quality_flags FROM live_updates WHERE video_id = ? UNION ALL "
                       "SELECT quality_flags FROM passes WHERE video_id = ?", (NEW, NEW)):
    for f in json.loads(q or "[]"):
        flags[f.split(":")[0].split(" (")[0]] += 1
words = sum(len((t or "").split()) + len((b or "").split()) for t, b in
            db.execute("SELECT text, body FROM elements WHERE video_id = ?", (NEW,)))
minutes = 4040.7 / 60
notes = {"topics": db.execute("SELECT COUNT(*) FROM topics WHERE video_id = ?", (NEW,)).fetchone()[0],
         "elements": db.execute("SELECT COUNT(*) FROM elements WHERE video_id = ?", (NEW,)).fetchone()[0],
         "worked_examples": db.execute("SELECT COUNT(*) FROM elements WHERE video_id = ? AND kind = 'example'",
                                       (NEW,)).fetchone()[0],
         "glossary_terms": db.execute("SELECT COUNT(*) FROM glossary WHERE video_id = ?", (NEW,)).fetchone()[0],
         "words": words, "words_per_lecture_minute": round(words / minutes, 1)}

out = {
    "run": NEW, "compared_with": f"{OLD} on {OLD_DAY} (lexical rule only)",
    "tokens_by_stage": dict(tokens), "calls_by_stage": dict(calls), "failed_calls_by_stage": dict(failed),
    "tokens_by_model": dict(by_model),
    "share_of_daily_allowance_pct": {m: round(100 * t / DAILY, 1) for m, t in by_model.items()},
    "verifier": {"calls_for_drafts": len(live_ver), "calls_for_topics": len(pass_ver),
                 "failed": sum(not r["ok"] for r in verifier_rows),
                 "failure_reasons": Counter(r["reason"] for r in verifier_rows if not r["ok"]),
                 "tokens": sum(r.get("tokens") or 0 for r in verifier_rows),
                 "share_of_small_model_daily_pct": round(100 * sum(r.get("tokens") or 0 for r in verifier_rows)
                                                         / DAILY, 1),
                 "median_latency_s": statistics.median(r["latency_s"] for r in verifier_rows if r["ok"])},
    "quality_flags": dict(flags.most_common()),
    "delays_s": {"chunk_to_transcript_stored": {"median": pct(chunk_delay, .5), "p95": pct(chunk_delay, .95)},
                 "block_end_to_draft_stored": {"median": pct(draft_delay, .5), "p95": pct(draft_delay, .95)},
                 "stretch_end_to_topic_stored": {"median": pct(pass_delay, .5), "p95": pct(pass_delay, .95),
                                                 "min": pct(pass_delay, 0), "max": pct(pass_delay, 1)}},
    "notes": notes,
    "checks_verifier_run": check_stats(log_events(NEW)),
    "checks_lexical_run_31_oct": check_stats(log_events(OLD, OLD_DAY)),
}
(ROOT / "paper" / "eval" / "results" / "live_verifier_run.json").write_text(
    json.dumps(out, indent=2, default=dict), encoding="utf-8")
print(json.dumps(out, indent=1, default=dict))
