"""Live runs for the paper, one command, unattended: checks the quota, keeps the laptop awake, starts the pipeline
with the models on, plays each lecture in real time, waits for its final topic pass, runs the reliability checks,
summarises and exports the run, and (with --judge) labels it with the primary judge. Stops the pipeline at the end.

    .venv\\Scripts\\python paper\\eval\\live_series.py L2 L4 --judge
    .venv\\Scripts\\python paper\\eval\\live_series.py --plan          # quota check only: when can each lecture start?

Lectures: L1 statistics (file), L2/L3 MIT 6.0001 lectures 1 and 2, L4/L5 MIT 6.006 lectures 1 and 2.
Video ids: <item>_live_<MMDD>. Progress: paper/eval/results/live/STATUS.md. Never prints the API key.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOGS = ROOT / "run" / "logs"
RAW = ROOT / "data" / "raw_replies"
STATUS = HERE / "results" / "live" / "STATUS.md"
LECTURES = {
    "L1": ("hypothesis", 67.3, ["--file", str(ROOT / "8th February Hypothesis Testing.mkv")], "Hypothesis Testing (8 Feb)"),
    "L2": ("ocw6001_l01", 43.1, None, None),
    "L3": ("ocw6001_l02", 43.5, None, None),
    "L4": ("ocw6006_l01", 45.6, None, None),
    "L5": ("ocw6006_l02", 50.3, None, None),
}
DAILY, MARGIN = 200_000, 25_000
PER_MIN_20B = 2_300           # small-model tokens per lecture minute (L1 1,486 on 22 Nov; L2 1,930 on 23 Nov with
                              # 7 of 8 topic checks held back; about 2,300 once they run)


def status(msg: str) -> None:
    line = f"{dt.datetime.now():%a %d %b %H:%M}  {msg}"
    print(line, flush=True)
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    with STATUS.open("a", encoding="utf-8") as f:
        f.write(f"- {line}\n")


def keep_awake(on: bool) -> None:
    flags = 0x80000000 | (0x00000001 | 0x00000002 if on else 0)      # ES_CONTINUOUS | SYSTEM | DISPLAY
    ctypes.windll.kernel32.SetThreadExecutionState(flags)


def normal_priority() -> str:
    """Runs this script, and so every component it starts, at normal priority. Task Scheduler starts a task below
    normal (priority 7) and the pipeline inherits it; on this hybrid CPU Windows then keeps it on the efficiency cores
    (24 Nov: Whisper took 11.6 s per 10 s chunk instead of 2.1 s, and the notes fell 15 minutes behind)."""
    import psutil
    p = psutil.Process()
    if p.nice() != psutil.NORMAL_PRIORITY_CLASS:
        p.nice(psutil.NORMAL_PRIORITY_CLASS)
    return {psutil.NORMAL_PRIORITY_CLASS: "normal"}.get(p.nice(), str(p.nice()))


def small_model_usage(since: float) -> list[tuple[float, int]]:
    rows = []
    for f in RAW.glob("*.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("ts", 0) >= since and (r.get("model") or "").endswith("gpt-oss-20b"):
                rows.append((r["ts"], r.get("tokens") or 0))
    return sorted(rows)


def can_start(minutes: float) -> tuple[bool, float, str]:
    """(ok, earliest start epoch, explanation) for a lecture of `minutes`, from the rolling 24 h small-model use."""
    need = minutes * PER_MIN_20B
    now = time.time()
    rows = small_model_usage(now - 86_400)
    used = sum(t for _, t in rows)
    if used + need + MARGIN <= DAILY:
        return True, now, f"small model used {used:,} in 24 h; this lecture needs about {need:,.0f}"
    freed, at = used, now
    for ts, t in rows:                                 # oldest first: when does enough drop out of the window?
        freed -= t
        at = ts + 86_400
        if freed + need + MARGIN <= DAILY:
            break
    return False, at, f"small model used {used:,} in 24 h; needs about {need:,.0f}; start after " \
                      f"{dt.datetime.fromtimestamp(at):%a %H:%M}"


def probe() -> str | None:
    """A tiny call to each model; None if both answer, else the problem (the key is never printed)."""
    import requests
    from common import config  # noqa: F401  (loads .env)
    key = os.environ.get("GROQ_API_KEY", "")
    base = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
    for model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b"):
        try:
            r = requests.post(f"{base}/chat/completions", timeout=60, headers={"Authorization": f"Bearer {key}"},
                              json={"model": model, "max_tokens": 16, "reasoning_effort": "low",
                                    "messages": [{"role": "user", "content": "Reply OK."}]})
        except requests.RequestException as exc:
            return f"{model}: {type(exc).__name__}"
        if r.status_code != 200:
            body = re.sub(r"(gsk_|Bearer )\S+", "[hidden]", r.text)[:200]
            return f"{model}: HTTP {r.status_code} {body}"
    return None


def broker_up() -> bool:
    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex(("localhost", 9092)) == 0


def ps(script: str, *args: str, env: dict | None = None) -> int:
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                           str(ROOT / "scripts" / script), *args], cwd=ROOT, env=env).returncode


def agent_started_since(t0: float) -> bool:
    log = LOGS / "note-agent.log"
    if not log.exists():
        return False
    for line in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]):
        if '"event": "started"' in line:
            e = json.loads(line)
            return e["ts"] / 1000 >= t0 and e.get("llm_enabled") is True
    return False


def start_pipeline() -> None:
    t0 = time.time()
    # the full per-minute allowance for the note agent: nothing else uses the models during a run (23 Nov: with the
    # default share of 0.6, 7 of 8 topic-pass verifier calls on a dense lecture were held back)
    ps("start_all.ps1", "-Minimized", env={**os.environ, "LLM_ENABLED": "true", "LLM_NOTES_TPM_SHARE": "1.0"})
    deadline = time.time() + 300
    while not agent_started_since(t0 - 5):
        if time.time() > deadline:
            raise RuntimeError("the note agent did not start with the models on within 5 minutes")
        time.sleep(5)
    time.sleep(20)                                    # workers and Streams join their groups


def final_pass_done(video_id: str) -> bool:
    for line in (LOGS / "note-agent.log").read_text(encoding="utf-8", errors="replace").splitlines()[-400:]:
        if video_id in line and '"consolidated"' in line and '"final": true' in line:
            return True
    return False


MAX_VERIFIER_MISSES = 3        # updates or passes whose verifier check finally failed (a fixed 400 does not count)
CHUNK_S = 10.0
MAX_ASR_MS = 6_000             # median over the last 12 chunks; 2.1 s is normal, 11.6 s on 24 Nov
MAX_ASR_BEHIND = 12            # chunks (two minutes) the transcription may trail the lecture source


def transcribed(video_id: str) -> list[dict]:
    rows = []
    for log in LOGS.glob("worker-w*.log"):
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            if video_id in line and '"transcribed"' in line:
                rows.append(json.loads(line))
    return sorted(rows, key=lambda r: r["ts"])


def asr_problem(video_id: str, started: float | None = None) -> str | None:
    """Transcription too slow to keep up: the notes would trail the lecture and the final pass come too late."""
    rows = transcribed(video_id)
    recent = sorted(r.get("proc_ms") or 0 for r in rows[-12:])
    if len(recent) == 12 and recent[6] > MAX_ASR_MS:
        return f"transcription takes {recent[6] / 1000:.1f} s per {CHUNK_S:.0f} s chunk (CPU throttled?)"
    if started is not None:
        elapsed = time.time() - started
        behind = (elapsed - 60) / CHUNK_S - len(rows)
        if elapsed > 300 and behind > MAX_ASR_BEHIND:
            return f"transcription is {behind:.0f} chunks behind the lecture"
    return None


def health(video_id: str, started: float | None = None) -> str | None:
    """A reason to stop the run now, or None. Checked every 20 s, from the run's raw replies and worker logs; the
    transcription checks only while the lecture plays (`started`)."""
    if not broker_up():
        return "the Kafka broker is down"
    if started is not None:
        slow = asr_problem(video_id, started)
        if slow:
            return slow
    raw = RAW / f"{video_id}.jsonl"
    rows = [json.loads(x) for x in raw.read_text(encoding="utf-8").splitlines()] if raw.exists() else []
    if any("429" in " ".join(str(a) for a in r.get("attempts") or []) for r in rows):
        return "the provider answered HTTP 429 (rate or daily limit)"
    if any(r["stage"] == "live" and not r["ok"] for r in rows):
        return "a live draft call failed, so that update fell back to extractive notes"
    outcome: dict[tuple, bool] = {}
    for r in rows:
        if r["stage"] == "verifier":
            k = ("update", r.get("update")) if "update" in r else ("pass", r.get("pass_end"))
            outcome[k] = outcome.get(k, False) or r["ok"]
    misses = sum(not ok for ok in outcome.values())
    if misses >= MAX_VERIFIER_MISSES:
        return f"the verifier failed for {misses} updates or passes, so they fell back to the lexical rule"
    return None


def run_lecture(label: str, judge: bool) -> bool:
    item, minutes, file_args, title = LECTURES[label]
    video_id = f"{item}_live_{dt.date.today():%m%d}"
    for suffix in "bcdefgh":                      # a lecture repeated on the same day gets a fresh id
        if not (RAW / f"{video_id}.jsonl").exists() and not (ROOT / "run" / "lectures_aborted" / f"{video_id}.json").exists():
            break
        video_id = f"{item}_live_{dt.date.today():%m%d}{suffix}"
    ok, at, why = can_start(minutes)
    if not ok:
        status(f"{label} {video_id}: NOT STARTED, quota: {why}")
        return False
    problem = probe()
    if problem:
        status(f"{label} {video_id}: NOT STARTED, a model did not answer: {problem}")
        return False
    ps("stop_all.ps1")                       # always a fresh pipeline, so it runs with this script's settings
    start_pipeline()
    status(f"{label} {video_id}: playing ({minutes} min); {why}")
    src = ["-m", "producer.lecture_source"] + (file_args + ["--video-id", video_id, "--title", f"{title} (live {video_id[-4:]})"]
                                               if file_args else ["--lecture", f"{item}={video_id}"])
    started = time.time()

    def shelve() -> None:
        state = ROOT / "run" / "lectures" / f"{video_id}.json"
        if state.exists():                   # keeps verify_run of later runs clean
            (ROOT / "run" / "lectures_aborted").mkdir(exist_ok=True)
            state.replace(ROOT / "run" / "lectures_aborted" / state.name)

    def abort(reason: str) -> bool:
        shelve()
        status(f"{label} {video_id}: ABORTED after {(time.time() - started) / 60:.0f} min: {reason}. "
               f"Quota saved; rerun this lecture after fixing the cause.")
        return False

    with (LOGS / f"source-console-{video_id}.txt").open("w", encoding="utf-8") as out:
        proc = subprocess.Popen([PY, *src], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
        while proc.poll() is None:
            time.sleep(20)
            reason = health(video_id, started)
            if reason:
                proc.terminate()
                proc.wait(timeout=60)
                return abort(reason)
    if proc.returncode != 0:
        status(f"{label} {video_id}: FAILED, the lecture source exited with {proc.returncode} (see run/logs)")
        return False
    deadline = time.time() + 900
    while not final_pass_done(video_id):
        reason = health(video_id)
        if reason:
            return abort(reason)
        if time.time() > deadline:
            shelve()
            status(f"{label} {video_id}: FAILED, no final topic pass within 15 minutes of the end")
            return False
        time.sleep(15)
    v = subprocess.run([PY, "-m", "bench.verify_run", "--label", f"live_{video_id}", "--db"], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    verdict = (v.stdout.strip().splitlines() or ["?"])[-1]
    import live_summary
    s = live_summary.summarise(video_id)
    out_dir = live_summary.export(video_id)
    (out_dir / "summary.json").write_text(json.dumps(s, indent=2, default=dict), encoding="utf-8")
    status(f"{label} {video_id}: DONE. checks: {verdict}. small model {s['tokens_by_model'].get('gpt-oss-20b', 0):,} "
           f"tokens ({s['share_of_daily_allowance_pct'].get('gpt-oss-20b')}%), verifier answered "
           f"{s['verifier']['answered']}/{s['verifier']['calls']}, drafts median {s['delays_s']['block_to_draft']['median']} s, "
           f"extractive drafts {s['checks']['generators'].get('update:extractive', 0)}/{s['notes']['updates']}")
    if judge:
        j = subprocess.run([PY, str(HERE / "faithfulness.py"), "--judges", "qwen/qwen3.8-27b", "--no-baselines"],
                           cwd=ROOT, env={**os.environ, "EVAL_LECTURE": f"live:{video_id}", "PYTHONIOENCODING": "utf-8"},
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        status(f"{label} {video_id}: primary judge {'done' if j.returncode == 0 else 'FAILED (rerun later; cached)'}")
    return v.returncode == 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("lectures", nargs="*", help="L1 to L5, in the order to play them")
    ap.add_argument("--judge", action="store_true", help="label each run with the primary judge afterwards")
    ap.add_argument("--plan", action="store_true", help="only report when each lecture could start")
    ap.add_argument("--keep-running", action="store_true", help="leave the pipeline running at the end")
    a = ap.parse_args()
    bad = [x for x in a.lectures if x not in LECTURES]
    if bad:
        ap.error(f"unknown lecture(s) {bad}; choose from {list(LECTURES)}")
    if a.plan or not a.lectures:
        for label, (_, minutes, _, _) in LECTURES.items():
            print(label, can_start(minutes)[2])
        return 0
    keep_awake(True)
    print(f"process priority: {normal_priority()}", flush=True)
    ok = True
    try:
        for label in a.lectures:
            ok = run_lecture(label, a.judge) and ok
    except Exception as exc:  # noqa: BLE001 - always record why the series stopped
        status(f"series STOPPED: {type(exc).__name__}: {exc}")
        ok = False
    finally:
        if not a.keep_running:
            ps("stop_all.ps1")
        keep_awake(False)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
