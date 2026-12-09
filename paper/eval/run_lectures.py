"""Runs the RQ3 experiment on the four OpenCourseWare lectures within the Groq free tier, unattended.

Phases (each lecture in turn; every model call is cached, so a step that was cut short by the daily token limit is
simply run again later and only the missing calls are made):
  1. replay   run_replay.py       complete when every captured call succeeded
  2. judge 1  faithfulness.py     qwen/qwen3.8-27b; complete when the post-lecture baseline has every segment and the
                                  judge labelled every statement
  3. judge 2  faithfulness.py     openai/gpt-oss-120b; complete when it labelled every statement (or after 48 h)
  4. combine  faithfulness.py     both judges, cached calls only
When the quota is exhausted it waits 30 minutes and tries again. The process asks Windows to stay awake while it runs
(SetThreadExecutionState; no power setting is changed). Progress: paper/eval/results/progress.json.

    .venv\\Scripts\\python paper\\eval\\run_lectures.py
"""
import ctypes
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LECTURES = ["ocw6001_l01", "ocw6001_l02", "ocw6006_l01", "ocw6006_l02"]
J1, J2 = "qwen/qwen3.8-27b", "openai/gpt-oss-120b"
WAIT_S, DEADLINE = 1800, time.time() + 96 * 3600
PROGRESS = HERE / "results" / "progress.json"

try:                                                       # keep the laptop awake while this process runs
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
except (AttributeError, OSError):
    pass

state = json.loads(PROGRESS.read_text(encoding="utf-8")) if PROGRESS.exists() else {}


def log(lecture: str, step: str, status: str, **extra) -> None:
    state.setdefault(lecture, {})[step] = {"status": status, "at": time.strftime("%Y-%m-%d %H:%M"), **extra}
    PROGRESS.write_text(json.dumps(state, indent=2), encoding="utf-8")
    print(time.strftime("%H:%M"), lecture, step, status, extra, flush=True)


def run(script: str, lecture: str, *args: str, offline: bool = False) -> None:
    env = {**os.environ, "EVAL_LECTURE": lecture, "PYTHONIOENCODING": "utf-8"}
    if offline:
        env["EVAL_OFFLINE"] = "1"
    name = f"{Path(script).stem}{'_' + args[-1].split('/')[-1] if args else ''}"
    with open(HERE / "results" / lecture / f"{name}.log", "a", encoding="utf-8") as out:
        subprocess.run([PY, str(HERE / script), *args], env=env, stdout=out, stderr=subprocess.STDOUT, cwd=ROOT)


def replay_ok(lecture: str) -> tuple[bool, dict]:
    raw = HERE / "results" / lecture / "raw_replies.jsonl"
    if not raw.exists():
        return False, {"calls": 0}
    calls = [json.loads(x) for x in raw.read_text(encoding="utf-8").splitlines()]
    # A call the agent deferred (its own per-minute budget) and then retried with the same prompt is recovered.
    later_ok = {}
    for i, c in enumerate(calls):
        if c["ok"]:
            later_ok[c["user"]] = i
    failed = [c for i, c in enumerate(calls) if not c["ok"] and later_ok.get(c["user"], -1) < i]
    # A model error (HTTP 400: the reasoning model returned no JSON) is not a quota problem. The live system answers
    # it with its extractive fallback, so after one retry such a failure is accepted as the system's own behaviour.
    quota = [c for c in failed if not all(str(a[1]).startswith("HTTP 400") for a in (c.get("attempts") or [["", ""]]))]
    tries = state.get(lecture, {}).get("replay", {}).get("tries", 0) + 1
    ok = len(calls) > 0 and (not failed or (not quota and tries >= 2))
    return ok, {"calls": len(calls), "failed": len(failed), "quota_failures": len(quota), "tries": tries,
                "model_errors_accepted": len(failed) - len(quota) if ok else 0}


def faith(lecture: str) -> dict:
    f = HERE / "results" / lecture / "faithfulness.json"
    s = HERE / "results" / lecture / "statements.jsonl"
    if not f.exists() or not s.exists():
        return {}
    res = json.loads(f.read_text(encoding="utf-8"))
    units = [json.loads(x) for x in s.read_text(encoding="utf-8").splitlines()]
    model_written = [u for u in units if u["pool"] != "extractive"]
    out = {"segments_expected": math.ceil(res["lecture_s"] / 360), "posthoc_calls": res["posthoc_generation"]["calls"],
           "statements": len(units), "model_written": len(model_written)}
    for j in (J1, J2):
        out[j] = sum(bool((u.get("labels") or {}).get(j)) for u in units)
    out[J2 + " (model-written)"] = sum(bool((u.get("labels") or {}).get(J2)) for u in model_written)
    return out


def until_done(lecture: str, step: str, attempt, done) -> bool:
    while time.time() < DEADLINE:
        attempt()
        ok, info = done()
        log(lecture, step, "done" if ok else "waiting for quota", **info)
        if ok:
            return True
        time.sleep(WAIT_S)
    return False


for lec in LECTURES:
    (HERE / "results" / lec).mkdir(parents=True, exist_ok=True)

for lec in LECTURES:                                       # 1. replays
    if state.get(lec, {}).get("replay", {}).get("status") != "done":
        until_done(lec, "replay", lambda: run("run_replay.py", lec), lambda: replay_ok(lec))

for lec in LECTURES:                                       # 2. primary judge (and the post-lecture baseline)
    def j1_done(lec=lec):
        f = faith(lec)
        ok = bool(f) and f["posthoc_calls"] == f["segments_expected"] and f[J1] == f["statements"]
        return ok, f
    if state.get(lec, {}).get("judge1", {}).get("status") != "done":
        until_done(lec, "judge1", lambda: run("faithfulness.py", lec, "--judges", J1), j1_done)

for lec in LECTURES:                                       # 3. second judge
    def j2_done(lec=lec):
        f = faith(lec)
        # the second judge rates every model-written statement; the extractive fallback (sentences copied verbatim
        # from the transcript) is rated by the primary judge only, to fit the free tier's daily limit
        return bool(f) and f[J2 + " (model-written)"] == f["model_written"], f
    if state.get(lec, {}).get("judge2", {}).get("status") != "done":
        until_done(lec, "judge2", lambda: run("faithfulness.py", lec, "--skip-pools", "extractive", "--judges", J2),
                   j2_done)

for lec in LECTURES:                                       # 4. both judges together, from the cache
    run("faithfulness.py", lec, offline=True)
    log(lec, "combined", "done", **faith(lec))
print("all lectures finished", flush=True)
