"""Sensitivity of RQ5 to the settings of hybrid retrieval. Offline, no LLM; the local embedding model runs on the CPU.

agents/retrieval.py fixes MIN_SIMILARITY = 0.55 ("tuned on the R-1 set"), RRF_K = 60 and TOP_EACH = 20, and the
RQ5 benchmark (bench/retrieval_eval.py: 30 questions on L2 and L4) was used to choose the threshold, so the
reported scores are optimistic. This script rebuilds the same index once and reruns the benchmark:
  1. similarity threshold 0.00-0.80 (vector and hybrid; BM25 does not depend on it);
  2. RRF constant k = 1, 10, 30, 60, 100 at the fixed threshold;
  3. two-fold cross-lecture check: pick the threshold with the best hybrid MRR on one lecture's questions (ties: the
     lowest threshold), score it on the other lecture's questions.
Scoring is that of retrieval_eval.py: rank of the first of 5 passages overlapping a gold span, recall@5, MRR.

    .venv\\Scripts\\python paper\\eval\\retrieval_sweep.py       writes results/retrieval_sweep.json
"""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from agents import embeddings, retrieval  # noqa: E402
from bench import retrieval_eval as rq5  # noqa: E402
from storage import indexer  # noqa: E402
from storage.db import connect_readonly  # noqa: E402

THRESHOLDS = [0.0, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80]
RRF_KS = [1, 10, 30, 60, 100]


def run(conn, vconn, embedder, modes=("vector", "hybrid")) -> dict:
    out = {}
    for mode in modes:
        rows = []
        for video, q, kind, gold in rq5.QUESTIONS:
            ps = retrieval.search(conn, video, q, limit=5, vconn=vconn, embedder=embedder, mode=mode)
            rank = next((i + 1 for i, p in enumerate(ps) if any(p["t"] < b and p["end"] > a for a, b in gold)), None)
            rows.append({"lecture": video, "kind": kind, "rank": rank})
        out[mode] = rows
    return out


def summary(rows, lecture=None) -> dict:
    sel = [r for r in rows if lecture in (None, r["lecture"])]
    return {"n": len(sel), "recall@5": round(sum(r["rank"] is not None for r in sel) / len(sel), 3),
            "recall@5_paraphrase": round(sum(r["rank"] is not None for r in sel if r["kind"] == "paraphrase")
                                         / max(1, sum(r["kind"] == "paraphrase" for r in sel)), 3),
            "mrr": round(statistics.mean(1 / r["rank"] if r["rank"] else 0 for r in sel), 3)}


def main() -> None:
    embedder = embeddings.get()
    if embedder is None:
        sys.exit("embedding model missing: run scripts\\setup.ps1")
    tmp = Path(tempfile.mkdtemp(prefix="r1sweep_"))
    rq5.build(tmp, embedder)
    conn, vconn = connect_readonly(tmp / "edustream.db"), indexer.connect_readonly(tmp / "vectors.db")
    fixed = (retrieval.MIN_SIMILARITY, retrieval.RRF_K, retrieval.TOP_EACH)
    out = {"fixed_settings": {"MIN_SIMILARITY": fixed[0], "RRF_K": fixed[1], "TOP_EACH": fixed[2]},
           "bm25": summary(run(conn, vconn, embedder, ("bm25",))["bm25"]), "threshold": {}, "rrf_k": {}}
    per_threshold = {}
    for th in THRESHOLDS:
        retrieval.MIN_SIMILARITY = th
        r = run(conn, vconn, embedder)
        per_threshold[th] = r
        out["threshold"][f"{th:.2f}"] = {m: summary(rows) for m, rows in r.items()}
        print(th, out["threshold"][f"{th:.2f}"], flush=True)
    retrieval.MIN_SIMILARITY = fixed[0]
    for k in RRF_KS:
        retrieval.RRF_K = k
        out["rrf_k"][str(k)] = summary(run(conn, vconn, embedder, ("hybrid",))["hybrid"])
        print("k", k, out["rrf_k"][str(k)], flush=True)
    retrieval.RRF_K = fixed[1]
    lectures = sorted({v for v, *_ in rq5.QUESTIONS})
    cv = {}
    for tune in lectures:
        test = next(x for x in lectures if x != tune)
        best = max(THRESHOLDS, key=lambda th: (summary(per_threshold[th]["hybrid"], tune)["mrr"], -th))
        cv[f"tune {tune} -> test {test}"] = {"chosen_threshold": best,
                                              "tune": summary(per_threshold[best]["hybrid"], tune),
                                              "test": summary(per_threshold[best]["hybrid"], test),
                                              "test_at_0.55": summary(per_threshold[0.55]["hybrid"], test)}
    out["cross_lecture"] = cv
    (HERE / "results" / "retrieval_sweep.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({"bm25": out["bm25"], "rrf_k": out["rrf_k"], "cross_lecture": cv}, indent=1))


if __name__ == "__main__":
    main()
