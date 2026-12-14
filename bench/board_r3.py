"""Test R3 (docs/BOARD_DESIGN.md §12): can the board be read better than with qwen2.5vl:3b on the whole picture?

Models x ways of preparing the picture, on three page sets with reference readings (made by Claude (AI), not checked
by a person):
  dev      6 pages of 8 Feb (R2's): the only set a setting is chosen on
  heldout  16 other pages of 8 Feb, references written before any reading was looked at
  slides   15 typed slides of MIT 6.0001 lectures 1 and 2, 480 x 360 (an easier hand, a harder picture)
  none     pictures that are not a board: video tiles, participant lists, a lecturer on camera
Ways: whole, crop, big and strips prepare the picture differently (Ollama's own GPU placement, the prompt of 10 Dec);
"examples" is the crop on the full GPU with that prompt, whose examples held numbers (95%, 0.05); "deployed" is what
board/reader.py does now (the same without numbers in the prompt).
Every reading is saved in data/frames/r3/readings.json and not repeated.

    .venv\\Scripts\\python -m bench.board_r3 run --models qwen2.5vl:3b glm-ocr --ways whole crop --sets dev
    .venv\\Scripts\\python -m bench.board_r3 score
"""
from __future__ import annotations

import argparse

import json
import statistics
import tempfile
from collections import Counter
from pathlib import Path

from PIL import Image

from bench.board_r1 import gpu_used_mib, unload
from bench.board_r2 import NUMBER, WORD, numbers
from board import keyframes as kf
from board import reader

FEB, R3 = Path("data/frames/k1_0208"), Path("data/frames/r3")
STORE = R3 / "readings.json"
GLM_PROMPT = "Text Recognition:"


def sets() -> dict[str, dict[str, dict]]:
    dev = json.loads((FEB / "r2_reference.json").read_text(encoding="utf-8"))["pages"]
    held = json.loads((R3 / "heldout_reference.json").read_text(encoding="utf-8"))["pages"]
    slides = json.loads((R3 / "slides_reference.json").read_text(encoding="utf-8"))
    none = [FEB / f for f in ("0017_00176.webp", "0030_00306.webp", "0312_03124.webp", "0360_03602.webp")]
    none += [R3 / f for f in ("l2/00748.png", "l2/00872.png", "l2/01549.png", "l3/00592.png", "l3/01193.png",
                              "l3/02196.png")]
    return {"dev": {str(FEB / k): {"ref": v} for k, v in dev.items()},
            "heldout": {str(FEB / k): {"ref": v} for k, v in held.items()},
            "slides": {str(R3 / k): {"ref": v, "optional": slides["optional_numbers"][k]}
                       for k, v in slides["pages"].items()},
            "none": {str(p): {"ref": ""} for p in none}}


def strips(image: Image.Image, parts: int = 2) -> list[Image.Image]:
    """The picture cut near the middle at the row with the least writing."""
    ink = kf.strokes(image).sum(1)
    h = len(ink)
    lo, hi = int(h * .35), int(h * .65)
    cut = lo + min(range(hi - lo), key=lambda i: int(ink[max(0, lo + i - 3):lo + i + 4].sum()))
    y = round(cut * image.height / h)
    return [image.crop((0, 0, image.width, y)), image.crop((0, y, image.width, image.height))]


def prepare(path: Path, way: str) -> list[Image.Image]:
    image = Image.open(path).convert("RGB")
    if way == "whole":
        return [image]
    box = kf.ink_box(image)
    crop = image.crop(box) if box else image
    if way == "crop":
        return [crop]
    if way == "big":                       # cropped and enlarged to 1600 px wide, at most 2x
        k = min(2.0, 1600 / crop.width)
        return [crop.resize((round(crop.width * k), round(crop.height * k)), Image.LANCZOS)]
    if way == "strips":
        return strips(crop)
    raise ValueError(way)


def read_one(path: Path, model: str, way: str) -> dict:
    if way == "deployed":                  # exactly what the board reader does
        r = reader.read(path, model=model, prompt=GLM_PROMPT if model.startswith("glm-ocr") else reader.PROMPT)
        return {"text": r.text, "reason": r.reason, "ms": r.read_ms}
    texts, ms, reasons = [], 0.0, []
    for part in prepare(path, way):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "p.png"
            part.save(p)
            # the first runs of 13 Dec: the prepared picture as it is, Ollama's own GPU placement
            reader.prepared, reader._full_after = (lambda q: Path(q).read_bytes()), float("inf")
            r = reader.read(p, model=model, prompt=GLM_PROMPT if model.startswith("glm-ocr") else reader.PROMPT)
        ms += r.read_ms
        reasons.append(r.reason)
        texts.append(r.text)
    reason = None if any(texts) else reasons[0]
    return {"text": "\n".join(t for t in texts if t), "reason": reason, "ms": ms}


def run(args) -> None:
    store = json.loads(STORE.read_text(encoding="utf-8")) if STORE.exists() else {}
    for model in args.models:
        unload(model)
        warm = False
        for way in args.ways:
            for name in args.sets:
                for path in sets()[name]:
                    key = f"{model}|{way}|{path.replace(chr(92), '/')}"
                    if key in store:
                        continue
                    if not warm:
                        read_one(Path(path), model, way)          # loads the model; not timed
                        warm = True
                    store[key] = read_one(Path(path), model, way) | {"gpu_mib": gpu_used_mib()}
                STORE.write_text(json.dumps(store, indent=1, ensure_ascii=False), encoding="utf-8")
                print("read", model, way, name, flush=True)
        unload(model)


def score(reference: str, reading: str, optional: list[str] = ()) -> dict:
    ref, got = numbers(reference), numbers(reading)
    extra = (got - ref) - Counter(optional)
    words = {w.lower() for w in WORD.findall(reference)}
    seen = {w.lower() for w in WORD.findall(reading)}
    return {"n": sum(ref.values()), "found": sum((ref & got).values()), "invented": sorted(extra.elements()),
            "words": len(words), "words_found": len(words & seen)}


def table() -> list[dict]:
    store = json.loads(STORE.read_text(encoding="utf-8"))
    rows = []
    for combo in dict.fromkeys(tuple(k.split("|")[:2]) for k in store):
        row = {"model": combo[0], "way": combo[1]}
        for name, pages in sets().items():
            got = {p: store.get(f"{combo[0]}|{combo[1]}|{p.replace(chr(92), '/')}") for p in pages}
            if any(v is None for v in got.values()):
                continue
            if name == "none":
                row["none"] = f"{sum(v['reason'] == 'not_board' for v in got.values())}/{len(got)}"
                continue
            s = [score(pages[p]["ref"], v["text"], pages[p].get("optional", ())) for p, v in got.items()]
            row[name] = {"numbers": f"{sum(x['found'] for x in s)}/{sum(x['n'] for x in s)}",
                         "recall": round(sum(x["found"] for x in s) / sum(x["n"] for x in s), 3),
                         "invented": sum(len(x["invented"]) for x in s),
                         "words": round(sum(x["words_found"] for x in s) / sum(x["words"] for x in s), 3),
                         "median_s": round(statistics.median(v["ms"] for v in got.values()) / 1000, 1),
                         "max_s": round(max(v["ms"] for v in got.values()) / 1000, 1),
                         "failed": sum(v["reason"] not in (None,) for v in got.values())}
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["run", "score"])
    parser.add_argument("--models", nargs="+", default=[reader.DEFAULT_MODEL])
    parser.add_argument("--ways", nargs="+", default=["whole"])
    parser.add_argument("--sets", nargs="+", default=["dev"])
    args = parser.parse_args()
    if args.what == "run":
        run(args)
    for row in table():
        print(row["model"], row["way"])
        for k in ("dev", "heldout", "slides", "none"):
            if k in row:
                print("   ", k, row[k])


if __name__ == "__main__":
    main()
