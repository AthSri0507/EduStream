"""Experiment E1 for the paper: replay the 67-minute Hypothesis Testing lecture (transcript of the 31 Oct run) through
the real Note Agent (bench/replay_notebook.py, no Kafka) and record every raw model reply before any check runs.

The verified notes come from the replay's own database; the raw replies give the same notes without verification.

    .venv\\Scripts\\python paper\\eval\\run_replay.py

Writes paper/eval/data/run3_chunks.jsonl, paper/eval/results/raw_replies.jsonl and copies the replay database to
paper/eval/results/replay_edustream.db.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
HERE = Path(__file__).resolve().parent
SNAP = ROOT / "data" / "snapshots" / "hypothesis-rerun2-2026-10-31" / "edustream.db"
VIDEO, TITLE = "hypothesis_testing_0208", "Hypothesis Testing"

import os  # noqa: E402

LECTURE = os.environ.get("EVAL_LECTURE", "hypothesis")
TITLES = {"ocw6001_l01": "Python · Lecture 1 (Bell)", "ocw6001_l02": "Python · Lecture 2 (Bell)",
          "ocw6006_l01": "Algorithms · Lecture 1 (Ku)", "ocw6006_l02": "Algorithms · Lecture 2 (Demaine)"}
OUT = HERE / "results" if LECTURE == "hypothesis" else HERE / "results" / LECTURE
OUT.mkdir(parents=True, exist_ok=True)
if LECTURE == "hypothesis":
    # 1. the transcript exactly as the 31 Oct run stored it
    conn = sqlite3.connect(f"file:{SNAP}?mode=ro", uri=True)
    rows = conn.execute("SELECT chunk_id, start_time, end_time, text FROM chunks WHERE video_id = ? ORDER BY chunk_id",
                        (VIDEO,)).fetchall()
    chunks_path = HERE / "data" / "run3_chunks.jsonl"
else:
    # 1. an OpenCourseWare lecture as EduStream's workers transcribe it (base.en, 10 s chunks, repetition-penalty retry)
    VIDEO, TITLE = LECTURE, TITLES[LECTURE]
    src = ROOT / "bench" / "results" / f"chunks_base.en-reppen_{LECTURE}_10s.jsonl"
    rows = [(c["chunk_id"], c["start_time"], c["end_time"], c.get("text") or "")
            for c in map(json.loads, src.read_text(encoding="utf-8").splitlines())]
    chunks_path = HERE / "data" / f"{LECTURE}_chunks.jsonl"
chunks_path.write_text("".join(json.dumps({"chunk_id": c, "start_time": s, "end_time": e, "text": t or ""},
                                          ensure_ascii=False) + "\n" for c, s, e, t in rows), encoding="utf-8")
minutes = (rows[-1][2]) / 60
print(f"{len(rows)} chunks, {minutes:.1f} min")

# 2. capture every model reply on its way back to the agent
from bench import replay_notebook as rn  # noqa: E402  (sets LLM_CACHE=on etc.)

captured = []
from agents.verifier import SYSTEM as VERIFIER_SYSTEM  # noqa: E402
original = rn.llm.Client.complete_json


def capture(self, system, user, max_tokens=1500, **kw):
    t0 = time.time()
    result = original(self, system, user, max_tokens=max_tokens, **kw)
    stage = "live" if system == rn.na.LIVE_SYSTEM else "verifier" if system == VERIFIER_SYSTEM else "consolidation"
    captured.append({"stage": stage, "ok": result.ok,
                     "model": result.model, "tokens": result.tokens, "latency_s": result.latency_s,
                     "cached": getattr(result, "cached", None), "wall_s": round(time.time() - t0, 3),
                     "user": user, "data": result.data if result.ok else None, "reason": result.reason,
                     "attempts": [list(x) for x in (getattr(result, "attempts", None) or [])]})
    return result


rn.llm.Client.complete_json = capture
sys.argv = ["replay", "--chunks", str(chunks_path), "--title", TITLE, "--video", VIDEO,
            "--minutes", f"{minutes:.2f}", "--out", f"paper_{LECTURE}"]
rn.main()

(OUT / "raw_replies.jsonl").write_text(
    "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in captured), encoding="utf-8")
out = ROOT / "bench" / "results" / f"replay_paper_{LECTURE}"
shutil.copy(out / "edustream.db", OUT / "replay_edustream.db")
shutil.copy(out / "summary.json", OUT / "replay_summary.json")
print("captured", len(captured), "calls;", sum(c["ok"] for c in captured), "ok")
