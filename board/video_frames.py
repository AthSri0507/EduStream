"""Board samples from a video file (docs/BOARD_DESIGN.md §4, uploads and recordings).

Decodes with PyAV (already used for the audio) and yields one picture every `step` media seconds, cropped to the
shared content. Decoding the 8 Feb recording (1080p, 60 fps) runs at about 2,000 frames a second here, so a
67-minute lecture takes about 2 minutes; at real-time playback it is idle most of the time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from PIL import Image

Crop = tuple[int, int, int, int]   # x, y, width, height in source pixels


def parse_crop(text: str | None) -> Crop | None:
    if not text:
        return None
    parts = [int(p) for p in text.replace(" ", "").split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0 or parts[0] < 0 or parts[1] < 0:
        raise ValueError("crop is x,y,width,height in pixels, for example 326,256,1268,668")
    return parts[0], parts[1], parts[2], parts[3]


def apply_crop(image: Image.Image, crop: Crop | None) -> Image.Image:
    if crop is None:
        return image
    x, y, w, h = crop
    return image.crop((x, y, min(x + w, image.width), min(y + h, image.height)))


def samples(path: Path, step: float = 2.0, crop: Crop | None = None, start: float = 0.0,
            limit_s: float | None = None) -> Iterator[tuple[float, Image.Image]]:
    """(media seconds, cropped picture) at start, start + step, ... Frames between samples are decoded, not
    converted."""
    import av
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        if start > 0:
            container.seek(int(start / stream.time_base), stream=stream, backward=True)
        next_t = start
        for frame in container.decode(stream):
            if frame.time is None or frame.time + 1e-6 < next_t:
                continue
            if limit_s is not None and frame.time >= start + limit_s:
                return
            yield round(next_t, 3), apply_crop(frame.to_image(), crop)
            next_t += step
            while frame.time + 1e-6 >= next_t:       # a gap in the video: skip the missed sample times
                next_t += step
