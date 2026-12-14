"""Choosing board pictures (docs/BOARD_DESIGN.md §4): pure functions, no video, no Kafka.

The source samples the board every SAMPLE_S seconds. Each sample is shrunk to a small grey picture and compared:
  * changed: more than CHANGED of the small picture differs from the last kept picture (a pointer moving changes less);
  * settled: the sample equals the one before it (nothing moved for SAMPLE_S);
  * a keyframe is a changed, settled sample. If the board keeps changing for FORCE_S without settling (slow,
    continuous writing), a keyframe is taken anyway, so a long stretch is never left without a picture.
The samples themselves are never stored; only keyframes are.

"Pages". A tablet notes app scrolls (up, down and sideways) instead of turning pages (8 Feb), and the lecturer
scrolls back to earlier work and adds to it, so a page is not a fixed sheet. `containment` says how much of what
was written in an earlier picture is still visible in a later one, wherever it moved. A keyframe that ANY later
keyframe contains is an intermediate state; the rest are final pictures, the only ones the notes and the exports
use (final_pictures). Keeping only those after the lecture was decided by the owner on 9 Dec.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

SAMPLE_S = 2.0
SMALL = (160, 90)          # the comparison picture
PIX_DIFF = 24              # a small pixel "differs" when its grey value moves by more than this
CHANGED = 0.005            # 0.5 % of the small picture
NEW_PAGE = 0.30            # more than 30 % differs: a new page or a scroll
FORCE_S = 30.0             # changing for this long without settling: take a keyframe anyway
INK_SIZE = (320, 180)      # the picture used for containment
INK_DIFF = 40              # ink: this far from the page's background grey
GROW = 2                   # strokes may land this many pixels off (at INK_SIZE) and still match
CONTAINED = 0.85           # this share of the earlier picture's ink found in the later one (K1: same page
                           # 0.86 to 1.00, different pages 0.64 or less on 8 Feb)
MIN_INK = 0.004            # a picture with less ink than this (an empty page) is never a final picture


def small(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("L").resize(SMALL, Image.BILINEAR), dtype=np.int16)


def diff(a: np.ndarray, b: np.ndarray) -> float:
    """Share of pixels that differ between two small pictures."""
    return float(np.mean(np.abs(a - b) > PIX_DIFF))


@dataclass
class Keyframe:
    t: float               # media seconds of the sample
    page: int              # 1, 2, ...: goes up on a new page or a scroll (NEW_PAGE)
    changed: float         # share of the small picture that differs from the previous keyframe
    forced: bool = False   # taken because the board never settled (FORCE_S)


class Picker:
    """Feed samples in time order; returns a Keyframe when one should be kept."""

    def __init__(self, changed: float = CHANGED, new_page: float = NEW_PAGE, force_s: float = FORCE_S):
        self.changed, self.new_page, self.force_s = changed, new_page, force_s
        self.prev: np.ndarray | None = None
        self.last_key: np.ndarray | None = None
        self.page = 0
        self.changing_since: float | None = None   # first sample that differed from the last keyframe

    def reset_reference(self) -> None:
        """After a gap (board off, window hidden): the next settled picture is kept even if it looks the same."""
        self.prev = None
        self.last_key = None
        self.changing_since = None

    def feed(self, t: float, pic: np.ndarray) -> Keyframe | None:
        prev, self.prev = self.prev, pic
        d_key = 1.0 if self.last_key is None else diff(pic, self.last_key)
        if d_key <= self.changed:
            self.changing_since = None
            return None
        if self.changing_since is None:
            self.changing_since = t
        settled = prev is not None and diff(pic, prev) <= self.changed
        forced = not settled and t - self.changing_since >= self.force_s
        if not (settled or forced):
            return None
        if self.last_key is None or d_key > self.new_page:
            self.page += 1
        self.last_key = pic
        self.changing_since = None
        return Keyframe(t=t, page=self.page, changed=round(d_key, 4), forced=forced)


# --------------------------------------------------
# Final pictures: drop the keyframes a later one contains
# --------------------------------------------------

def ink(image: Image.Image) -> np.ndarray:
    """Boolean ink mask: pixels far from the background grey (the most common value), so it works on light and
    dark pages alike. Faint ruled lines stay below INK_DIFF."""
    grey = np.asarray(image.convert("L").resize(INK_SIZE, Image.BILINEAR), dtype=np.int16)
    background = int(np.bincount(grey.ravel(), minlength=256).argmax())
    return np.abs(grey - background) > INK_DIFF


def ink_box(image: Image.Image, margin: int = 24) -> tuple[int, int, int, int] | None:
    """The part of the picture with writing on it, margin px around it (image pixels); None for a blank page."""
    mask = ink(image)
    ys, xs = mask.nonzero()
    if not len(xs):
        return None
    sx, sy = image.width / mask.shape[1], image.height / mask.shape[0]
    return (max(0, int(xs.min() * sx) - margin), max(0, int(ys.min() * sy) - margin),
            min(image.width, int((xs.max() + 1) * sx) + margin), min(image.height, int((ys.max() + 1) * sy) + margin))


def crop_path(path: Path) -> Path:
    """Where the cropped copy of a final picture goes: 0098.webp -> 0098.crop.webp."""
    return path.with_name(f"{path.stem}.crop{path.suffix}")


def _grow(mask: np.ndarray) -> np.ndarray:
    """Dilate by one pixel, so a stroke redrawn a pixel off still counts."""
    out = mask.copy()
    out[1:] |= mask[:-1]
    out[:-1] |= mask[1:]
    out[:, 1:] |= mask[:, :-1]
    out[:, :-1] |= mask[:, 1:]
    return out


def _spectra(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, int]:
    """The two Fourier transforms containment needs: of the ink, and of the ink grown by GROW pixels."""
    height, width = mask.shape
    pad = (2 * height, 2 * width)
    grown = mask
    for _ in range(GROW):
        grown = _grow(grown)
    return (np.fft.rfft2(mask.astype(np.float32), pad), np.fft.rfft2(grown.astype(np.float32), pad),
            int(mask.sum()))


def _contained(earlier: tuple, later: tuple, width: int) -> tuple[float, int, int]:
    """Best share of the earlier picture's ink found in the later one over shifts (dy, dx), |dx| <= width / 4."""
    f_ink, _, total = earlier
    _, f_grown, _ = later
    if total == 0:
        return 1.0, 0, 0
    corr = np.fft.irfft2(f_ink * np.conj(f_grown), (f_ink.shape[0], 2 * width))
    max_dx = width // 4
    cols = np.r_[0:max_dx + 1, 2 * width - max_dx:2 * width]
    part = corr[:, cols]
    y, x = np.unravel_index(int(part.argmax()), part.shape)
    dy = y if y < corr.shape[0] // 2 else y - corr.shape[0]
    dx = int(cols[x]) if cols[x] <= max_dx else int(cols[x]) - 2 * width
    return float(part[y, x]) / total, int(dy), dx


def containment(earlier: np.ndarray, later: np.ndarray) -> tuple[float, int, int]:
    """Share of `earlier`'s ink still visible in `later`, allowing for the page being scrolled up or down and
    shifted sideways (a tablet notes app does both); returns (share, dy, dx).

    Ink scrolled out of view counts as missing, so a scroll that hides earlier writing is not "contained". Strokes
    are compared GROW pixels loosely (a redrawn screen is never pixel-identical). All shifts are scored at once
    with one cross-correlation (FFT)."""
    return _contained(_spectra(earlier), _spectra(later), earlier.shape[1])


def ink_share(mask: np.ndarray) -> float:
    return float(mask.mean())


FINE = (640, 360)           # the picture used to confirm that a page is really contained
STROKE = 11                # writing is thinner than this many pixels at FINE size (a solid bar is not writing)
STROKE_DIFF = 24           # and differs from what is around it by more than this
COARSE_MIN = 0.60          # below this coarse share the fine comparison is not worth doing
FINE_GROW = 2              # strokes may land this many fine pixels off
TILES = 8                  # the fine comparison is also made in 8 x 8 parts of the picture
TILE_INK = 60              # a part with less ink than this is not judged on its own
TILE_FOUND = 0.5           # a part counts as found above this share (corrected for how full the later picture is)
TILES_FOUND = 0.90         # this share of the writing must lie in parts that were found
FIXED = 0.40               # writing at the same place in this share of the keyframes is furniture (footer, toolbar)
FIXED_MIN = 8              # ... judged only with at least this many keyframes


def strokes(image: Image.Image, size: tuple[int, int] = FINE) -> np.ndarray:
    """Ink by shape: whatever is thinner than STROKE pixels and stands out from its surroundings, dark in
    a light area (black-hat filter) or light in a dark one (top-hat), not the gaps between letters. Letters and pen strokes are; side bars, footers and the flat
    parts of photos are not, and neither are their borders."""
    grey = image.convert("L").resize(size, Image.BILINEAR)
    k = max(3, STROKE * size[0] // FINE[0] | 1)
    opened = grey.filter(ImageFilter.MinFilter(k)).filter(ImageFilter.MaxFilter(k))
    closed = grey.filter(ImageFilter.MaxFilter(k)).filter(ImageFilter.MinFilter(k))
    value = np.asarray(grey, dtype=np.int16)
    light = np.asarray(grey.filter(ImageFilter.BoxBlur(2 * k)), dtype=np.int16) > 127     # around the pixel
    return np.where(light, np.asarray(closed, dtype=np.int16) - value,
                    value - np.asarray(opened, dtype=np.int16)) > STROKE_DIFF


def _shifted(mask: np.ndarray, dy: int, dx: int) -> np.ndarray:
    out = np.zeros_like(mask)
    h, w = mask.shape
    out[max(0, dy):min(h, h + dy), max(0, dx):min(w, w + dx)] = \
        mask[max(0, -dy):min(h, h - dy), max(0, -dx):min(w, w - dx)]
    return out


def _tile_sums(mask: np.ndarray) -> np.ndarray:
    h, w = mask.shape[0] // TILES, mask.shape[1] // TILES
    return mask[:h * TILES, :w * TILES].reshape(TILES, h, TILES, w).sum((1, 3)).astype(float)


def _loose(mask: np.ndarray) -> np.ndarray:
    for _ in range(FINE_GROW):
        mask = _grow(mask)
    return mask


def really_contained(earlier: np.ndarray, later_grown: np.ndarray, dy: int, dx: int,
                     threshold: float = CONTAINED) -> bool:
    """Is the earlier picture's writing (fine mask) in the later one, moved by about (dy, dx)?

    An overall share is not enough: a full page matches almost anything, and two slides share their title and layout.
    So the share is also taken part by part, minus what a page that full would match by chance, and parts holding
    TILES_FOUND of the writing must each be found."""
    total = int(earlier.sum())
    if total == 0:
        return True
    share, best = max(((float((earlier & moved).sum()) / total, (y, x))
                       for y in range(dy - 2, dy + 3) for x in range(dx - 2, dx + 3)
                       for moved in [_shifted(later_grown, y, x)]), key=lambda s: s[0])
    if share < threshold:
        return False
    moved = _shifted(later_grown, *best)
    ink_in, hit = _tile_sums(earlier), _tile_sums(earlier & moved)
    full = _tile_sums(moved) / ((earlier.shape[0] // TILES) * (earlier.shape[1] // TILES))
    judged = ink_in >= TILE_INK
    if not judged.any():
        return True
    corrected = (hit[judged] / ink_in[judged] - full[judged]) / np.maximum(1 - full[judged], 0.05)
    return float(ink_in[judged][corrected >= TILE_FOUND].sum() / ink_in[judged].sum()) >= TILES_FOUND


@dataclass
class Page:
    """What final_pictures needs of one keyframe; small, so a long lecture's pictures are never all in memory."""
    fine: np.ndarray
    coarse: np.ndarray
    ink: float

    @classmethod
    def of(cls, image: Image.Image) -> "Page":
        return cls(strokes(image), strokes(image, INK_SIZE), ink_share(ink(image)))


def final_pictures(pages: list[Page], min_ink: float = MIN_INK) -> list[bool]:
    """For keyframes in time order: True where the keyframe is a final state, i.e. no LATER keyframe contains it
    (the lecturer may scroll back to an earlier page and add to it), and it has some writing on it (MIN_INK).

    Two steps: one cross-correlation on small pictures finds where the page moved to, then really_contained confirms
    it on finer ones. Until 13 Dec only the first step existed; on typed slides it deleted most of them, because
    solid bars counted as writing (docs/BOARD_DESIGN.md §12)."""
    fine, coarse = [p.fine for p in pages], [p.coarse for p in pages]
    if len(pages) >= FIXED_MIN:
        for masks in (fine, coarse):
            fixed = _grow(np.mean(masks, axis=0) > FIXED)
            for i, mask in enumerate(masks):
                rest = mask & ~fixed
                if rest.mean() >= min_ink / 4:         # a page that is nothing but fixed writing keeps it
                    masks[i] = rest
    later = [(None, _spectra(mask)[1].astype(np.complex64), 0) for mask in coarse]
    finals = []
    for i, page in enumerate(pages):
        if page.ink < min_ink:
            finals.append(False)
            continue
        contained, own = False, _spectra(coarse[i])
        for j in range(i + 1, len(pages)):
            share, dy, dx = _contained(own, later[j], INK_SIZE[0])
            if share >= COARSE_MIN and really_contained(fine[i], _loose(fine[j]), 2 * dy, 2 * dx):
                contained = True
                break
        finals.append(not contained)
    return finals


def same_page_later(earlier: Image.Image, later: Image.Image) -> bool:
    """The backlog rule's question for one pair: does `later` still show everything `earlier` shows?"""
    share, dy, dx = containment(strokes(earlier, INK_SIZE), strokes(later, INK_SIZE))
    return share >= COARSE_MIN and really_contained(strokes(earlier), _loose(strokes(later)), 2 * dy, 2 * dx)
