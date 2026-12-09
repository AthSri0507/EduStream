"""Fault tests E2 (note-agent kills, models on) and E3 (broker stop / kill, models off), approved 3 Dec 2026.

One trial = reset Kafka and the database, start the pipeline (3 workers), play the three demo lectures for 8 minutes
each (producer.lecture_source --demo --limit-seconds 480), inject the faults, wait for the final passes (or a
timeout), dump the topics and the consumer-group offsets, run bench.verify_run --db, stop everything.

  e2   10 hard kills of the note agent (psutil kill of the launcher and the interpreter; run_component.ps1 restarts
       it). Each kill is fired by an observed event, so that kills land in different stages:
         draft_inference      a window that completes a 90 s block arrives  (+0.4 s)
         draft_verification   a draft reply is logged (raw_replies)          (+0.1 s)
         publication          a draft's verifier reply is logged             (+0.0 s)
         idle                 an update is logged                            (+25 s)
         pass_inference       update 3 of a lecture is logged (a stretch is due) (+3 s), or a non-final pass (+58 s)
         pass_verification    a consolidation reply is logged                (+0.1 s)
       A kill is armed only after the agent restarted and rebuilt its memory after the previous one (+12 s).
       Where a kill actually landed is decided afterwards from the evidence (fault_analysis.py), not from the
       trigger. Right after each kill the committed offsets of the note-agent group are read.
  b1   broker: Ctrl+C to the broker JVM (controlled shutdown) at session start + 180 s, restart after 30 s
  b2   broker: hard kill (taskkill /F /T) at +180 s, restart after 30 s
  b3   broker: hard kill at +180 s, restart after 150 s (longer than the producers' 120 s delivery timeout)

Outputs: paper/eval/results/faults/<label>/ (events.jsonl, faults.json, topics.json, offsets.json, source.txt) and
bench/results/verify_fault_<label>.json. The API key is loaded by the pipeline itself; nothing here reads .env.

    .venv\\Scripts\\python paper\\eval\\fault_harness.py b1 --label b1_clean_stop
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import psutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from kafka import KafkaAdminClient, KafkaConsumer, TopicPartition  # noqa: E402

from common.config import DEMO_LECTURES, GROUP_NOTES, TOPIC_NOTES, TOPIC_TRANSCRIPTS, TOPIC_WINDOWS  # noqa: E402

logging.getLogger("kafka").setLevel(logging.CRITICAL)
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOGS = ROOT / "run" / "logs"
RAW = ROOT / "data" / "raw_replies"
PIDS = ROOT / "run" / "pids"
VIDEOS = list(DEMO_LECTURES.values())
BOOT = "localhost:9092"
LIMIT_S = 480
UPDATE_CHUNKS = 9                       # 90 s blocks of 10 s chunks


def now() -> float:
    return time.time()


def keep_awake(on: bool) -> None:
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def ps(script: str, *args: str, env: dict | None = None) -> int:
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                           str(ROOT / "scripts" / script), *args], cwd=ROOT, env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


def broker_up() -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("localhost", 9092)) == 0


class Tail:
    def __init__(self, path: Path):
        self.path, self.pos = path, path.stat().st_size if path.exists() else 0

    def lines(self) -> list[str]:
        if not self.path.exists():
            return []
        with self.path.open("rb") as f:
            f.seek(self.pos)
            data = f.read()
        cut = data.rfind(b"\n") + 1
        self.pos += cut
        return [x for x in data[:cut].decode("utf-8", "replace").splitlines() if x.strip()]


def agent_procs() -> list[psutil.Process]:
    out = []
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            cmd = " ".join(p.info["cmdline"] or [])
        except (psutil.Error, TypeError):
            continue
        if p.info["name"] and p.info["name"].lower() == "python.exe" and "agents.note_agent" in cmd:
            out.append(p)
    return out


def committed(admin: KafkaAdminClient | None, group: str) -> dict:
    try:
        offs = admin.list_group_offsets({group: None}).get(group, {})      # kafka-python 3.x name
        return {f"{tp.topic}:{tp.partition}": om.offset for tp, om in offs.items()}
    except Exception as exc:                      # noqa: BLE001  (broker down during E3)
        return {"error": type(exc).__name__}


class Trial:
    def __init__(self, kind: str, label: str):
        self.kind, self.label = kind, label
        self.out = HERE / "results" / "faults" / label
        self.out.mkdir(parents=True, exist_ok=True)
        self.events = (self.out / "events.jsonl").open("w", encoding="utf-8")
        self.faults: list[dict] = []
        self.admin = None

    def ev(self, kind: str, **kw) -> None:
        self.events.write(json.dumps({"t": round(now(), 3), "kind": kind, **kw}, ensure_ascii=False) + "\n")
        self.events.flush()

    # ---------------------------------------------------------------- set-up
    def start(self) -> None:
        if broker_up():
            raise SystemExit("a broker is already running: stop the pipeline first")
        for v in VIDEOS:                                     # the raw-reply log appends: start each trial empty
            f = RAW / f"{v}.jsonl"
            if f.exists():
                f.rename(f.with_name(f"{v}.before_{self.label}_{int(now())}.jsonl"))
        self.env = {**os.environ, "LLM_ENABLED": "true" if self.kind == "e2" else "false",
                    "LLM_NOTES_TPM_SHARE": "1.0"}
        self.t0 = now()
        self.ev("reset")
        ps("reset.ps1", "-Force")
        self.ev("start_all")
        ps("start_all.ps1", "-Minimized", "-Workers", "3", env=self.env)
        self.agent_log = Tail(LOGS / "note-agent.log")
        self.agent_log.pos = 0
        deadline = now() + 300
        while not self.agent_started_since(self.t0):
            if now() > deadline:
                raise RuntimeError("note agent did not start")
            time.sleep(2)
        time.sleep(20)                                       # groups settle
        self.admin = KafkaAdminClient(bootstrap_servers=BOOT, client_id="fault-harness")
        self.windows = KafkaConsumer(bootstrap_servers=BOOT, group_id=None, enable_auto_commit=False,
                                     isolation_level="read_committed", client_id="fault-harness-windows")
        tps = [TopicPartition(TOPIC_WINDOWS, p) for p in sorted(self.windows.partitions_for_topic(TOPIC_WINDOWS))]
        self.windows.assign(tps)
        self.windows.seek_to_end(*tps)
        self.agent_log = Tail(LOGS / "note-agent.log")
        self.raws = {v: Tail(RAW / f"{v}.jsonl") for v in VIDEOS}
        for t in self.raws.values():
            t.pos = 0
        self.src_out = (self.out / "source.txt").open("w", encoding="utf-8")
        self.source = subprocess.Popen([PY, "-u", "-m", "producer.lecture_source", "--demo", "--limit-seconds",
                                        str(LIMIT_S)], cwd=ROOT, stdout=self.src_out, stderr=subprocess.STDOUT,
                                       env=self.env)
        self.t_source = now()
        self.ev("source_started", pid=self.source.pid)

    def agent_started_since(self, t: float) -> bool:
        for line in self.agent_log.lines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("event") == "started" and e["ts"] / 1000 >= t:
                return e.get("llm_enabled") is (self.kind == "e2")
        return False

    def session_start(self) -> float | None:
        for v in VIDEOS:
            p = ROOT / "run" / "lectures" / f"{v}.json"
            if p.exists():
                try:
                    return json.loads(p.read_text(encoding="utf-8"))["session_start"] / 1000
                except (ValueError, KeyError):
                    pass
        return None

    # ---------------------------------------------------------------- observation
    def observe(self) -> list[dict]:
        seen = []
        try:
            for recs in self.windows.poll(timeout_ms=50).values():
                for r in recs:
                    try:
                        w = json.loads(r.value)
                    except ValueError:
                        continue
                    e = {"kind": "window", "video": w.get("video_id"), "partition": r.partition, "offset": r.offset,
                         "window_start": w.get("window_start"), "chunk_ids": w.get("chunk_ids"),
                         "completes_block": any(c % UPDATE_CHUNKS == UPDATE_CHUNKS - 1 for c in w.get("chunk_ids") or [])}
                    seen.append(e)
        except Exception:                                    # noqa: BLE001 (broker down)
            pass
        for v, tail in self.raws.items():
            for line in tail.lines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                seen.append({"kind": "raw", "video": v, "stage": r.get("stage"), "update": r.get("update"),
                             "pass_end": r.get("pass_end"), "ok": r.get("ok"), "ts": r.get("ts"),
                             "wall_s": r.get("wall_s")})
        for line in self.agent_log.lines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("event") in ("started", "memory_rebuilt", "update", "consolidated", "llm_all_failed",
                                  "consolidation_deferred", "produce_failed_exiting", "commit_failed_revoked"):
                keep = {k: e.get(k) for k in ("event", "ts", "video_id", "update", "pass_index", "final", "generator",
                                              "records", "partitions", "llm_enabled", "reason")}
                seen.append({"kind": "log", **keep})
        for e in seen:
            self.ev(e["kind"], **{k: v for k, v in e.items() if k != "kind"})
        return seen

    def finished(self, seen_all: list[dict]) -> bool:
        finals = {e["video_id"] for e in seen_all if e["kind"] == "log" and e.get("event") == "consolidated"
                  and e.get("final")}
        return set(VIDEOS) <= finals

    # ---------------------------------------------------------------- faults
    def kill_agent(self, spec: str, trigger: dict) -> None:
        procs = agent_procs()
        t = now()
        for p in procs:
            try:
                p.kill()
            except psutil.Error:
                pass
        offs = committed(self.admin, GROUP_NOTES)
        rec = {"n": len(self.faults) + 1, "spec": spec, "t_kill": round(t, 3), "pids": [p.pid for p in procs],
               "trigger": trigger, "committed_after_kill": offs, "t_offsets": round(now(), 3)}
        self.faults.append(rec)
        self.ev("kill", **rec)
        print(f"kill {rec['n']} ({spec}) at +{t - self.t_source:.0f}s pids {rec['pids']}", flush=True)

    def broker_pid(self) -> tuple[int | None, int | None]:
        f = PIDS / "broker.pid"
        win = int(f.read_text().strip()) if f.exists() else None
        java = None
        if win:
            try:
                for c in psutil.Process(win).children(recursive=True):
                    if c.name().lower() == "java.exe":
                        java = c.pid
            except psutil.Error:
                pass
        return win, java

    def broker_fault(self, mode: str, outage_s: float) -> None:
        win, java = self.broker_pid()
        t = now()
        rec = {"spec": mode, "t_fault": round(t, 3), "broker_window": win, "broker_java": java,
               "committed_before": {g: committed(self.admin, g) for g in self.groups()}}
        if mode == "clean_stop":
            if not java:
                raise RuntimeError("broker JVM not found: the clean stop cannot be sent (harness failure)")
            rc = subprocess.run([PY, str(HERE / "ctrl_c.py"), str(java)], capture_output=True, text=True)
            rec["ctrl_c_rc"], rec["ctrl_c_out"] = rc.returncode, rc.stdout.strip()
        else:
            subprocess.run(["taskkill", "/PID", str(win), "/T", "/F"], capture_output=True)
        deadline = now() + 120
        while broker_up() and now() < deadline:
            time.sleep(0.2)
        if broker_up():
            rec["t_port_closed"] = None
            rec["outcome"] = "fault not delivered: port 9092 still open 120 s after the stop signal"
            self.faults.append(rec)
            self.ev("fault_not_delivered", **rec)
            raise RuntimeError(rec["outcome"])
        rec["t_port_closed"] = round(now(), 3)
        java_alive_until = None
        if java:
            while psutil.pid_exists(java) and now() < deadline:
                time.sleep(0.2)
            java_alive_until = round(now(), 3)
        rec["t_java_exited"] = java_alive_until
        self.ev("broker_down", **rec)
        print(f"broker {mode}: port closed after {rec['t_port_closed'] - t:.1f}s", flush=True)
        while now() < t + outage_s:
            self.observe()
            time.sleep(0.5)
        rec["t_restart_cmd"] = round(now(), 3)
        if mode == "clean_stop" and win:                    # the old console window stays open after Ctrl+C
            subprocess.run(["taskkill", "/PID", str(win), "/T", "/F"], capture_output=True)
        ps("start_all.ps1", "-Minimized", "-Workers", "3", env=self.env)
        rec["t_port_open"] = round(now(), 3) if broker_up() else None
        self.ev("broker_up", t_port_open=rec["t_port_open"])
        print(f"broker restarted, port open at +{(rec['t_port_open'] or now()) - t:.0f}s after the fault", flush=True)
        self.faults.append(rec)

    def groups(self) -> list[str]:
        try:
            return sorted(g["group_id"] for g in self.admin.list_groups())
        except Exception:                                    # noqa: BLE001
            return [GROUP_NOTES]

    # ---------------------------------------------------------------- main loop
    def run(self) -> None:
        keep_awake(True)
        # A process started from a background shell inherits "Ctrl+C ignored" (CREATE_NEW_PROCESS_GROUP), and so
        # would the broker JVM started through start_all: the clean stop of B1 was then ignored (attempt of 3 Dec,
        # 13:45, void). Re-enable it here, as in an interactive terminal, before any component is started.
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
        try:
            self.start()
            seen_all: list[dict] = []
            deadline = self.t_source + LIMIT_S + 900
            if self.kind == "e2":
                self.loop_e2(seen_all, deadline)
            else:
                mode, outage = {"b1": ("clean_stop", 30), "b2": ("hard_kill", 30), "b3": ("hard_kill", 150)}[self.kind]
                fired = False
                while now() < deadline:
                    seen_all += self.observe()
                    s0 = self.session_start()
                    if not fired and s0 and now() >= s0 + 180:
                        self.broker_fault(mode, outage)
                        fired = True
                    if fired and self.finished(seen_all):
                        break
                    # give-up path only (normally the loop ends on the three final passes): source gone, 300 s since
                    # the broker came back, and at least 240 s past the end of the lecture (the B1 final passes came
                    # 21 s after this path fired, inside the 30 s settle time; B2 ran with that older rule)
                    if fired and self.source.poll() is not None and now() > (self.faults[-1].get("t_port_open") or 0) + 300                             and now() > self.t_source + LIMIT_S + 240:
                        break
                    time.sleep(0.2)
            self.ev("loop_end", finished=self.finished(seen_all))
            time.sleep(30)                                   # sink and indexer catch up
            self.observe()
            self.dump()
            subprocess.run([PY, "-m", "bench.verify_run", "--label", f"fault_{self.label}", "--db"], cwd=ROOT,
                           stdout=(self.out / "verify_run.txt").open("w", encoding="utf-8"),
                           stderr=subprocess.STDOUT)
        finally:
            (self.out / "faults.json").write_text(json.dumps(self.faults, indent=1), encoding="utf-8")
            if getattr(self, "source", None) and self.source.poll() is None:
                self.source.terminate()
            self.ev("stop_all")
            ps("stop_all.ps1")
            self.events.close()
            collect(self.out, getattr(self, "t0", now() - 3600))
            keep_awake(False)

    def loop_e2(self, seen_all: list[dict], deadline: float) -> None:
        plan = ["draft_inference", "draft_verification", "publication", "idle", "draft_inference", "pass_inference",
                "pass_verification", "draft_verification", "publication", "pass_inference"]
        armed_at = now()
        pending: list[tuple[float, str, dict]] = []        # (fire time, spec, trigger)
        last_kill = None
        while now() < deadline and not (self.finished(seen_all) and not pending):
            seen = self.observe()
            seen_all += seen
            if last_kill is not None:                       # re-arm after restart + rebuild
                rebuilt = [e for e in seen_all if e["kind"] == "log" and e.get("event") == "memory_rebuilt"
                           and e["ts"] / 1000 > last_kill]
                if rebuilt and armed_at == float("inf"):
                    armed_at = rebuilt[0]["ts"] / 1000 + 12
            nxt = plan[len(self.faults)] if len(self.faults) < len(plan) else None
            if nxt and not pending and now() >= armed_at and (last_kill is None or armed_at > last_kill):
                for e in seen:
                    trig = None
                    if nxt == "draft_inference" and e["kind"] == "window" and e.get("completes_block"):
                        trig = 0.4
                    elif nxt == "draft_verification" and e["kind"] == "raw" and e.get("stage") == "live":
                        trig = 0.1
                    elif nxt == "publication" and e["kind"] == "raw" and e.get("stage") == "verifier" \
                            and e.get("update") is not None:
                        trig = 0.0
                    elif nxt == "idle" and e["kind"] == "log" and e.get("event") == "update":
                        trig = 25.0
                    elif nxt == "pass_inference" and e["kind"] == "log" and (
                            (e.get("event") == "update" and e.get("update") == 3)
                            or (e.get("event") == "consolidated" and not e.get("final"))):
                        trig = 3.0 if e.get("event") == "update" else 58.0
                    elif nxt == "pass_verification" and e["kind"] == "raw" and e.get("stage") == "consolidation":
                        trig = 0.1
                    if trig is not None:
                        pending.append((now() + trig, nxt, e))
                        break
            if pending and now() >= pending[0][0]:
                _, spec, trig = pending.pop(0)
                self.kill_agent(spec, trig)
                last_kill = now()
                armed_at = float("inf")
            time.sleep(0.03)

    # ---------------------------------------------------------------- dumps (before the broker stops)
    def dump(self) -> None:
        topics = {}
        for topic in (TOPIC_NOTES, TOPIC_WINDOWS, TOPIC_TRANSCRIPTS):
            c = KafkaConsumer(bootstrap_servers=BOOT, group_id=None, enable_auto_commit=False,
                              isolation_level="read_committed", consumer_timeout_ms=5000)
            tps = [TopicPartition(topic, p) for p in sorted(c.partitions_for_topic(topic) or [])]
            c.assign(tps)
            c.seek_to_beginning(*tps)
            rows = []
            for r in c:
                try:
                    d = json.loads(r.value)
                except ValueError:
                    d = {}
                rows.append({"partition": r.partition, "offset": r.offset, "timestamp": r.timestamp,
                             "video_id": d.get("video_id"), "schema": d.get("schema"), "type": d.get("type"),
                             "update_index": d.get("update_index"), "pass_index": d.get("pass_index"),
                             "final": d.get("final"), "generator": d.get("generator"),
                             "window_start": d.get("window_start"), "window_starts": d.get("window_starts"),
                             "chunk_id": d.get("chunk_id"), "chunk_ids": d.get("chunk_ids"),
                             "media_start": d.get("media_start"), "media_end": d.get("media_end")})
            ends = c.end_offsets(tps)
            c.close()
            topics[topic] = {"records": rows, "end_offsets": {f"{tp.topic}:{tp.partition}": o for tp, o in ends.items()}}
        (self.out / "topics.json").write_text(json.dumps(topics), encoding="utf-8")
        groups = self.groups()
        (self.out / "offsets.json").write_text(json.dumps({g: committed(self.admin, g) for g in groups}, indent=1),
                                               encoding="utf-8")


def collect(out: Path, since: float) -> None:
    """After the trial (pipeline stopped): lecture state files, the database and the log lines of this trial."""
    import shutil
    (out / "lectures").mkdir(exist_ok=True)
    for f in (ROOT / "run" / "lectures").glob("*.json"):
        shutil.copy2(f, out / "lectures" / f.name)
    for f in (ROOT / "data").glob("edustream.db*"):
        shutil.copy2(f, out / f.name)
    (out / "logs").mkdir(exist_ok=True)
    for f in LOGS.glob("*.log"):
        if f.name.startswith(("live_series", "source-console", "launcher", "replay")):
            continue
        keep = []
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                if json.loads(line).get("ts", 0) / 1000 >= since:
                    keep.append(line)
            except ValueError:
                if f.name.startswith("broker"):
                    keep.append(line)
        if keep:
            (out / "logs" / f.name).write_text("\n".join(keep) + "\n", encoding="utf-8")
    # server.log rolls every hour (server.log.YYYY-MM-DD-HH): include the rolled files written during the trial
    kdir = Path(os.environ.get("KAFKA_HOME", r"C:\kafka_2.13-4.3.1")) / "logs"
    files = sorted((f for f in kdir.glob("server.log.*") if f.stat().st_mtime >= since - 3600),
                   key=lambda f: f.stat().st_mtime)
    files += [kdir / "server.log"] if (kdir / "server.log").exists() else []
    lines = [x for f in files for x in f.read_text(encoding="utf-8", errors="replace").splitlines()]
    (out / "logs" / "kafka_server.log").write_text("\n".join(lines[-40000:]) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["e2", "b1", "b2", "b3", "collect"])
    ap.add_argument("--label", required=True)
    ap.add_argument("--since", type=float, default=None, help="collect: epoch seconds of the trial start")
    a = ap.parse_args()
    if a.kind == "collect":
        collect(HERE / "results" / "faults" / a.label, a.since)
        return
    Trial(a.kind, a.label).run()


if __name__ == "__main__":
    main()
