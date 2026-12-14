"""Test R1 (docs/BOARD_DESIGN.md §9): each candidate vision model reads the same board pictures.

Measures time per picture and peak GPU memory; saves every reading for R2 (accuracy).

    .venv\\Scripts\\python -m bench.board_r1 --dir data/frames/k1_0208 --models qwen2.5vl:3b gemma3:4b granite3.2-vision
"""

from __future__ import annotations

import argparse
import json
import subprocess
import threading
import time
from pathlib import Path

from board import reader


def gpu_used_mib() -> int:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out.splitlines()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return -1


def unload(model: str) -> None:
    try:
        reader._post("/api/generate", {"model": model, "keep_alive": 0}, 30)
    except Exception:          # noqa: BLE001 - best effort between models
        pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--models", nargs="+", required=True)
    parser.add_argument("--all", action="store_true", help="every keyframe, not only the final pictures")
    args = parser.parse_args(argv)

    items = json.loads((args.dir / "k1.json").read_text(encoding="utf-8"))["items"]
    if not args.all:
        items = [i for i in items if i["final"]]
    results = {}
    for model in args.models:
        unload(model)
        peak, stop = [0], threading.Event()

        def watch():
            while not stop.is_set():
                peak[0] = max(peak[0], gpu_used_mib())
                stop.wait(0.5)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        t0 = time.time()
        warm = reader.read(args.dir / items[0]["file"], model=model)     # loads the model; not timed below
        load_s = round(time.time() - t0, 1)
        rows = []
        for item in items:
            r = reader.read(args.dir / item["file"], model=model)
            rows.append({"file": item["file"], "t": item["t"], "text": r.text, "reason": r.reason,
                         "read_ms": r.read_ms})
            print(f"{model} {item['file']} {r.reason or 'read'} {r.read_ms / 1000:.1f} s", flush=True)
        stop.set()
        watcher.join()
        times = sorted(r["read_ms"] for r in rows)
        results[model] = {"load_s": load_s, "first_reason": warm.reason, "peak_gpu_mib": peak[0],
                          "median_s": round(times[len(times) // 2] / 1000, 1), "max_s": round(times[-1] / 1000, 1),
                          "not_board": sum(r["reason"] == "not_board" for r in rows),
                          "failed": sum(r["reason"] in ("reader_down", "empty") for r in rows), "readings": rows}
        unload(model)
        (args.dir / "r1.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    for model, res in results.items():
        print(model, {k: v for k, v in res.items() if k != "readings"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
