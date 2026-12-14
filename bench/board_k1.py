"""Test K1 (docs/BOARD_DESIGN.md §9): run the keyframe picker over a whole recording, no Kafka, no tokens.

Saves every keyframe as WebP (1280 px wide at most), marks which are final pictures, writes a contact sheet and a
JSON summary (counts, spacing, sizes).

    .venv\\Scripts\\python -m bench.board_k1 --file "8th February Hypothesis Testing.mkv" --crop 326,256,1268,668 \
        --out data/frames/k1_0208
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from PIL import Image, ImageDraw

from board import keyframes as kf
from board.video_frames import parse_crop, samples

SAVE_WIDTH = 1280


def save_webp(image: Image.Image, path: Path) -> int:
    if image.width > SAVE_WIDTH:
        image = image.resize((SAVE_WIDTH, round(image.height * SAVE_WIDTH / image.width)), Image.LANCZOS)
    image.convert("RGB").save(path, "WEBP", quality=80, method=4)
    return path.stat().st_size


def contact_sheet(items: list[dict], out_dir: Path, path: Path, cols: int = 6, width: int = 300) -> None:
    thumbs = []
    for item in items:
        im = Image.open(out_dir / item["file"]).convert("RGB")
        im = im.resize((width, round(im.height * width / im.width)))
        thumbs.append(im)
    if not thumbs:
        return
    th = thumbs[0].height + 22
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (width + 8), rows * (th + 8)), (235, 235, 235))
    draw = ImageDraw.Draw(sheet)
    for i, (item, im) in enumerate(zip(items, thumbs)):
        x, y = (i % cols) * (width + 8) + 4, (i // cols) * (th + 8) + 4
        sheet.paste(im, (x, y + 22))
        mm, ss = divmod(int(item["t"]), 60)
        label = f"{mm:02d}:{ss:02d} p{item['page']}{' forced' if item['forced'] else ''}"
        colour = (0, 110, 60) if item["final"] else (120, 120, 120)
        draw.text((x + 2, y + 4), label + ("  FINAL" if item["final"] else ""), fill=colour)
        if item["final"]:
            draw.rectangle([x - 2, y + 20, x + width + 1, y + 22 + im.height + 1], outline=(0, 140, 70), width=3)
    sheet.save(path)


def finish(summary: dict, out: Path) -> None:
    items = summary["items"]
    pages = [kf.Page.of(Image.open(out / i["file"])) for i in items]
    finals = kf.final_pictures(pages)
    for item, mask, final in zip(items, masks, finals):
        item["final"] = final
        item["ink"] = round(kf.ink_share(mask), 4)
    summary["final_pictures"] = sum(finals)
    summary["final_mb"] = round(sum(i["bytes"] for i in items if i["final"]) / 1e6, 2)
    summary["thresholds"]["contained"] = kf.CONTAINED
    summary["thresholds"]["min_ink"] = kf.MIN_INK
    (out / "k1.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    contact_sheet(items, out, out / "contact_all.png")
    contact_sheet([i for i in items if i["final"]], out, out / "contact_final.png")
    print(json.dumps({k: v for k, v in summary.items() if k != "items"}, indent=1))


def rescore(out: Path) -> int:
    finish(json.loads((out / "k1.json").read_text(encoding="utf-8")), out)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--crop", default=None)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--limit-seconds", type=float, default=None)
    parser.add_argument("--changed", type=float, default=kf.CHANGED)
    parser.add_argument("--new-page", type=float, default=kf.NEW_PAGE)
    parser.add_argument("--force-s", type=float, default=kf.FORCE_S)
    parser.add_argument("--rescore", action="store_true",
                        help="reuse the saved keyframes in --out; recompute only the final pictures and sheets")
    args = parser.parse_args(argv)
    if args.rescore:
        return rescore(args.out)

    args.out.mkdir(parents=True, exist_ok=True)
    for old in args.out.glob("*.webp"):
        old.unlink()
    picker = kf.Picker(changed=args.changed, new_page=args.new_page, force_s=args.force_s)
    items, n_samples = [], 0
    t0 = time.time()
    for t, pic in samples(args.file, kf.SAMPLE_S, parse_crop(args.crop), limit_s=args.limit_seconds):
        n_samples += 1
        key = picker.feed(t, kf.small(pic))
        if key is None:
            continue
        name = f"{int(t // 10):04d}_{int(t):05d}.webp"
        size = save_webp(pic, args.out / name)
        items.append({"file": name, "t": t, "slot": int(t // 10), "page": key.page, "changed": key.changed,
                      "forced": key.forced, "bytes": size})
    gaps = [b["t"] - a["t"] for a, b in zip(items, items[1:])]
    summary = {
        "file": str(args.file), "crop": args.crop, "samples": n_samples, "seconds": round(time.time() - t0, 1),
        "thresholds": {"changed": args.changed, "new_page": args.new_page, "force_s": args.force_s},
        "keyframes": len(items), "forced": sum(i["forced"] for i in items),
        "pages": max((i["page"] for i in items), default=0),
        "keyframe_mb": round(sum(i["bytes"] for i in items) / 1e6, 2),
        "gap_s": {"min": min(gaps, default=0), "median": sorted(gaps)[len(gaps) // 2] if gaps else 0,
                  "max": max(gaps, default=0)},
        "items": items,
    }
    finish(summary, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
