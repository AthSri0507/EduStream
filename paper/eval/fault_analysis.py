"""Analysis of the fault trials (E2: note-agent kills, models on; E3: broker stop/kill, models off). No model calls.

Reads results/faults/<label>/ as written by fault_harness.py (events.jsonl, faults.json, topics.json, offsets.json,
verify_run.txt, lectures/, logs/) and writes results/faults/<label>/analysis.json plus a combined
results/fault_analysis.json. Only observed records are used; where a classification is inferred (the stage of a
killed note agent), the evidence and any ambiguity are stated with it.

    .venv\\Scripts\\python paper\\eval\\fault_analysis.py b1_clean_stop b2_hard_kill_30s b3_hard_kill_150s e2_note_agent_kills
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAULTS = HERE / "results" / "faults"
UPDATE_CHUNKS, CHUNK_S = 9, 10.0


def jl(p: Path) -> list[dict]:
    out = []
    if p.exists():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def sec(ts) -> float | None:
    if ts is None:
        return None
    return ts / 1000 if ts > 1e11 else float(ts)


class TrialData:
    def __init__(self, label: str):
        self.label, self.dir = label, FAULTS / label
        self.events = jl(self.dir / "events.jsonl")
        self.faults = json.loads((self.dir / "faults.json").read_text(encoding="utf-8"))
        self.topics = json.loads((self.dir / "topics.json").read_text(encoding="utf-8"))
        self.offsets = json.loads((self.dir / "offsets.json").read_text(encoding="utf-8"))
        self.verify = (self.dir / "verify_run.txt").read_text(encoding="utf-8", errors="replace")
        self.lectures = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (self.dir / "lectures").glob("*.json")}
        self.logs = {p.stem: jl(p) for p in (self.dir / "logs").glob("*.log") if p.stem != "kafka_server"}
        ks = self.dir / "logs" / "kafka_server.log"
        self.kafka = ks.read_text(encoding="utf-8", errors="replace").splitlines() if ks.exists() else []
        self.t_source = next((e["t"] for e in self.events if e["kind"] == "source_started"), None)
        s0 = {v["session_start"] for v in self.lectures.values()}
        self.session_start = min(s0) / 1000 if s0 else None
        # raw replies: deduplicate (observe() re-reads tails; each line appears once per read)
        seen, self.raw = set(), []
        for e in self.events:
            if e["kind"] == "raw":
                key = (e["video"], e.get("stage"), e.get("update"), e.get("pass_end"), e.get("ts"))
                if key not in seen:
                    seen.add(key)
                    self.raw.append(e)
        seen, self.log_events = set(), []
        for e in self.events:
            if e["kind"] == "log":
                key = (e.get("event"), e.get("ts"), e.get("video_id"), e.get("update"), e.get("pass_index"))
                if key not in seen:
                    seen.add(key)
                    self.log_events.append(e)
        seen, self.windows = set(), []
        for e in self.events:
            if e["kind"] == "window":
                key = (e["partition"], e["offset"])
                if key not in seen:
                    seen.add(key)
                    self.windows.append(e)

    # --------------------------------------------------------------- verify_run
    def verify_summary(self) -> dict:
        lines = [x for x in self.verify.splitlines() if x.startswith("[")]
        fails = [x for x in lines if not x.startswith("[PASS]")]
        m = re.search(r"(\d+)/(\d+) checks passed", self.verify)
        return {"passed": int(m.group(1)) if m else None, "checks": int(m.group(2)) if m else None,
                "not_passed": fails}

    # --------------------------------------------------------------- records
    def notebook(self) -> list[dict]:
        return sorted(self.topics["final_notes"]["records"], key=lambda r: (r["partition"], r["offset"]))

    def duplicates(self) -> dict:
        nb = self.notebook()
        upd = Counter((r["video_id"], r["update_index"]) for r in nb if r["update_index"] is not None)
        pas = Counter((r["video_id"], r["pass_index"]) for r in nb if r["pass_index"] is not None)
        tr = Counter((r["video_id"], r["chunk_id"], r["type"]) for r in self.topics["transcriptions"]["records"])
        win = Counter((r["video_id"], r["window_start"]) for r in self.topics["window_summaries"]["records"])
        return {"notebook_update_records_more_than_once": {f"{v}:u{u}": n for (v, u), n in upd.items() if n > 1},
                "notebook_pass_records_more_than_once": {f"{v}:p{p}": n for (v, p), n in pas.items() if n > 1},
                "transcription_records_more_than_once": {f"{v}:c{c}:{t}": n for (v, c, t), n in tr.items() if n > 1},
                "window_records_more_than_once": {f"{v}:{w}": n for (v, w), n in win.items() if n > 1},
                "counts": {"notebook": len(nb), "transcriptions": len(self.topics["transcriptions"]["records"]),
                           "windows": len(self.topics["window_summaries"]["records"])}}

    def ordering(self) -> dict:
        """Per lecture, in offset order: update indices increasing, pass indices increasing, and every pass after
        the draft updates it covers (draft media_end <= pass media_end)."""
        out = {}
        by_video = defaultdict(list)
        for r in self.notebook():
            by_video[r["video_id"]].append(r)
        for v, rs in by_video.items():
            ups = [r["update_index"] for r in rs if r["update_index"] is not None]
            ps = [r["pass_index"] for r in rs if r["pass_index"] is not None]
            late = []
            for i, r in enumerate(rs):
                if r["pass_index"] is None:
                    continue
                for q in rs[i + 1:]:
                    if q["update_index"] is not None and q["media_end"] is not None and r["media_end"] is not None \
                            and q["media_end"] <= r["media_end"]:
                        late.append((q["update_index"], r["pass_index"]))
            out[v] = {"updates_in_offset_order": ups, "updates_increasing": ups == sorted(ups),
                      "passes_in_offset_order": ps, "passes_increasing": ps == sorted(ps),
                      "draft_after_the_pass_covering_it": late}
        return out

    def offsets_final(self) -> dict:
        """Committed offsets at the end against end offsets, for the topics dumped."""
        ends = {}
        for t in self.topics.values():
            ends.update(t["end_offsets"])
        out = {}
        for g, offs in self.offsets.items():
            if "error" in offs:
                out[g] = offs
                continue
            gaps = {tp: (o, ends[tp]) for tp, o in offs.items() if tp in ends and o != ends[tp]}
            out[g] = {"partitions_compared": sum(tp in ends for tp in offs), "committed_not_at_end": gaps}
        return out

    def component_events(self) -> dict:
        out = {}
        for name, rows in self.logs.items():
            c = Counter(r.get("event") for r in rows)
            levels = Counter(r.get("level") for r in rows)
            mark = ("loading_model",) if c.get("loading_model") else ("started", "starting", "lecture_ready")
            starts = [round(sec(r["ts"]), 3) for r in rows if r.get("event") in mark]   # one per process
            bad = [{"t": round(sec(r["ts"]), 3), "event": r.get("event"), "level": r.get("level"),
                    **{k: r.get(k) for k in ("error", "reason", "topic", "chunk_id", "video_id") if r.get(k) is not None}}
                   for r in rows if r.get("level") in ("warn", "warning", "error")]
            out[name] = {"events": dict(c), "levels": dict(levels), "process_starts": starts,
                         "warnings_errors": bad[:40], "warnings_errors_total": len(bad)}
        return out

    def chunk_delays(self) -> list[dict]:
        """Transcription record time minus the time the chunk was due to be sent (session start + (id+1) x 10 s)."""
        rows = []
        for r in self.topics["transcriptions"]["records"]:
            if r["type"] != "chunk" or r["chunk_id"] is None:
                continue
            lec = next((x for x in self.lectures.values() if x["video_id"] == r["video_id"]), None)
            if not lec:
                continue
            due = lec["session_start"] / 1000 + (r["chunk_id"] + 1) * lec["chunk_wall_ms"] / 1000
            rows.append({"video": r["video_id"], "chunk": r["chunk_id"], "due": due, "t": r["timestamp"] / 1000,
                         "delay_s": round(r["timestamp"] / 1000 - due, 2)})
        return rows


# ------------------------------------------------------------------------------------------------- E3
def kafka_ts(line: str) -> float | None:
    import datetime as dt
    m = re.match(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3})\]", line)
    if not m:
        return None
    t = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")       # local time of this machine (IST)
    return t.timestamp() + int(m.group(2)) / 1000


def broker_analysis(d: TrialData) -> dict:
    f = d.faults[0]
    t0 = f["t_fault"]
    lines = [(kafka_ts(x), x) for x in d.kafka]
    lines = [(t, x) for t, x in lines if t is not None and t >= t0 - 5]
    pick = lambda pat, after=t0 - 5: next(((round(t - t0, 2), x[:200]) for t, x in lines if t >= after and re.search(pat, x)), None)
    restart = f.get("t_restart_cmd") or t0
    shutdown = {"controlled_shutdown_logged": pick(r"Beginning controlled shutdown"),
                "shutdown_completed_logged": pick(r"shut down completed|shutdown completed", t0 - 5)}
    start = {"jvm_start_logged": pick(r"Registered kafka:type=kafka.Log4jController|Starting \(|starting", restart - 1),
             "recovery_state": pick(r"Transitioning from STARTING to RECOVERY", restart - 1),
             "running_state": pick(r"Transitioning from RECOVERY to RUNNING", restart - 1),
             "server_started": pick(r"Kafka Server started|BrokerServer id=\d+\] Transition from STARTING to STARTED", restart - 1)}
    # "Skipping recovery of N logs ... since clean shutdown file was found" vs "Recovering N logs ... since no clean
    # shutdown file"; loading producer state happens at every start and is not counted as recovery
    recovery_lines = [x[:200] for t, x in lines if t >= restart - 1 and re.search(
        r"clean shutdown file|Recovering unflushed segment [0-9]+\. [1-9]|recovered [1-9]|[Cc]orrupt|truncat", x)]
    delays = d.chunk_delays()
    # steady state before the fault: chunks 3.. (the first three include Whisper warm-up), due before the fault
    pre = sorted(r["delay_s"] for r in delays if r["due"] < t0 - 1 and r["chunk"] >= 3)
    during = [r for r in delays if r["due"] >= t0 - 1]
    base = pre[-1] if pre else None
    port_open = f.get("t_port_open")
    elevated = [r for r in during if base is not None and r["delay_s"] > base + 5]
    cleared = min((r["due"] for r in during if elevated and r["due"] > max(e["due"] for e in elevated)), default=None)
    first_after = lambda recs, key: min((r[key] / 1000 for r in recs if r[key] / 1000 >= (port_open or t0)), default=None)
    nb = d.notebook()
    wins = d.topics["window_summaries"]["records"]
    tr = d.topics["transcriptions"]["records"]
    return {
        "fault": f["spec"], "t_fault_after_session_start_s": round(t0 - d.session_start, 1) if d.session_start else None,
        "broker": {
            "stop_signal_to_port_closed_s": round(f["t_port_closed"] - t0, 2) if f.get("t_port_closed") else None,
            "jvm_exit_s": round(f["t_java_exited"] - t0, 2) if f.get("t_java_exited") else None,
            "restart_command_s": round(restart - t0, 2),
            "port_open_s": round(port_open - t0, 2) if port_open else None,
            "restart_command_to_port_open_s": round(port_open - restart, 2) if port_open else None,
            "shutdown_log": shutdown, "startup_log": start,
            "log_recovery_lines_after_restart": recovery_lines[:30], "log_recovery_lines_total": len(recovery_lines)},
        "application": {
            "lectures": {v: {"status": x["status"], "last_chunk_sent": x["last_chunk_sent"], "chunks": x["chunks"]}
                         for v, x in d.lectures.items()},
            "components": d.component_events(),
            "chunk_delay_before_fault_steady_median_s": pre[len(pre) // 2] if pre else None,
            "chunk_delay_before_fault_steady_max_s": base,
            "backlog_cleared_after_fault_s (first chunk back within pre-fault max + 5 s)":
                round(cleared - t0, 1) if cleared else None,
            "backlog_cleared_after_port_open_s": round(cleared - port_open, 1) if cleared and port_open else None,
            "chunk_delay_after_fault_max_s": max((r["delay_s"] for r in during), default=None),
            "per_lecture": per_lecture_backlog(delays, t0, port_open, base),
            "chunks_delayed_more_than_5s_over_pre_fault_max": len(elevated),
            "last_elevated_chunk_due_after_fault_s": round(max(r["due"] for r in elevated) - t0, 1) if elevated else None,
            "first_transcription_after_port_open_s": round(first_after(tr, "timestamp") - port_open, 2)
            if port_open and first_after(tr, "timestamp") else None,
            "first_notebook_record_after_port_open_s": round(first_after(nb, "timestamp") - port_open, 2)
            if port_open and first_after(nb, "timestamp") else None,
            "windows_observed_by_harness": len(d.windows)},
        "records": {"accounting": accounting(d), "duplicates": d.duplicates(), "ordering": d.ordering(),
                    "offsets_at_end": d.offsets_final(), "verify_run": d.verify_summary()},
    }


def per_lecture_backlog(delays: list[dict], t0: float, port_open: float | None, base: float | None) -> dict:
    out = {}
    for v in sorted({r["video"] for r in delays}):
        rs = sorted((r for r in delays if r["video"] == v), key=lambda r: r["due"])
        dur = [r for r in rs if r["due"] >= t0 - 1]
        el = [r for r in dur if base is not None and r["delay_s"] > base + 5]
        nxt = [r for r in dur if el and r["due"] > el[-1]["due"]]
        out[v] = {"max_delay_s": max((r["delay_s"] for r in dur), default=None), "chunks_elevated": len(el),
                  "cleared_after_fault_s": round(nxt[0]["due"] - t0, 1) if nxt else (None if el else 0.0),
                  "cleared_after_port_open_s": round(nxt[0]["due"] - port_open, 1) if nxt and port_open else None}
    return out


def classify_broker(a: dict) -> dict:
    """The four outcome classes of the plan, from observed evidence only."""
    comps = a["application"]["components"]
    produce_failed = {n: c["events"].get("produce_failed_exiting", 0) + c["events"].get("produce_failed", 0)
                      for n, c in comps.items()}
    restarts = {n: max(0, len(c["process_starts"]) - 1) for n, c in comps.items()}
    aborted = [v for v, x in a["application"]["lectures"].items() if x["status"] != "flushed"]
    acc = a["records"]["accounting"]
    lost = {v: x["acknowledged_not_transcribed"] for v, x in acc.items() if x["acknowledged_not_transcribed"]}
    return {"temporary_interruption": {"max_chunk_delay_s": a["application"]["chunk_delay_after_fault_max_s"]},
            "producer_timeout": {n: k for n, k in produce_failed.items() if k},
            "application_termination": {"component_restarts": {n: k for n, k in restarts.items() if k},
                                        "lectures_not_flushed (source aborted)": aborted},
            "record_loss (acknowledged by the broker, missing downstream)": lost or "none",
            "not_sent (source stopped before sending)": {v: x["not_sent"] for v, x in acc.items() if x["not_sent"]},
            "transcribed_but_never_windowed (window left open, no flush)":
                {v: x["transcribed_not_in_emitted_window"] for v, x in acc.items() if x["transcribed_not_in_emitted_window"]}}


def accounting(d: TrialData) -> dict:
    """Per lecture: chunks acknowledged by the broker (lecture state last_chunk_sent), transcribed, windowed."""
    out = {}
    tr = d.topics["transcriptions"]["records"]
    wi = d.topics["window_summaries"]["records"]
    for x in d.lectures.values():
        v = x["video_id"]
        acked = set(range(x["last_chunk_sent"] + 1))
        got = {r["chunk_id"] for r in tr if r["video_id"] == v and r["type"] == "chunk"}
        win = {c for r in wi if r["video_id"] == v for c in (r["chunk_ids"] or [])}
        out[v] = {"status": x["status"], "chunks_planned": x["chunks"], "acknowledged": len(acked),
                  "transcribed": len(got), "acknowledged_not_transcribed": sorted(acked - got),
                  "not_sent": x["chunks"] - len(acked),
                  "transcribed_not_in_emitted_window": sorted(got - win), "flush_record": any(
                      r["video_id"] == v and r["type"] != "chunk" for r in tr)}
    return out


# ------------------------------------------------------------------------------------------------- E2
def e2_analysis(d: TrialData) -> dict:
    nb = d.notebook()
    windows = sorted(d.windows, key=lambda e: e["t"])
    upd_log = [e for e in d.log_events if e.get("event") == "update"]
    con_log = [e for e in d.log_events if e.get("event") == "consolidated"]
    starts = sorted(sec(e["ts"]) for e in d.log_events if e.get("event") == "started")
    rebuilt = sorted((sec(e["ts"]), e.get("records"), e.get("partitions")) for e in d.log_events
                     if e.get("event") == "memory_rebuilt")
    raw = d.raw
    kills = []
    t_kills = [f["t_kill"] for f in d.faults]
    for i, f in enumerate(d.faults):
        tk = f["t_kill"]
        t_next = t_kills[i + 1] if i + 1 < len(t_kills) else float("inf")
        open_units, evidence = [], []
        for v in sorted({w["video"] for w in windows}):
            vw = [w for w in windows if w["video"] == v and w["t"] <= tk and w.get("completes_block")]
            for w in vw:
                u = max(w["chunk_ids"]) // UPDATE_CHUNKS
                logged = any(e["video_id"] == v and e.get("update") == u and sec(e["ts"]) <= tk for e in upd_log)
                if logged:
                    continue
                r_live = [r for r in raw if r["video"] == v and r["stage"] == "live" and r["update"] == u and r["ts"] <= tk]
                r_ver = [r for r in raw if r["video"] == v and r["stage"] == "verifier" and r["update"] == u and r["ts"] <= tk]
                recs = [r for r in nb if r["video_id"] == v and r["update_index"] == u and r["timestamp"] / 1000 <= tk + 0.5]
                committed = f.get("committed_after_kill", {}).get(f"window_summaries:{w['partition']}")
                if recs and isinstance(committed, int) and committed > w["offset"]:
                    st = "after commit, before the update log line"
                elif recs:
                    st = "after publication, before the offset commit"
                elif r_ver:
                    st = "publication (verdicts logged, no record in the notebook)"
                elif r_live:
                    st = "verification (draft reply logged, no verdicts)"
                else:
                    st = "inference (block complete, no draft reply logged)"
                open_units.append({"unit": f"{v}:u{u}", "stage": st, "window_arrived_s_before": round(tk - w["t"], 2)})
        # pass in flight: a consolidation or pass-verifier reply exists before the kill for a pass not yet published
        for v in sorted({w["video"] for w in windows}):
            r_con = [r for r in raw if r["video"] == v and r["stage"] == "consolidation" and r["ts"] <= tk]
            for r in r_con:
                pe = r.get("pass_end")
                published = any(n["video_id"] == v and n["pass_index"] is not None and n["timestamp"] / 1000 <= tk + 0.5
                                and n["media_end"] is not None and pe is not None and abs(n["media_end"] - pe) < 1e-6
                                for n in nb)
                if not published and r["ts"] > tk - 120:
                    vers = [q for q in raw if q["video"] == v and q["stage"] == "verifier" and q.get("pass_end") == pe and q["ts"] <= tk]
                    open_units.append({"unit": f"{v}:pass_end={pe}",
                                       "stage": "pass publication (verdicts logged)" if vers else "pass verification (reply logged, no verdicts)",
                                       "reply_logged_s_before": round(tk - r["ts"], 2)})
        restart = next((t for t in starts if t > tk), None)
        rb = next((x for x in rebuilt if x[0] > tk), None)
        records_before = sum(1 for r in nb if r["timestamp"] / 1000 <= tk + 0.5)
        records_at_rebuild = sum(1 for r in nb if rb and r["timestamp"] / 1000 <= rb[0])
        # repeated model calls: same unit and stage answered both before and after the kill (or twice after)
        redo = []
        for r in raw:
            if tk < r["ts"] < t_next and (restart is None or r["ts"] - (r.get("wall_s") or 0) >= restart):
                same = [q for q in raw if q["video"] == r["video"] and q["stage"] == r["stage"]
                        and q.get("update") == r.get("update") and q.get("pass_end") == r.get("pass_end") and q["ts"] < r["ts"]]
                if same and not any(x["unit"] == f"{r['video']}:u{r.get('update')}:{r['stage']}" for x in redo):
                    redo.append({"unit": f"{r['video']}:u{r.get('update')}:{r['stage']}", "pass_end": r.get("pass_end")})
        kills.append({"n": f["n"], "planned_stage": f["spec"], "trigger": f["trigger"],
                      "t_kill_after_source_start_s": round(tk - d.t_source, 1) if d.t_source else None,
                      "in_flight_at_kill (from evidence)": open_units or [{"stage": "idle (no open draft unit, no "
                                                                                    "unpublished pass reply)"}],
                      "ambiguous": len(open_units) > 1,
                      "caveat": "a call in flight (or waiting for the local token budget) is not in the raw log, so "
                                "'idle' means only: no open draft unit and no unpublished pass reply",
                      "restart_after_s": round(restart - tk, 2) if restart else None,
                      "memory_rebuilt": {"after_s": round(rb[0] - tk, 2), "records": rb[1],
                                         "notebook_records_at_rebuild_time": records_at_rebuild,
                                         "notebook_records_before_kill": records_before} if rb else None,
                      "committed_after_kill": f.get("committed_after_kill"),
                      "model_calls_repeated_after_restart": redo})
    calls = Counter((r["video"], r["stage"], r.get("update"), r.get("pass_end")) for r in raw)
    return {"kills": kills,
            "process_starts": len(starts),
            "model_calls": {"total": len(raw), "by_stage": dict(Counter(r["stage"] for r in raw)),
                            "units_called_more_than_once": {f"{v}:{s}:u{u}:pe{p}": n for (v, s, u, p), n in calls.items() if n > 1},
                            "failed_calls": sum(1 for r in raw if not r.get("ok"))},
            "generators": {"updates": dict(Counter(e.get("generator") for e in upd_log)),
                           "passes": dict(Counter(e.get("generator") for e in con_log))},
            "records": {"duplicates": d.duplicates(), "ordering": d.ordering(), "offsets_at_end": d.offsets_final(),
                        "verify_run": d.verify_summary()},
            "components": {k: v for k, v in d.component_events().items() if k == "note-agent"}}


def main() -> None:
    labels = sys.argv[1:] or sorted(p.name for p in FAULTS.iterdir() if p.is_dir() and "VOID" not in p.name)
    combined = {}
    for label in labels:
        if not (FAULTS / label / "faults.json").exists():
            print(f"{label}: no faults.json, skipped")
            continue
        d = TrialData(label)
        if label.startswith("e2"):
            a = e2_analysis(d)
        else:
            a = broker_analysis(d)
            a["classification"] = classify_broker(a)
        (FAULTS / label / "analysis.json").write_text(json.dumps(a, indent=1, default=str), encoding="utf-8")
        combined[label] = a
        print(f"== {label}")
        print(json.dumps({k: v for k, v in a.items() if k not in ("records",)}, indent=1, default=str)[:6000])
        print("verify_run:", a["records"]["verify_run"])
    (HERE / "results" / "fault_analysis.json").write_text(json.dumps(combined, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
