"""MiniCheck (Tang et al., EMNLP 2024), a compact grounding checker from outside the generator's model family, on
the same note statements as the LLM judges and the verifier. Runs on the CPU in its own environment
(models/minicheck/venv) and makes no API calls.

Each statement is checked against the same transcript the judges saw: its six-minute segment plus 90 s on either
side. Results are cached in results/minicheck.jsonl (one line per statement), so a stopped run resumes.

    models\\minicheck\\venv\\Scripts\\python paper\\eval\\minicheck_eval.py [--limit N] [--live]
      --live   also the exported live runs (results/live/<video_id>/statements.jsonl)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RES = HERE / "results"
CACHE = RES / "minicheck.jsonl"
MODEL = "flan-t5-large"
SEG, PAD = 360.0, 90.0
OFFLINE = {"hypothesis": ("run3_chunks.jsonl", RES / "statements.jsonl"),
           "ocw6001_l01": ("ocw6001_l01_chunks.jsonl", RES / "ocw6001_l01" / "statements.jsonl"),
           "ocw6001_l02": ("ocw6001_l02_chunks.jsonl", RES / "ocw6001_l02" / "statements.jsonl"),
           "ocw6006_l01": ("ocw6006_l01_chunks.jsonl", RES / "ocw6006_l01" / "statements.jsonl"),
           "ocw6006_l02": ("ocw6006_l02_chunks.jsonl", RES / "ocw6006_l02" / "statements.jsonl")}


def key(lecture: str, u: dict) -> str:
    return hashlib.sha256(json.dumps([lecture, u["pool"], u["text"], u["t"]]).encode()).hexdigest()[:24]


def jobs(live: bool) -> list[tuple[str, dict, str]]:
    sets = dict(OFFLINE)
    if live:
        for d in sorted((RES / "live").glob("*/statements.jsonl")):
            vid = d.parent.name
            sets[f"live:{vid}"] = (f"live_{vid}_chunks.jsonl", d)
    out = []
    for lecture, (chunk_file, stmts) in sets.items():
        if not stmts.exists():
            continue
        chunks = [json.loads(x) for x in (HERE / "data" / chunk_file).read_text(encoding="utf-8").splitlines()]
        end = chunks[-1]["end_time"]
        for line in stmts.read_text(encoding="utf-8").splitlines():
            u = json.loads(line)
            seg = int(u["t"] // SEG)
            a, b = max(0.0, seg * SEG - PAD), min(end, (seg + 1) * SEG + PAD)
            doc = "\n".join(c["text"].strip() for c in chunks
                            if c["end_time"] > a and c["start_time"] < b and (c.get("text") or "").strip())
            out.append((lecture, u, doc))
    return out


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--subset", default="human,raw", help="human: the 80 statements of the human check; raw: the "
                    "statements the models proposed (live_raw, final_raw); all: every statement")
    a = ap.parse_args()
    done = {json.loads(x)["key"] for x in CACHE.read_text(encoding="utf-8").splitlines()} if CACHE.exists() else set()
    want = set(a.subset.split(","))
    human = {(v["lecture_id"], v["pool"], v["text"], float(v["t"])) for v in
             json.loads((HERE / "human_check" / "key.json").read_text(encoding="utf-8")).values()}

    def rank(lec: str, u: dict) -> int | None:     # human-check statements first, then raw model statements
        if (lec, u["pool"], u["text"], float(u["t"])) in human and ("human" in want or "all" in want):
            return 0
        if u["pool"] in ("live_raw", "final_raw") and ("raw" in want or "all" in want):
            return 1
        return 2 if "all" in want or lec.startswith("live:") else None
    todo = sorted(((rank(lec, u), lec, u, doc) for lec, u, doc in jobs(a.live) if key(lec, u) not in done),
                  key=lambda x: (x[0] is None, x[0] or 0))
    todo = [(lec, u, doc) for r, lec, u, doc in todo if r is not None]
    if a.limit:
        todo = todo[:a.limit]
    print(f"{len(done)} cached, {len(todo)} to score", flush=True)
    if not todo:
        return
    from minicheck import inference
    from minicheck.minicheck import MiniCheck

    class OnCpu:                                   # the package asks for device_map="auto", which tries to page
        """weights to disk on a 16 GB laptop; load the whole model into RAM on the CPU instead."""
        @staticmethod
        def from_pretrained(*args, **kw):
            kw.pop("device_map", None)
            return inference_cls.from_pretrained(*args, **kw)
    inference_cls = inference.AutoModelForSeq2SeqLM
    inference.AutoModelForSeq2SeqLM = OnCpu
    t0 = time.time()
    scorer = MiniCheck(model_name=MODEL, batch_size=a.batch, cache_dir=str(ROOT / "models" / "minicheck" / "hf"))
    print(f"model loaded in {time.time() - t0:.0f} s", flush=True)
    t0 = time.time()
    for i in range(0, len(todo), a.batch):
        part = todo[i:i + a.batch]
        labels, probs, _, _ = scorer.score(docs=[d for _, _, d in part], claims=[u["text"] for _, u, _ in part])
        with CACHE.open("a", encoding="utf-8") as f:
            for (lec, u, _), lab, p in zip(part, labels, probs):
                f.write(json.dumps({"key": key(lec, u), "lecture": lec, "pool": u["pool"], "t": u["t"],
                                    "text": u["text"], "supported": int(lab), "prob": round(float(p), 4)},
                                   ensure_ascii=False) + "\n")
        n = i + len(part)
        rate = (time.time() - t0) / n
        print(f"{n}/{len(todo)}  {rate:.1f} s per statement, about {rate * (len(todo) - n) / 60:.0f} min left",
              flush=True)


if __name__ == "__main__":
    main()
