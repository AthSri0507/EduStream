"""Summary of one live run (any lecture): tokens per stage and model, verifier availability, delays, the notes and
what each check removed. Also exports the run for judging (results/live/<video_id>/, the format faithfulness.py
reads with EVAL_LECTURE=live:<video_id>). No model calls.

    .venv\\Scripts\\python paper\\eval\\live_summary.py <video_id> [--export]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import statistics
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
DB = ROOT / "data" / "edustream.db"
RAW_DIR = ROOT / "data" / "raw_replies"
DAILY = 200_000


def pct(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 2) if xs else None


def check_stats(video_id: str) -> dict:
    res = {"drafts": Counter(), "topics": Counter(), "generators": Counter()}
    for line in (ROOT / "run" / "logs" / "note-agent.log").read_text(encoding="utf-8", errors="replace").splitlines():
        if video_id not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("video_id") != video_id or e.get("event") not in ("update", "consolidated"):
            continue
        res["drafts" if e["event"] == "update" else "topics"].update(
            {k: v for k, v in (e.get("stats") or {}).items() if isinstance(v, (int, float))})
        res["generators"][f"{e['event']}:{e.get('generator')}"] += 1
    return {k: dict(sorted(v.items())) for k, v in res.items()}


def summarise(video_id: str) -> dict:
    raw = [json.loads(x) for x in (RAW_DIR / f"{video_id}.jsonl").read_text(encoding="utf-8").splitlines()]
    tokens, calls = defaultdict(int), Counter()
    by_model = defaultdict(int)
    for r in raw:
        model = (r.get("model") or "none").split("/")[-1]
        tokens[f"{r['stage']} ({model})"] += r.get("tokens") or 0
        calls[f"{r['stage']} ({model})"] += 1
        if r.get("model"):
            by_model[model] += r.get("tokens") or 0
    ver = [r for r in raw if r["stage"] == "verifier"]
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    start, title = db.execute("SELECT session_start, title FROM lectures WHERE video_id = ?", (video_id,)).fetchone()
    q = lambda sql: list(db.execute(sql, (video_id,)))  # noqa: E731
    chunk_delay = [(s - (start + e * 1000)) / 1000 for e, s in q("SELECT end_time, sink_ts FROM chunks WHERE video_id = ?")]
    draft_delay = [(s - (start + e * 1000)) / 1000 for e, s in
                   q("SELECT media_end, sink_ts FROM live_updates WHERE video_id = ?")]
    pass_delay = [(s - (start + e * 1000)) / 1000 for e, s, f in
                  q("SELECT media_end, sink_ts, final FROM passes WHERE video_id = ?") if not f]
    end = q("SELECT MAX(end_time) FROM chunks WHERE video_id = ?")[0][0] or 0
    return {
        "video_id": video_id, "title": title, "lecture_min": round(end / 60, 1),
        "tokens_by_stage": dict(tokens), "calls_by_stage": dict(calls),
        "failed_calls": Counter(r["stage"] for r in raw if not r["ok"]),
        "tokens_by_model": dict(by_model),
        "share_of_daily_allowance_pct": {m: round(100 * t / DAILY, 1) for m, t in by_model.items()},
        "small_model_tokens_per_lecture_min": round(by_model.get("gpt-oss-20b", 0) / max(end / 60, 1), 0),
        "verifier": {"calls": len(ver), "answered": sum(r["ok"] for r in ver),
                     "failure_reasons": Counter(r["reason"] for r in ver if not r["ok"]),
                     "tokens": sum(r.get("tokens") or 0 for r in ver),
                     "median_latency_s": statistics.median([r["latency_s"] for r in ver if r["ok"]] or [0])},
        "delays_s": {"chunk_to_transcript": {"median": pct(chunk_delay, .5), "p95": pct(chunk_delay, .95)},
                     "block_to_draft": {"median": pct(draft_delay, .5), "p95": pct(draft_delay, .95)},
                     "stretch_to_topic": {"median": pct(pass_delay, .5), "min": pct(pass_delay, 0),
                                          "max": pct(pass_delay, 1)}},
        "notes": {"updates": len(draft_delay), "passes": len(pass_delay) + 1,
                  "topics": q("SELECT COUNT(*) FROM topics WHERE video_id = ?")[0][0],
                  "elements": q("SELECT COUNT(*) FROM elements WHERE video_id = ?")[0][0],
                  "worked_examples": q("SELECT COUNT(*) FROM elements WHERE video_id = ? AND kind = 'example'")[0][0],
                  "glossary_terms": q("SELECT COUNT(*) FROM glossary WHERE video_id = ?")[0][0]},
        "checks": check_stats(video_id),
    }


def export(video_id: str) -> Path:
    """results/live/<video_id>/: raw replies, a copy of the database, and the transcript as data/live_<id>_chunks."""
    out = HERE / "results" / "live" / video_id
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(RAW_DIR / f"{video_id}.jsonl", out / "raw_replies.jsonl")
    src = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    dst = sqlite3.connect(out / "replay_edustream.db")
    src.backup(dst)                                   # consistent copy even while the sink is running
    dst.close()
    rows = src.execute("SELECT chunk_id, start_time, end_time, text FROM chunks WHERE video_id = ? ORDER BY chunk_id",
                       (video_id,)).fetchall()
    (HERE / "data" / f"live_{video_id}_chunks.jsonl").write_text(
        "".join(json.dumps({"chunk_id": c, "start_time": s, "end_time": e, "text": t or ""}, ensure_ascii=False)
                + "\n" for c, s, e, t in rows), encoding="utf-8")
    return out


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("video_id")
    ap.add_argument("--export", action="store_true")
    a = ap.parse_args()
    s = summarise(a.video_id)
    if a.export:
        out = export(a.video_id)
        (out / "summary.json").write_text(json.dumps(s, indent=2, default=dict), encoding="utf-8")
    print(json.dumps(s, indent=1, default=dict))
