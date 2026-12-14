"""Board slots (docs/BOARD_DESIGN.md §4-5): the source's side of the board.

Every 10 s slot (the same slots as the audio chunks) becomes one frame.v1 record: "same", "keyframe" (the picture is
saved under data/frames/<video_id>/<slot>.webp and the record carries its path and SHA-256), or why there is no
picture ("off", "hidden", "minimised", "closed"). The 2 s samples are compared in memory and never stored.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PIL import Image

from board import keyframes as kf
from common.config import FRAMES_DIR, ROOT

SAVE_WIDTH = 1280
NO_PICTURE = ("off", "hidden", "minimised", "closed")
MAX_WAITING = 3            # someone flicking through slides: only the newest pictures are kept


def save_picture(image: Image.Image, path: Path) -> tuple[str, int, int]:
    """WebP, at most SAVE_WIDTH wide; returns (sha256, width, height). Written to a temporary name first, so a
    reader never sees half a file."""
    if image.width > SAVE_WIDTH:
        image = image.resize((SAVE_WIDTH, round(image.height * SAVE_WIDTH / image.width)), Image.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    image.convert("RGB").save(tmp, "WEBP", quality=80, method=4)
    tmp.replace(path)
    return hashlib.sha256(path.read_bytes()).hexdigest(), image.width, image.height


def relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


class SlotMaker:
    """Feeds one lecture's samples to the keyframe picker and turns each slot into frame.v1 fields."""

    def __init__(self, video_id: str, frames_dir: Path = FRAMES_DIR, slot_s: float = 10.0,
                 picker: kf.Picker | None = None) -> None:
        self.video_id, self.slot_s = video_id, slot_s
        self.dir = frames_dir / video_id
        self.picker = picker or kf.Picker()
        self.last_state: str | None = None
        self.waiting: list[tuple[kf.Keyframe, Image.Image]] = []    # settled pictures not sent yet (MAX_WAITING)

    def slot(self, k: int, samples: list[tuple[float, Image.Image]], state: str | None = None) -> dict:
        """Slot k from its samples (media seconds in [k * slot_s, (k + 1) * slot_s)). `state` overrides with a
        no-picture reason (live capture). 

        A record carries one picture. Several keyframes in one slot are usually one page being written, so the
        last one is sent. When it does not show what the earlier one showed (two slides in ten seconds), the
        earlier is sent now and the later in the next slot."""
        start = round(k * self.slot_s, 3)
        if state in NO_PICTURE or not samples:
            self.picker.reset_reference()          # after a gap, the next settled picture is kept again
            self.last_state = state or "same"
            return {"slot": k, "t": start, "state": state or "same"}
        for t, image in samples:
            found = self.picker.feed(t, kf.small(image))
            if found is None:
                continue
            if self.waiting and kf.same_page_later(self.waiting[-1][1], image):
                self.waiting.pop()
            self.waiting = (self.waiting + [(found, image)])[-MAX_WAITING:]
        key, key_image = self.waiting.pop(0) if self.waiting else (None, None)
        self.last_state = "keyframe" if key else "same"
        if key is None:
            return {"slot": k, "t": start, "state": "same"}
        path = self.dir / f"{k:04d}.webp"
        sha, width, height = save_picture(key_image, path)
        return {"slot": k, "t": round(key.t, 3), "state": "keyframe", "page": key.page, "path": relative(path),
                "sha256": sha, "width": width, "height": height, "changed": key.changed, "forced": key.forced}
