"""Agent performance evaluation for the agent report (analysis/agent_report/).

Six agents, one test metric each (plus supporting measures), with a target fixed before reading the result:

  A1 Transcription agent (Whisper workers)   WER, re-scored here from the stored Whisper outputs (no new decoding)
  A2 Note Agent (drafts)                     unsupported-statement rate (frozen live series) + timeliness and
                                             unsaid values measured here on the 10 Dec run
  A3 Consolidation agent (topics)            unsupported-statement rate (frozen) + pass delay, LLM share (10 Dec)
  A4 Verifier agent (critic)                 recall / precision / F1 of UNSUPPORTED against the primary judge (frozen)
  A5 Lecture Assistant (retrieval tool)      Recall@5 and MRR@5, re-run here (bench/retrieval_eval.py, no LLM)
  A6 Board reader (vision)                   number recall and invented numbers (R3, 13 Dec) + live read time

"Frozen" numbers come from paper/eval/results (the five-lecture evaluation, Nov 2026): they need LLM judges and
Groq quota, so they are read, never recomputed or modified. Nothing here calls Groq.

    .venv\\Scripts\\python analysis\\agent_report\\evaluate.py      -> analysis/agent_report/metrics.json
    .venv\\Scripts\\python analysis\\agent_report\\evaluate.py board        (only A6's numbers, the rest stays)
"""

from __future__ import annotations

import json
import math
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "analysis"))

RUN = "hypothesis_board_1210"          # the 10 Dec end-to-end run with the board (docs/BOARD_DESIGN.md §11)
PRE = ROOT / "paper" / "eval" / "results"


def pct(values, q):
    v = sorted(values)
    return v[min(len(v) - 1, max(0, math.ceil(q * len(v)) - 1))]


def f1(p, r):
    return round(2 * p * r / (p + r), 3) if p + r else 0.0


# ----------------------------------------------------------------------------------------------- A1
def transcription() -> dict:
    """Pooled WER over L2-L5 (MIT captions as reference), 10 s chunks, default vs deployed retry."""
    import jiwer
    from bench import whisper_bench as wb
    from dataset_eda import parse_srt

    out = {}
    for label, model in (("default decoding", "base.en"), ("deployed: re-decode with repetition penalty", "base.en-reppen")):
        errors = ref_total = 0
        per = {}
        for item_id, item in wb.manifest().items():
            path = wb.OUT / f"chunks_{model}_{item_id}_10s.jsonl"
            if not path.exists():
                continue
            cues = parse_srt(wb.DATA / item["transcript_file"])
            notice_end = max((c.end for c in cues if c.boilerplate), default=0.0)
            cut = math.ceil(notice_end / 10) * 10
            ref = [w for c in cues if not c.boilerplate and c.start >= cut for w in wb.normalise(c.text)]
            chunks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            hyp = [w for c in chunks if c["start_time"] >= cut for w in wb.normalise(c["text"])]
            m = jiwer.process_words(" ".join(ref), " ".join(hyp))
            e = m.substitutions + m.deletions + m.insertions
            errors += e
            ref_total += len(ref)
            per[item_id] = round(e / len(ref), 4)
        out[label] = {"wer": round(errors / ref_total, 4), "ref_words": ref_total, "per_lecture": per}

    from storage.db import connect_readonly
    c = connect_readonly()
    rows = c.execute("SELECT proc_ms, transcribed_ts - event_ts - (end_time - start_time) * 1000, retried "
                     "FROM chunks WHERE video_id = ?", (RUN,)).fetchall()
    proc = [r[0] for r in rows]
    lag = [r[1] / 1000 for r in rows]
    return {"wer": out, "run_10dec": {"chunks": len(rows), "proc_s_median": round(statistics.median(proc) / 1000, 2),
                                      "proc_s_p95": round(pct(proc, 0.95) / 1000, 2),
                                      "end_of_chunk_to_transcript_s_median": round(statistics.median(lag), 2),
                                      "end_of_chunk_to_transcript_s_p95": round(pct(lag, 0.95), 2),
                                      "retried": sum(1 for r in rows if r[2])}}


# ----------------------------------------------------------------------------------------------- A2, A3
def note_agents() -> dict:
    from agents.text import numbers_in
    from storage.db import connect_readonly
    c = connect_readonly()
    start = c.execute("SELECT session_start FROM lectures WHERE video_id = ?", (RUN,)).fetchone()[0]

    ups = c.execute("SELECT media_end, generator, quality_flags, created_ts FROM live_updates WHERE video_id = ?",
                    (RUN,)).fetchall()
    delay = [(r[3] - (start + r[0] * 1000)) / 1000 for r in ups]
    passes = c.execute("SELECT media_end, generator, created_ts FROM passes WHERE video_id = ?", (RUN,)).fetchall()
    pdelay = [(r[2] - (start + r[0] * 1000)) / 1000 for r in passes]

    # Unsaid values in the stored notes: every data number of an element must occur in what was said or written
    # within +-450 s (the evaluation window of paper/eval/faithfulness.py), board text included.
    chunks = c.execute("SELECT start_time, end_time, text FROM chunks WHERE video_id = ?", (RUN,)).fetchall()
    board = c.execute("SELECT t, text FROM board WHERE video_id = ? AND text IS NOT NULL", (RUN,)).fetchall()
    elems = c.execute("SELECT kind, t, text, body FROM elements WHERE video_id = ?", (RUN,)).fetchall()
    with_values = unsaid = from_board = 0
    unsaid_examples = []
    for kind, t, text, body in elems:
        said = json.loads(body).get("said", "") if body else ""
        if said.startswith("(written on the board)"):
            from_board += 1
        nums = numbers_in(text or "")
        if not nums:
            continue
        with_values += 1
        near = " ".join(x for a, b, x in chunks if b > t - 450 and a < t + 450)
        near += " " + " ".join(x for bt, x in board if abs(bt - t) <= 450)
        missing = nums - numbers_in(near)
        if missing:
            unsaid += 1
            unsaid_examples.append({"t": t, "missing": sorted(missing), "text": (text or "")[:160]})

    frozen = json.loads((PRE / "verifier_live_context_e1.json").read_text(encoding="utf-8"))
    return {
        "note_agent": {
            "frozen_live_series": {"source": "Agentic AI report Table 5.6 (live series L1-L5, primary judge)",
                                   "unsupported_proposed_pct": 9.8, "n_proposed": 570,
                                   "unsupported_stored_pct": 3.7, "n_stored": 406,
                                   "unsaid_value_proposed_pct": 1.6, "unsaid_value_stored_pct": 0.0,
                                   "unsaid_source": "Agentic AI report Table 5.5 (offline replays, 5 lectures)"},
            "run_10dec": {"updates": len(ups), "llm": sum(1 for r in ups if r[1] == "llm"),
                          "fallback": sum(1 for r in ups if r[1] != "llm"),
                          "board_late": sum(1 for r in ups if "board_late" in (r[2] or "")),
                          "delay_s_median": round(statistics.median(delay), 1),
                          "delay_s_p95": round(pct(delay, 0.95), 1), "delay_s_max": round(max(delay), 1)},
        },
        "consolidation": {
            "frozen_live_series": {"unsupported_proposed_pct": 5.3, "n_proposed": 300,
                                   "unsupported_stored_pct": 1.4, "n_stored": 367,
                                   "unsaid_value_proposed_pct": 3.9, "unsaid_value_stored_pct": 0.0,
                                   "delay_s_median_L1": 72, "delay_s_p95_L1": 80},
            "run_10dec": {"passes": len(passes), "llm": sum(1 for r in passes if r[1] == "llm"),
                          "fallback_passes": [(r[0]) for r in passes if r[1] != "llm"],
                          "delay_s_median": round(statistics.median(pdelay), 1),
                          "delay_s_max": round(max(pdelay), 1),
                          "stored_elements": len(elems), "elements_with_values": with_values,
                          "elements_with_unsaid_value": unsaid, "unsaid_examples": unsaid_examples[:5],
                          "elements_grounded_on_board": from_board},
            "removal_reasons_live_series": frozen["removal_reasons"],
        },
    }


# ----------------------------------------------------------------------------------------------- A4
def verifier() -> dict:
    d = json.loads((PRE / "verifier_live_context_e1.json").read_text(encoding="utf-8"))["all"]
    pick = {"Verifier alone (gpt-oss-20b)": "verifier alone, live context (OBSERVED verdicts)",
            "Verifier + value rule": "verifier + value rule (verdicts observed, value rule recomputed)",
            "Full check as deployed": "full check as run: verifier + value + other rules (OBSERVED)",
            "Lexical rule instead of verifier (baseline)": "full check with the lexical rule in place of the verifier (COUNTERFACTUAL)"}
    rules = {}
    for name, key in pick.items():
        r = d["rules"][key]
        rules[name] = {"precision": r["precision"], "recall": r["recall"], "f1": f1(r["precision"], r["recall"]),
                       "rejected": r["rejected"], "rejected_but_supported": r["supported"],
                       "unsupported_retained_pct": r["unsupported_retained_pct"]}
    return {"source": "paper/eval/results/verifier_live_context_e1.json (live series, 870 statements, "
                      "reference = primary LLM judge qwen3.8-27b)",
            "statements": d["statements"], "unsupported_by_judge": d["unsupported"], "rules": rules,
            "agreement": {"source": "Agentic AI report §5.5",
                          "judge_vs_judge_kappa": 0.40, "judge_vs_judge_agreement_pct": 82,
                          "judges_vs_humans_kappa": [0.23, 0.26], "human_statements": 80},
            "latency_s_median": [0.69, 0.75]}


# ----------------------------------------------------------------------------------------------- A5
def assistant() -> dict:
    res = ROOT / "bench" / "results"
    saved = {p: p.read_bytes() for p in (res / "retrieval_eval.json", res / "retrieval_eval.md") if p.exists()}
    try:
        subprocess.run([sys.executable, str(ROOT / "bench" / "retrieval_eval.py")], cwd=ROOT, check=True,
                       capture_output=True, text=True, timeout=900)
        fresh = json.loads((res / "retrieval_eval.json").read_text(encoding="utf-8"))
        shutil.copy(res / "retrieval_eval.json", HERE / "retrieval_eval_rerun.json")
    finally:
        for p, b in saved.items():          # leave the stored benchmark results exactly as they were
            p.write_bytes(b)
    return {"source": "bench/retrieval_eval.py re-run on 10 Dec (30 hand-written questions, L2 and L4)",
            "result": fresh}


# ----------------------------------------------------------------------------------------------- A6
def board_reader() -> dict:
    r2 = json.loads((ROOT / "data" / "frames" / "k1_0208" / "r2.json").read_text(encoding="utf-8"))
    k1 = json.loads((ROOT / "data" / "frames" / "k1_0208" / "k1.json").read_text(encoding="utf-8"))
    from storage.db import connect_readonly
    c = connect_readonly()
    reads = [r[0] / 1000 for r in c.execute("SELECT read_ms FROM board WHERE video_id = ? AND reason IS NULL "
                                            "AND read_ms IS NOT NULL", (RUN,))]
    reasons = dict(c.execute("SELECT COALESCE(reason, 'read'), COUNT(*) FROM board WHERE video_id = ? GROUP BY 1",
                             (RUN,)).fetchall())
    keyframes = c.execute("SELECT COUNT(*) FROM frames WHERE video_id = ? AND state = 'keyframe'", (RUN,)).fetchone()[0]
    finals = c.execute("SELECT COUNT(*) FROM board WHERE video_id = ? AND final = 1", (RUN,)).fetchone()[0]
    models = {m: {k: v[k] for k in ("number_recall", "numbers", "invented_numbers", "word_recall", "median_s",
                                    "peak_gpu_mib", "not_board")} for m, v in r2["models"].items()}
    return {"r2": {"source": "data/frames/k1_0208/r2.json (6 pages, 100 written numbers)",
                   "reference_made_by": r2["reference_made_by"], "models": models},
            "k1": {k: k1.get(k) for k in ("samples", "keyframes", "forced", "finals") if k in k1},
            "run_10dec": {"read_s_median": round(statistics.median(reads), 1), "read_s_p95": round(pct(reads, 0.95), 1),
                          "read_s_max": round(max(reads), 1), "reasons": reasons, "keyframes": keyframes,
                          "final_pictures": finals},
            **second_round()}


def second_round() -> dict:
    """13 Dec: test R3 (bench/board_r3.py) and the whole lecture run again with the new reader."""
    import sqlite3
    from bench import board_r3
    wanted = {("qwen2.5vl:3b", "whole"): "qwen2.5vl:3b", ("glm-ocr:latest", "examples"): "glm-ocr",
              ("qwen3-vl:4b-instruct", "examples"): "qwen3-vl:4b, first prompt",
              ("qwen3-vl:4b-instruct", "deployed"): "qwen3-vl:4b"}
    r3 = {wanted[(r["model"], r["way"])]: {k: r[k] for k in ("heldout", "slides", "none")}
          for r in board_r3.table() if (r["model"], r["way"]) in wanted}
    folder = ROOT / "data" / "board_run_1213"
    c = sqlite3.connect(f"file:{(folder / 'edustream.db').as_posix()}?mode=ro", uri=True)
    reads = [r[0] / 1000 for r in c.execute("SELECT read_ms FROM board WHERE reason IS NULL AND read_ms IS NOT NULL")]
    tokens: dict[str, int] = {}
    for line in (folder / "logs" / "note-agent.log").read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.search(r"llm_call .*model=(\S+) .*?tokens=(\d+)", line)
        if m:
            tokens[m[1]] = tokens.get(m[1], 0) + int(m[2])
    return {"r3": {"source": "data/frames/r3/readings.json; references made by Claude (AI), not checked by a person",
                   "readers": r3},
            "run_13dec": {"read_s_median": round(statistics.median(reads), 1),
                          "read_s_p95": round(pct(reads, 0.95), 1), "read_s_max": round(max(reads), 1),
                          "pictures_read": len(reads), "tokens": tokens}}


# ----------------------------------------------------------------------------------------------- router
def router() -> dict:
    start = 1796843845954          # the note agent's start for the 10 Dec run (run/logs/note-agent.log)
    calls = fails = 0
    reasons = {}
    for line in (ROOT / "run" / "logs" / "note-agent.log").read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("ts", 0) < start:
            continue
        if r.get("event") == "llm_call":
            calls += 1
        elif r.get("event") == "llm_all_failed":
            fails += 1
            for _, why in r.get("attempts", []):
                reasons[why] = reasons.get(why, 0) + 1
    return {"calls_ok": calls, "requests_all_failed": fails, "fail_reasons": reasons}


def main() -> None:
    if sys.argv[1:] == ["board"]:
        metrics = json.loads((HERE / "metrics.json").read_text(encoding="utf-8"))
        metrics["board_reader"] = board_reader()
        (HERE / "metrics.json").write_text(json.dumps(metrics, indent=1, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(metrics["board_reader"], indent=1, ensure_ascii=False))
        return
    metrics = {"run": RUN, "transcription": transcription(), **note_agents(), "verifier": verifier(),
               "assistant": assistant(), "board_reader": board_reader(), "router": router()}
    (HERE / "metrics.json").write_text(json.dumps(metrics, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(metrics, indent=1, ensure_ascii=False)[:6000])


if __name__ == "__main__":
    main()
