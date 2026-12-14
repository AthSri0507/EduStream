"""One lecture with its board through the whole real pipeline, next to the stored data instead of over it: its own
database, vector index and Streams state, on the broker that is already listening (use a separate, empty one).

Keeps the laptop awake, writes every component's output to <folder>/logs, stops only what it started.

    .venv\\Scripts\\python -m bench.board_run --video-id hypothesis_board_1213 --folder data/board_run_1213
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from common.config import ROOT

LECTURE = ROOT / "8th February Hypothesis Testing.mkv"
CROP = "326,256,1268,668"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--settle", type=int, default=240, help="longest wait after the lecture for the last notes")
    args = parser.parse_args()
    folder = args.folder.resolve()
    (folder / "logs").mkdir(parents=True, exist_ok=True)
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x1)        # no idle sleep while this runs
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x20)
    env = os.environ | {"EDU_DB": str(folder / "edustream.db"), "EDU_VECTORS_DB": str(folder / "vectors.db"),
                        "STATE_DIR": str(folder / "streams"), "LLM_ENABLED": "true", "LLM_NOTES_TPM_SHARE": "1.0",
                        "PYTHONIOENCODING": "utf-8"}
    py = [sys.executable, "-u", "-m"]
    parts = {"streams": ["java", "-Xmx512m", "-jar", "stream_processor/target/edustream-streams.jar"],
             **{f"w{i}": py + ["summarizer.transcription.transcription_worker"] for i in range(1, args.workers + 1)},
             "note-agent": py + ["agents.note_agent"], "board-reader": py + ["board.board_reader"],
             "db-sink": py + ["storage.db_sink"], "indexer": py + ["storage.indexer"]}
    running: dict[str, subprocess.Popen] = {}

    def start(name: str, command: list[str]) -> None:
        log = (folder / "logs" / f"{name}.log").open("a", encoding="utf-8")
        running[name] = subprocess.Popen(command, cwd=ROOT, env=env | {"WORKER_ID": name}, stdout=log, stderr=log)

    try:
        for name, command in parts.items():
            start(name, command)
        time.sleep(45)                                                     # the models load
        start("source", py + ["producer.lecture_source", "--file", str(LECTURE), "--video-id", args.video_id, "--title",
                              "Hypothesis Testing (8 Feb)", "--with-board", "--board-crop", CROP])
        while running["source"].poll() is None:
            time.sleep(10)
            for name, command in parts.items():
                if running[name].poll() is not None:
                    print(time.strftime("%H:%M:%S"), name, "exited with", running[name].returncode, flush=True)
                    start(name, command)
        print(time.strftime("%H:%M:%S"), "source ended with", running["source"].returncode, flush=True)
        end = time.time() + args.settle
        while time.time() < end:
            with sqlite3.connect(f"file:{(folder / 'edustream.db').as_posix()}?mode=ro", uri=True) as c:
                done = c.execute("SELECT (SELECT COUNT(*) FROM passes WHERE video_id = ? AND final = 1),"
                                 " (SELECT pictures_ts FROM board_lectures WHERE video_id = ?)",
                                 (args.video_id, args.video_id)).fetchone()
            if done[0] and done[1]:
                time.sleep(20)
                break
            time.sleep(5)
        print(time.strftime("%H:%M:%S"), "finished: final pass", done[0], "pictures", bool(done[1]), flush=True)
    finally:
        for p in running.values():
            if p.poll() is None:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
