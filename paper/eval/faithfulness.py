"""Experiments E2-E4 for the paper: how faithful are the notes, with and without EduStream's transcript checks, and
compared with a conventional post-lecture LLM summary and the extractive fallback.

Variants (all on the 67-minute Hypothesis Testing transcript of the 31 Oct run):
  live_raw      every live-draft sentence gpt-oss-20b proposed (raw replies captured by run_replay.py)
  live_kept     the live-draft sentences that passed EduStream's checks (replay database, drafts table)
  final_raw     every sentence gpt-oss-120b proposed at consolidation
  final_kept    the consolidated notes EduStream stored (replay database, elements table)
  posthoc       baseline: after the lecture, gpt-oss-120b summarises each 6-minute segment (no checks, no drafts)
  extractive    the no-LLM fallback (agents/extractive.py) on every 90 s block

Every sentence is labelled SUPPORTED / PARTIAL / UNSUPPORTED against the transcript around it by an LLM judge of a
different model family (qwen/qwen3.8-27b) and, where the daily quota allows, a second judge (openai/gpt-oss-120b).
Deterministic measures (unsaid numbers, lexical support) are computed for every variant.

    .venv\\Scripts\\python paper\\eval\\faithfulness.py [--judges qwen/qwen3.8-27b,openai/gpt-oss-120b]

All model calls are cached in paper/eval/results/calls.jsonl, so a rerun costs nothing and an interrupted run resumes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from common import config  # noqa: E402,F401  (loads .env; the key is never printed)
from agents import study_notes as sn  # noqa: E402
from agents.extractive import top_sentences  # noqa: E402
from agents.text import similar  # noqa: E402

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
BASE = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
KEY = os.environ.get("GROQ_API_KEY", "")
SEG, PAD = 360.0, 90.0                     # judge context: the 6-minute segment of a sentence, plus 90 s either side
# Lectures (EVAL_LECTURE selects one; default: the 67.5-min statistics lecture, whose files sit in results/ itself)
LECTURES = {
    "hypothesis": ("hypothesis_testing_0208", "Hypothesis Testing", "run3_chunks.jsonl"),
    "ocw6001_l01": ("ocw6001_l01", "Python · Lecture 1 (Bell)", "ocw6001_l01_chunks.jsonl"),
    "ocw6001_l02": ("ocw6001_l02", "Python · Lecture 2 (Bell)", "ocw6001_l02_chunks.jsonl"),
    "ocw6006_l01": ("ocw6006_l01", "Algorithms · Lecture 1 (Ku)", "ocw6006_l01_chunks.jsonl"),
    "ocw6006_l02": ("ocw6006_l02", "Algorithms · Lecture 2 (Demaine)", "ocw6006_l02_chunks.jsonl"),
}
LECTURE = os.environ.get("EVAL_LECTURE", "hypothesis")
if LECTURE.startswith("live:"):         # a live run exported by live_series.py: results/live/<video_id>/
    VIDEO = TITLE = LECTURE.split(":", 1)[1]
    CHUNKS_FILE = f"live_{VIDEO}_chunks.jsonl"
    RES_L = RES / "live" / VIDEO
else:
    VIDEO, TITLE, CHUNKS_FILE = LECTURES[LECTURE]
    RES_L = RES if LECTURE == "hypothesis" else RES / LECTURE
RES_L.mkdir(parents=True, exist_ok=True)

chunks = [json.loads(x) for x in (HERE / "data" / CHUNKS_FILE).read_text(encoding="utf-8").splitlines()]
chunks = [{**c, "text": c.get("text") or ""} for c in chunks]
END = chunks[-1]["end_time"]
TEXTS = [c["text"] for c in chunks]


def mmss(t: float) -> str:
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


def transcript(a: float, b: float) -> str:
    return "\n".join(f"[{mmss(c['start_time'])}] {c['text']}" for c in chunks
                     if c["end_time"] > a and c["start_time"] < b and c["text"].strip())


def evidence(a: float, b: float) -> str:
    return " ".join(c["text"] for c in chunks if c["end_time"] > a and c["start_time"] < b)


# ------------------------------------------------------------------------------------------------ model calls
CACHE = RES / "calls.jsonl"
_cache = {}
if CACHE.exists():
    for line in CACHE.read_text(encoding="utf-8").splitlines():
        d = json.loads(line)
        _cache[d["key"]] = d
_last_call: dict[str, float] = defaultdict(float)
# A first-pass judge batch that failed with HTTP 400 (the reasoning model returned no JSON) fails the same way again;
# remembering it lets the next attempt go straight to the smaller retry batches instead of spending quota on it.
FAILED_400 = RES / "failed_400.txt"
_failed_400 = set(FAILED_400.read_text(encoding="utf-8").split()) if FAILED_400.exists() else set()


def call(model: str, system: str, user: str, max_tokens: int, remember_400: bool = False) -> dict | None:
    key = hashlib.sha256(json.dumps([model, system, user, max_tokens]).encode()).hexdigest()
    if key in _cache:
        return _cache[key]
    if os.environ.get("EVAL_OFFLINE") == "1" or key in _failed_400:     # cached calls only / known to fail
        return None
    body = {"model": model, "temperature": 0, "max_tokens": max_tokens, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if "gpt-oss" in model:
        body["reasoning_effort"] = "low"
    if "qwen" in model:
        body["reasoning_format"] = "hidden"
    for attempt in range(8):
        t0 = time.perf_counter()
        try:
            r = requests.post(f"{BASE}/chat/completions", json=body, timeout=120,
                              headers={"Authorization": f"Bearer {KEY}"})
        except requests.RequestException as exc:
            print("  network:", type(exc).__name__)
            time.sleep(10)
            continue
        if r.status_code == 429:
            wait = float(r.headers.get("retry-after") or 20)
            if wait > 600:
                print(f"  {model}: daily limit reached (retry-after {wait:.0f} s)")
                return None
            print(f"  {model}: 429, waiting {wait:.0f} s")
            time.sleep(wait + 1)
            continue
        if r.status_code != 200:
            print(f"  {model}: HTTP {r.status_code} {r.text[:200]}")
            if r.status_code in (400, 413):
                if remember_400 and r.status_code == 400:
                    _failed_400.add(key)
                    with FAILED_400.open("a", encoding="utf-8") as f:
                        f.write(key + "\n")
                return None
            time.sleep(10)
            continue
        payload = r.json()
        try:
            data = json.loads(payload["choices"][0]["message"].get("content") or "")
        except (ValueError, KeyError, IndexError):
            print("  invalid json, retrying")
            continue
        usage = payload.get("usage") or {}
        d = {"key": key, "model": model, "data": data, "latency_s": round(time.perf_counter() - t0, 3),
             "tokens": (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)}
        with CACHE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
        _cache[key] = d
        time.sleep(min(60.0, d["tokens"] / 7000 * 60))      # stay under 8,000 tokens per minute per model
        return d
    return None


# ------------------------------------------------------------------------------------------------ note units
def units_of(el: dict) -> list[str]:
    """Checkable statements of one element (raw model JSON or a stored element): sentences, items, steps, rows."""
    out = []
    for k in ("text",):
        if isinstance(el.get(k), str):
            out += sn.split_sentences(el[k])
    for s in el.get("sentences") or []:
        out += sn.split_sentences(s)
    for k in ("items", "steps"):
        if isinstance(el.get(k), list):
            out += [str(x).strip() for x in el[k] if str(x).strip()]
    for row in el.get("rows") or []:
        if isinstance(row, list):
            out.append(" | ".join(str(c) for c in row))
    return [u for u in out if len(u.split()) >= 3]


def anchor_time(quote, a: float, b: float) -> float:
    idx = [i for i, c in enumerate(chunks) if c["end_time"] > a and c["start_time"] < b]
    if quote and idx:
        span = sn.anchor(str(quote), [chunks[i]["text"] for i in idx])
        if span:
            return float(chunks[idx[span[0]]]["start_time"])
    return a


def span_of(user: str) -> tuple[float, float]:
    ts = [int(m) * 60 + int(s) for m, s in re.findall(r"\[(\d+):(\d{2})\]", user)]
    return (min(ts), max(ts) + 10) if ts else (0.0, END)


def raw_units(stage: str) -> list[dict]:
    out = []
    replies = [json.loads(x) for x in (RES_L / "raw_replies.jsonl").read_text(encoding="utf-8").splitlines()]
    for call_i, r in enumerate(x for x in replies if x["stage"] == stage):
        if not r["ok"] or not isinstance(r["data"], dict):
            continue
        a, b = span_of(r["user"])
        els = list(r["data"].get("elements") or [])
        for tp in r["data"].get("topics") or []:            # older reply shape: elements inside topics
            els += tp.get("blocks") or tp.get("elements") or []
        for el in els:
            if not isinstance(el, dict) or el.get("kind") == "code":
                continue
            t = anchor_time(el.get("quote"), a, b)
            out += [{"text": u, "t": t, "kind": el.get("kind") or el.get("type"), "call": call_i} for u in units_of(el)]
    return out


def stored_units(table: str) -> list[dict]:
    conn = sqlite3.connect(f"file:{RES_L / 'replay_edustream.db'}?mode=ro", uri=True)
    out = []
    for kind, t, text, body in conn.execute(f"SELECT kind, t, text, body FROM {table} WHERE video_id = ?", (VIDEO,)):
        try:
            el = json.loads(body) if body and body.strip().startswith("{") else None
        except ValueError:
            el = None
        us = units_of(el) if isinstance(el, dict) else []
        if not us:
            us = [u for u in sn.split_sentences(text) if len(u.split()) >= 3]
        out += [{"text": u, "t": float(t or 0), "kind": kind} for u in us]
    return out


def match_kept(raw: list[dict], kept: list[dict]) -> tuple[list[dict], list[dict]]:
    """Marks raw units that survived (a stored unit near-identical to it) and returns stored units with no raw match
    (sentences the system added: carried over from drafts, or a lead joined to a sentence)."""
    used = set()
    for u in raw:
        best = max(((similar(u["text"], k["text"]), i) for i, k in enumerate(kept)), default=(0.0, -1))
        u["kept"] = best[0] >= 0.8
        if u["kept"]:
            used.add(best[1])
    return raw, [k for i, k in enumerate(kept) if i not in used]


# ------------------------------------------------------------------------------------------------ baseline
POSTHOC_SYSTEM = (
    "You write study notes for university students from a lecture transcript. Cover the key ideas, every definition "
    "and every worked example with its values, in clear complete sentences. Reply as a JSON object "
    '{"notes": [{"type": "point" | "definition" | "example", "text": "..."}]}.')


def posthoc_units() -> tuple[list[dict], dict]:
    out, calls = [], []
    k = 0
    while k * SEG < END:
        a, b = k * SEG, min(END, (k + 1) * SEG)
        user = f"Lecture: {TITLE}. Transcript from {mmss(a)} to {mmss(b)}:\n\n{transcript(a, b)}"
        d = call("openai/gpt-oss-120b", POSTHOC_SYSTEM, user, 1800)
        if d:
            calls.append(d)
            data = d["data"]                         # the model sometimes replies with the bare list of notes
            for n in (data if isinstance(data, list) else data.get("notes")) or []:
                if isinstance(n, dict):
                    out += [{"text": u, "t": a, "kind": n.get("type")} for u in sn.split_sentences(n.get("text"))
                            if len(u.split()) >= 3]
        k += 1
    info = {"calls": len(calls), "tokens": sum(c["tokens"] for c in calls),
            "wall_s": round(sum(c["latency_s"] for c in calls), 1)}
    return out, info


def extractive_units() -> list[dict]:
    out, k = [], 0
    while k * 90 < END:
        block = [c for c in chunks if k * 90 <= c["start_time"] < (k + 1) * 90]
        out += [{"text": p["text"], "t": p["t"], "kind": "extract"} for p in top_sentences(block)]
        k += 1
    return out


# ------------------------------------------------------------------------------------------------ judge
JUDGE_SYSTEM = (
    "You check study notes against the transcript of the lecture they were written from. The transcript comes from "
    "automatic speech recognition, so read misheard words charitably. For each numbered note statement decide:\n"
    "SUPPORTED: the transcript states it, or it follows directly from what was said.\n"
    "PARTIAL: its main point is in the transcript, but it adds a detail (a value, a name, a condition, a step) that "
    "the transcript does not contain.\n"
    "UNSUPPORTED: the transcript does not say it, even if it is true textbook knowledge, or it contradicts the "
    "transcript.\n"
    "Also set contradicts=true when the statement conflicts with what was said. Reply as a JSON object "
    '{"labels": [{"id": 1, "label": "SUPPORTED", "contradicts": false}, ...]} with one entry per statement.')


def parse_labels(d) -> dict:
    labels = {}
    for x in (d or {}).get("data", {}).get("labels") or []:
        try:
            labels[int(x["id"])] = (str(x.get("label", "")).upper(), bool(x.get("contradicts")))
        except (KeyError, TypeError, ValueError):
            pass
    return labels


def judge(model: str, units: list[dict], tag: str) -> None:
    groups = defaultdict(list)
    for i, u in enumerate(units):
        groups[int(u["t"] // SEG)].append(i)
    for seg, idx in sorted(groups.items()):
        a, b = max(0.0, seg * SEG - PAD), min(END, (seg + 1) * SEG + PAD)
        for start in range(0, len(idx), 30):
            part = idx[start:start + 30]
            notes = "\n".join(f"{j + 1}. {units[i]['text']}" for j, i in enumerate(part))
            user = f"TRANSCRIPT ({mmss(a)} to {mmss(b)}):\n{transcript(a, b)}\n\nNOTE STATEMENTS:\n{notes}"
            d = call(model, JUDGE_SYSTEM, user, 120 + 40 * len(part), remember_400=True)
            labels = parse_labels(d)
            for j, i in enumerate(part):
                lab = labels.get(j + 1)
                units[i].setdefault("labels", {})[model] = lab[0] if lab else None
                units[i].setdefault("contradicts", {})[model] = lab[1] if lab else None
            # a reasoning model can spend its whole budget thinking and return empty JSON: retry the missing
            # statements in batches of at most 10 with a larger budget (same prompt and labels otherwise)
            missing = [i for i in part if units[i]["labels"][model] is None]
            for s0 in range(0, len(missing), 10):
                sub = missing[s0:s0 + 10]
                notes = "\n".join(f"{j + 1}. {units[i]['text']}" for j, i in enumerate(sub))
                user = f"TRANSCRIPT ({mmss(a)} to {mmss(b)}):\n{transcript(a, b)}\n\nNOTE STATEMENTS:\n{notes}"
                labels = parse_labels(call(model, JUDGE_SYSTEM, user, 1500 + 80 * len(sub)))
                for j, i in enumerate(sub):
                    lab = labels.get(j + 1)
                    units[i]["labels"][model] = lab[0] if lab else None
                    units[i]["contradicts"][model] = lab[1] if lab else None
        print(f"  judged {tag} segment {seg} with {model}")


# ------------------------------------------------------------------------------------------------ measures
def lexical(u: dict) -> float:
    return sn.grounded(u["text"], evidence(u["t"] - PAD, u["t"] + SEG))


def unsaid(u: dict) -> bool:
    said = sn.numbers_in(evidence(u["t"] - PAD - SEG, u["t"] + SEG + PAD))
    return bool(sn.unsaid_numbers(u["text"], said))


def summary(units: list[dict], judges: list[str]) -> dict:
    n = len(units)
    s = {"statements": n, "words": sum(len(u["text"].split()) for u in units),
         "unsaid_number_pct": round(100 * sum(unsaid(u) for u in units) / n, 1) if n else None,
         "lexical_below_0.40_pct": round(100 * sum(lexical(u) < 0.40 for u in units) / n, 1) if n else None,
         "examples": sum((u.get("kind") or "") == "example" for u in units)}
    for m in judges:
        labs = [u.get("labels", {}).get(m) for u in units]
        labs = [x for x in labs if x]
        c = Counter(labs)
        k = len(labs)
        s[m] = {"labelled": k,
                "supported_pct": round(100 * c["SUPPORTED"] / k, 1) if k else None,
                "partial_pct": round(100 * c["PARTIAL"] / k, 1) if k else None,
                "unsupported_pct": round(100 * c["UNSUPPORTED"] / k, 1) if k else None,
                "contradicts_pct": round(100 * sum(bool(u.get("contradicts", {}).get(m)) for u in units) / k, 1)
                if k else None}
    return s


def kappa(a: list[str], b: list[str]) -> float | None:
    pairs = [(x, y) for x, y in zip(a, b) if x and y]
    if not pairs:
        return None
    n = len(pairs)
    po = sum(x == y for x, y in pairs) / n
    ca, cb = Counter(x for x, _ in pairs), Counter(y for _, y in pairs)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / n / n
    return round((po - pe) / (1 - pe), 3) if pe < 1 else None


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--judges", default="qwen/qwen3.8-27b,openai/gpt-oss-120b")
    ap.add_argument("--skip-pools", default="", help="pools this run does not send to the judges (e.g. extractive: "
                    "sentences copied verbatim from the transcript, rated by the primary judge only)")
    ap.add_argument("--no-baselines", action="store_true", help="live runs: no post-lecture summary and no "
                    "extractive set (both exist from the replays of the same lectures)")
    args = ap.parse_args()
    judges = [j for j in args.judges.split(",") if j]
    skip = {p for p in args.skip_pools.split(",") if p}

    live_raw, live_extra = match_kept(raw_units("live"), stored_units("drafts"))
    final_raw, final_extra = match_kept(raw_units("consolidation"), stored_units("elements"))
    post, post_info = ([], {}) if args.no_baselines else posthoc_units()
    ext = [] if args.no_baselines else extractive_units()
    pools = {"live_raw": live_raw, "live_extra": live_extra, "final_raw": final_raw, "final_extra": final_extra,
             "posthoc": post, "extractive": ext}
    print({k: len(v) for k, v in pools.items()})
    for m in judges:
        for tag, units in pools.items():
            if tag not in skip:
                judge(m, units, tag)

    variants = {
        "Live drafts, no checks (gpt-oss-20b)": live_raw,
        "Live drafts, EduStream checks": [u for u in live_raw if u["kept"]] + live_extra,
        "Consolidated notes, no checks (gpt-oss-120b)": final_raw,
        "Consolidated notes, EduStream checks": [u for u in final_raw if u["kept"]] + final_extra,
        "Post-lecture LLM summary (baseline)": post,
        "Extractive fallback (no LLM)": ext,
    }
    rejected = [u for u in live_raw + final_raw if not u["kept"]]
    result = {"variants": {k: summary(v, judges) for k, v in variants.items()},
              "rejected_by_checks": summary(rejected, judges),
              "posthoc_generation": post_info,
              "transcript_words": len(" ".join(TEXTS).split()), "lecture_s": END}
    if len(judges) == 2:
        allu = [u for v in pools.values() for u in v]
        result["inter_judge_kappa"] = kappa([u.get("labels", {}).get(judges[0]) for u in allu],
                                            [u.get("labels", {}).get(judges[1]) for u in allu])
        bin_ = lambda x: None if x is None else ("OK" if x == "SUPPORTED" else "NOT")  # noqa: E731
        result["inter_judge_kappa_binary"] = kappa([bin_(u.get("labels", {}).get(judges[0])) for u in allu],
                                                   [bin_(u.get("labels", {}).get(judges[1])) for u in allu])
        agree = [u for u in allu if all(u.get("labels", {}).get(m) for m in judges)]
        result["judged_by_both"] = len(agree)
    (RES_L / "faithfulness.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    with (RES_L / "statements.jsonl").open("w", encoding="utf-8") as f:
        for tag, units in pools.items():
            for u in units:
                f.write(json.dumps({"pool": tag, **u}, ensure_ascii=False) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
