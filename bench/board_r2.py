"""Test R2 (docs/BOARD_DESIGN.md §9): how well each model read the board, against reference readings.

The references (data/frames/<run>/r2_reference.json) were made by Claude (AI) from the saved pictures and are
labelled so; no person checked them. Scored on what matters for the notes: the numbers.
  * number recall: share of the reference's numbers (with repeats) found in the reading;
  * invented numbers: numbers in the reading that the reference does not have (misread or made up);
  * word recall: share of the reference's words of 4+ letters found in the reading.

    .venv\Scripts\python -m bench.board_r2 --dir data/frames/k1_0208
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

NUMBER = re.compile(r"\d+(?:\.\d+)?")
WORD = re.compile(r"[A-Za-z]{4,}")


def numbers(text: str) -> Counter:
    text = re.sub(r"(?<=\d)\s*[.,·]\s*(?=\d)", ".", text)        # "0 . 05" and "0·05" as 0.05
    return Counter(NUMBER.findall(text))


def score(reference: str, reading: str) -> dict:
    ref_n, got_n = numbers(reference), numbers(reading)
    found = sum((ref_n & got_n).values())
    invented = sorted((got_n - ref_n).elements())
    ref_w = {w.lower() for w in WORD.findall(reference)}
    got_w = {w.lower() for w in WORD.findall(reading)}
    return {"numbers": sum(ref_n.values()), "numbers_found": found, "invented": invented,
            "word_recall": round(len(ref_w & got_w) / max(1, len(ref_w)), 2)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args(argv)
    ref = json.loads((args.dir / "r2_reference.json").read_text(encoding="utf-8"))
    r1 = json.loads((args.dir / "r1.json").read_text(encoding="utf-8"))
    out = {"reference_made_by": ref["made_by"], "models": {}}
    for model, res in r1.items():
        readings = {r["file"]: r["text"] for r in res["readings"]}
        pages = {f: score(text, readings.get(f, "")) for f, text in ref["pages"].items()}
        total = sum(p["numbers"] for p in pages.values())
        found = sum(p["numbers_found"] for p in pages.values())
        invented = sum(len(p["invented"]) for p in pages.values())
        out["models"][model] = {"number_recall": round(found / max(1, total), 2), "numbers": total,
                                "invented_numbers": invented,
                                "word_recall": round(sum(p["word_recall"] for p in pages.values()) / len(pages), 2),
                                "median_s": res["median_s"], "peak_gpu_mib": res["peak_gpu_mib"],
                                "not_board": res["not_board"], "pages": pages}
        print(f"{model:22s} numbers {found}/{total} ({out['models'][model]['number_recall']:.0%}), "
              f"invented {invented}, words {out['models'][model]['word_recall']:.0%}, "
              f"median {res['median_s']} s, GPU {res['peak_gpu_mib']} MiB, not a board {res['not_board']}")
    (args.dir / "r2.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
