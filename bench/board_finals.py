"""Final-picture test on slide lectures (docs/BOARD_DESIGN.md §12): does the keep-only-finals rule lose slides?

    .venv\\Scripts\\python -m bench.board_finals extract   # keyframes of the two MIT 6.0001 lectures (every picture)
    .venv\\Scripts\\python -m bench.board_finals check     # slides kept and lost; 8 Feb against the old rule
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import av

from board import keyframes as kf

OUT = Path("data/frames/r3")
VIDEOS = {"l2": "data/raw/ocw6001_l01/MIT6_0001F16_Lecture_01_300k.mp4",
          "l3": "data/raw/ocw6001_l02/MIT6_0001F16_Lecture_02_300k.mp4"}


def extract() -> None:
    for tag, video in VIDEOS.items():
        folder = OUT / tag
        folder.mkdir(parents=True, exist_ok=True)
        container = av.open(video)
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        picker, due, items = kf.Picker(), 0.0, []
        for frame in container.decode(stream):
            if frame.time is None or frame.time < due:
                continue
            due = frame.time + kf.SAMPLE_S
            image = frame.to_image()
            key = picker.feed(frame.time, kf.small(image))
            if key:
                name = f"{int(frame.time):05d}.png"
                image.save(folder / name)
                items.append({"file": name, "t": round(frame.time, 1), "page": key.page})
        (folder / "items.json").write_text(json.dumps(items), encoding="utf-8")
        print(tag, len(items), "keyframes")


# The slides of each lecture: [keyframe numbers of one slide], the last one complete. Labelled by Claude (AI) from
# contact sheets on 13 Dec; not checked by a person. Camera shots and code editor screens are not listed.
SLIDES = {
    "l2": [[2], [3], [4], [5], [6, 7], [9, 10], [11, 12, 13, 14], [22, 23], [25, 26], [28, 30, 31],
           [32, 33, 34, 35, 36], [37], [38, 40], [41], [42, 43], [44], [45], [46, 47, 49], [52], [54], [58, 60],
           [61, 62], [63], [64, 70], [71], [72, 73], [76, 77], [78], [80, 81], [82, 83, 84, 85, 86, 87, 90]],
    "l3": [[2], [5], [16, 17, 18], [29, 31, 32], [37, 39], [41], [43], [45, 46, 47], list(range(50, 62)), [63, 64],
           [65], [66, 67, 68, 69, 71, 72], [74, 75], [76], [81, 82, 87, 88, 89, 90], [91, 92, 93],
           list(range(95, 102)), [104, 105], [106, 107, 108], [109]]}


def check() -> None:
    from PIL import Image
    for tag in ("l2", "l3", "feb"):
        folder = OUT / tag if tag != "feb" else Path("data/frames/k1_0208")
        items = json.loads((folder / ("items.json" if tag != "feb" else "k1.json")).read_text(encoding="utf-8"))
        items = items if tag != "feb" else items["items"]
        pages = [kf.Page.of(Image.open(folder / i["file"])) for i in items]
        start = time.perf_counter()
        kept = {n for n, f in enumerate(kf.final_pictures(pages)) if f}
        line = f"{tag}: {len(items)} keyframes, {len(kept)} kept, {time.perf_counter() - start:.0f} s"
        if tag in SLIDES:
            lost = [g for g in SLIDES[tag] if g[-1] not in kept]
            extra = sum(len([k for k in g[:-1] if k in kept]) for g in SLIDES[tag])
            line += f"; slides {len(SLIDES[tag]) - len(lost)}/{len(SLIDES[tag])}, lost {lost}, earlier states kept {extra}"
        else:
            old = {n for n, i in enumerate(items) if i["final"]}
            line += f"; before {len(old)}; gone {[items[i]['file'][:4] for i in sorted(old - kept)]}; " \
                    f"new {[items[i]['file'][:4] for i in sorted(kept - old)]}"
        print(line, flush=True)


if __name__ == "__main__":
    {"extract": extract, "check": check}.get("".join(sys.argv[1:]), lambda: print(__doc__))()
