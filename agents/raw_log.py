"""Raw replies of the live note agent, saved before any check runs (paper: the notes as proposed against as stored).

Every model call of the note agent is passed through unchanged and logged as one JSON line in
data/raw_replies/<video_id>.jsonl: the stage (live draft, consolidation or verifier), the update or pass it belongs
to, the model, its tokens and latency, whether it succeeded, the prompt and the parsed reply. The file sits outside
run/ and is not touched by scripts/reset.ps1. A restarted agent appends to it.

On by default; NOTES_RAW_LOG=off disables it. Writing never raises: a logging problem must not stop the notes.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from common.config import ROOT

DIR = ROOT / "data" / "raw_replies"


def enabled() -> bool:
    return os.environ.get("NOTES_RAW_LOG", "on").strip().lower() not in ("off", "0", "false", "no")


def _file_name(video_id: str) -> str:
    return re.sub(r"[^\w.-]", "_", video_id or "unknown") + ".jsonl"


class Recorder:
    """Wraps client.complete_json. `stages` maps a system prompt to its stage name; any other prompt is `default`.
    Set `context` (video_id, update or pass) before a call; it is copied into the line."""

    def __init__(self, client, stages: dict[str, str], default: str = "other", directory: Path = DIR,
                 log=None) -> None:
        self.stages, self.default, self.dir, self.log = stages, default, Path(directory), log
        self.context: dict = {}
        self._original = client.complete_json
        client.complete_json = self._call          # instance attribute: shadows the method for this client only

    def set(self, **context) -> None:
        self.context = context

    def _call(self, system: str, user: str, max_tokens: int = 1500, **kw):
        started = time.time()
        result = self._original(system, user, max_tokens=max_tokens, **kw)
        try:
            self.write(system, user, max_tokens, result, time.time() - started)
        except Exception as exc:  # noqa: BLE001 - never let the log stop the notes
            if self.log:
                self.log.warn("raw_log_failed", error=str(exc))
        return result

    def write(self, system: str, user: str, max_tokens: int, result, wall_s: float) -> None:
        row = {"ts": round(time.time(), 3), "stage": self.stages.get(system, self.default), **self.context,
               "ok": result.ok, "model": result.model, "tokens": result.tokens,
               "prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
               "max_tokens": max_tokens, "latency_s": result.latency_s, "wall_s": round(wall_s, 3),
               "cached": result.cached, "reason": result.reason,
               "attempts": [list(a) for a in (result.attempts or [])],
               "user": user, "data": result.data if result.ok else None}
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / _file_name(self.context.get("video_id", ""))).open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
