"""Reading one board picture with a local vision model (docs/BOARD_DESIGN.md §6, B4).

Ollama on this laptop (http://localhost:11434), no tokens, nothing leaves the laptop. Standard library only.
Returns the page as text: what is written, maths in LaTeX, one line per written line. A picture that is not a
board (video tiles, a participant list, an empty page) comes back as NOT_BOARD, so it never reaches the notes.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from agents.mathtext import plain
from board.keyframes import ink_box

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
DEFAULT_MODEL = os.environ.get("BOARD_MODEL", "qwen3-vl:4b-instruct")   # chosen in test R3 (§12)
TIMEOUT_S = 120
NOT_BOARD = "NOT_BOARD"

# No example may contain a number or formula: the models copied "95%" and "0.05" from an earlier version's examples
# onto pages that do not have them (13 Dec).
PROMPT = """This is a picture of what a lecturer shared on screen: handwriting on a tablet or a slide.
Transcribe exactly what is written, top to bottom.
- One output line for each written line.
- Write mathematics in LaTeX: \\frac{}{} for fractions, _ and ^ for indices and powers, \\sqrt{}, Greek letters by name.
- Copy numbers exactly as written. Write [unclear] for anything you cannot read; never guess.
- For a drawing or graph, write one short line in square brackets, starting with [graph: and using only numbers
  written in it.
- Add nothing that is not written: no explanation, no headings, no solution.
If the picture shows no writing or slide at all (only video tiles of people, a participant list, or an empty page),
reply with exactly NOT_BOARD."""


@dataclass
class Reading:
    text: str                 # "" when not a board or the reader failed
    reason: str | None        # None when read; else "not_board", "reader_down", "empty"
    model: str
    read_ms: float


def _post(path: str, body: dict, timeout: float) -> dict:
    request = urllib.request.Request(OLLAMA_URL + path, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def available(model: str = DEFAULT_MODEL) -> bool:
    try:
        tags = _post_get("/api/tags")
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return any(m.get("name") == model or m.get("model") == model for m in tags.get("models", []))


def _post_get(path: str) -> dict:
    with urllib.request.urlopen(OLLAMA_URL + path, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


MIN_CHARS = 3              # fewer letters and digits than this on a page say nothing (a stray "K" on a camera tile)
# Messages Google Meet, Zoom and Teams draw over the shared screen. A whole line must match.
OVERLAY = re.compile(r"\W*(?:you(?:'|’)?re sharing your screen.*|you are (?:screen sharing|presenting).*|stop (?:sharing|share|"
                     r"presenting)|trying to speak\b.*|turn on your microphone|.{1,40} is (?:presenting|sharing (?:their|your) "
                     r"screen))\W*", re.IGNORECASE)
REPEATS = 3                # the same line this often in a row is the model stuck in a loop, not writing


def clean(text: str) -> str:
    """Strip code fences and blank lines the model may add, and lines repeated in a loop; keep the line structure."""
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text.strip())
    out: list[str] = []
    for line in (line.rstrip() for line in text.splitlines()):
        if line.strip() and not OVERLAY.fullmatch(line) and out[-REPEATS + 1:] != [line] * (REPEATS - 1):
            out.append(line)
    return "\n".join(out)


def prepared(path: Path) -> bytes:
    """The picture cut to its writing, as PNG: fewer empty tokens for the model, and no second lossy copy."""
    with Image.open(path) as image:
        box = ink_box(image)
        buffer = io.BytesIO()
        (image.crop(box) if box else image).convert("RGB").save(buffer, "PNG")
    return buffer.getvalue()


# Ollama's own estimate left a third of the 4 GB card unused and ran 24 of 37 layers on the CPU (13 Dec). All layers
# on the GPU with a context that just holds one page are about twice as fast. When that does not fit (another program
# is using the GPU), the model is loaded the way Ollama chooses, and that choice is kept for RETRY_FULL_S.
FULL_GPU = {"num_gpu": 99, "num_ctx": 2560}
RETRY_FULL_S = 600
_full_after = 0.0


def _ask(body: dict, timeout: float) -> dict:
    global _full_after
    if time.monotonic() >= _full_after:
        try:
            return _post("/api/chat", {**body, "options": {**body["options"], **FULL_GPU}}, timeout)
        except urllib.error.HTTPError:                # the server answered: it is up, the model did not load
            _full_after = time.monotonic() + RETRY_FULL_S
    return _post("/api/chat", body, timeout)


def read(path: Path, model: str = DEFAULT_MODEL, timeout: float = TIMEOUT_S, prompt: str = PROMPT) -> Reading:
    """One picture -> its text. Never raises for a model problem: the board is optional (B7)."""
    image = base64.b64encode(prepared(path)).decode("ascii")
    body = {"model": model, "stream": False, "keep_alive": "30m",
            "options": {"temperature": 0, "num_predict": 700},
            "messages": [{"role": "user", "content": prompt, "images": [image]}]}
    start = time.perf_counter()
    try:
        reply = _ask(body, timeout)
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return Reading("", "reader_down", model, round((time.perf_counter() - start) * 1000))
    ms = round((time.perf_counter() - start) * 1000)
    text = clean(reply.get("message", {}).get("content", ""))
    if len(re.findall(r"[^\W_]", text)) < MIN_CHARS:
        return Reading("", "empty", model, ms)
    if NOT_BOARD in text.upper().replace(" ", "_") and len(text) < 40:
        return Reading("", "not_board", model, ms)
    return Reading(text, None, model, ms)


# Two readings of one unchanged line often differ only in LaTeX layout (\\quad, \\text{}, $, braces, \\implies or an
# arrow). Numbers, signs and words are never ignored: a corrected value or sign is a new line.
_LAYOUT = re.compile(r"\\(?:quad|qquad|text|left|right|mathrm|displaystyle|times|cdot"
                     r"|implies|Rightarrow|Longrightarrow|rightarrow|to)(?![A-Za-z])"
                     r"|\\(?:begin|end)\{[a-z*]+\}|\\[\[\](),;:! ]|\\\\|[\s{}$→⇒]")


def line_key(line: str) -> str:
    """The line without its layout, for telling a repeated line from a new one."""
    return _LAYOUT.sub("", plain(line, board=True)).replace("−", "-").replace("–", "-").lower().strip(".,;:*")


def new_lines(previous: str, current: str) -> str:
    """The lines of `current` not in `previous` (every line read so far on the page), layout ignored: what was
    added to the page. Order kept."""
    seen = {line_key(line) for line in previous.splitlines()} | {""}
    return "\n".join(line for line in current.splitlines() if line_key(line) not in seen)
