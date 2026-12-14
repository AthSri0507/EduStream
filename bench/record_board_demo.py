"""A 3 to 5 minute video of the board feature (docs/BOARD_DESIGN.md), recorded from the real dashboard while the real
pipeline plays the 8 Feb lecture with its board (lecture_source --with-board). Nothing on screen is staged: the
captions at the top say what is happening, and long waits are fast-forwarded and marked ("60x").

Blocks:
  1. In class, before the class: the "Read the board" switch, off by default, with its note (only for a shared
     screen: slides or writing on a tablet), where the class is open, and trimming the picture.
  2. The class starts: the live notes beside word for word, board pictures appearing at their time.
  3. Fast-forward to the end of the lecture and the finished notes.
  4. Revise: board pictures inside the topics that use them; the full picture; word for word with the pictures.
  5. Export: "Include board pictures", the PDF downloaded with the dashboard's own button.

Needs the pipeline running on an empty database (reset.ps1 -Force, then start_all.ps1) and Ollama with
the model of board/reader.py. Uses one lecture's Groq quota. Dev only (playwright, imageio-ffmpeg).

    .venv\\Scripts\\python -m bench.record_board_demo --video-id hypothesis_board_1210
Output: data/recordings/board_<date>/board_demo.mp4, chapters.md, the exported notes, record.log.
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import time
from datetime import date
from pathlib import Path

from playwright.async_api import async_playwright

from bench.record_demo import PY, URL, Demo, Recorder, finished, one, wait_http
from common.config import ROOT

VIEW = {"width": 1600, "height": 960}
LECTURE = ROOT / "8th February Hypothesis Testing.mkv"
CROP = "326,256,1268,668"         # the shared iPad screen inside the Meet recording (no meeting bar or tiles)


async def click_text(d: Demo, text: str, exact: bool = True, timeout: int = 10_000) -> bool:
    try:
        await d.page.get_by_text(text, exact=exact).first.click(timeout=timeout)
        await asyncio.sleep(1.5)
        return True
    except Exception as exc:  # noqa: BLE001 - keep recording
        d.log(f"click {text!r} failed: {exc!r}")
        return False


async def nav(d: Demo, name: str) -> None:
    try:
        await d.page.get_by_role("link", name=name).first.click(timeout=10_000)
    except Exception:          # noqa: BLE001 - the top navigation renders links or tabs depending on width
        await click_text(d, name)
    await asyncio.sleep(3)


async def layout(d: Demo, name: str) -> None:
    try:
        await d.page.locator(".st-key-layout button", has_text=name).first.click(timeout=10_000)
        await asyncio.sleep(2.5)
    except Exception as exc:  # noqa: BLE001
        d.log(f"layout {name} failed: {exc!r}")


async def slider(d: Demo, key: str, low: int, high: int) -> None:
    """Move a range slider's two thumbs with the keyboard (1 % per arrow press), like a person dragging them."""
    try:
        thumbs = d.page.locator(f".st-key-{key} input[type='range']")     # Streamlit 1.65: react-aria inputs
        await thumbs.nth(0).focus()
        for _ in range(low):
            await d.page.keyboard.press("ArrowRight")
            await asyncio.sleep(0.05)
        await thumbs.nth(1).focus()
        for _ in range(100 - high):
            await d.page.keyboard.press("ArrowLeft")
            await asyncio.sleep(0.05)
        await asyncio.sleep(2.5)
    except Exception as exc:  # noqa: BLE001
        d.log(f"slider {key} failed: {exc!r}")


async def realtime(d: Demo) -> None:
    """After a fast-forward: wait for the recorder's next frame, so what follows is filmed at 1x."""
    n = len(d.rec.frames)
    while len(d.rec.frames) == n:
        await asyncio.sleep(0.2)


async def scroll_words(d: Demo, steps: int, dy: int = 260, pause: float = 1.4) -> None:
    """Scroll the word for word panel (its own scroll box)."""
    box = d.page.locator(".st-key-wfw_text").first
    try:
        b = await box.bounding_box()
        await d.scroll(int(b["x"] + b["width"] / 2), int(b["y"] + b["height"] / 2), steps, dy, pause)
    except Exception as exc:  # noqa: BLE001
        d.log(f"scroll words failed: {exc!r}")


async def script(d: Demo, video_id: str, title: str) -> None:
    page = d.page
    d.chapter("The board in EduStream")
    d.caption("EduStream can now read <b>the board</b>: what the lecturer writes or shows on the shared screen. "
              "This video plays the 8 Feb Hypothesis Testing class (handwriting on an iPad, shared in Meet).")
    await d.hold(7)

    d.chapter("1. Read the board: off by default")
    d.caption("In class, before the class: <b>Read the board</b> is a switch, off by default, with a note on when "
              "to use it")
    await d.hold(5)
    try:
        await page.locator(".st-key-board_on label").first.click(timeout=10_000)
    except Exception as exc:  # noqa: BLE001
        d.log(f"board switch failed: {exc!r}")
    await asyncio.sleep(3)
    d.caption("On: choose where the class is open (here a stand-in Meet showing a frame of the 8 Feb class)")
    await d.select("board_where", "Meet")
    await d.scroll(800, 600, 2, dy=300, pause=1.5)
    await d.hold(4)
    d.caption("Trim the picture to the shared screen, so the meeting bar, names and faces are never stored")
    await slider(d, "board_lr", 17, 83)
    await slider(d, "board_tb", 26, 88)
    await d.scroll(800, 600, 2, dy=300, pause=1.5)
    await d.hold(6)
    d.caption("During the class a line says if the class gets hidden or minimised (here the class is a recording, "
              "so the source reads its picture instead)")
    await d.hold(5)
    await d.to_top()
    try:
        await page.locator(".st-key-board_on label").first.click(timeout=10_000)
    except Exception:  # noqa: BLE001
        pass
    await asyncio.sleep(2)

    d.chapter("2. The class starts")
    d.caption(f"Terminal: <b>python -m producer.lecture_source --file \"8th February Hypothesis Testing.mkv\" "
              f"--with-board --board-crop {CROP}</b>: the recording's picture is cut into the same 10 s slots as "
              "its sound")
    source = subprocess.Popen([PY, "-m", "producer.lecture_source", "--file", str(LECTURE), "--video-id", video_id,
                               "--title", title, "--with-board", "--board-crop", CROP], cwd=ROOT,
                              stdout=open(d.folder / "source.log", "w", encoding="utf-8"), stderr=subprocess.STDOUT)
    await d.hold(8)
    d.caption("Waiting for the first notes (about 2 minutes after the start)", 16)
    await d.until("first notes", lambda c: one(c, "SELECT COUNT(*) FROM live_updates WHERE video_id = ?",
                                               video_id) >= 1, 420)
    d.caption("The first notes are in", 1)
    await realtime(d)
    await page.reload()
    await asyncio.sleep(6)
    await layout(d, "Notes and word for word")
    d.caption("Live: the notes beside <b>word for word</b>. A board picture appears where it was written; the text "
              "read from it goes to the notes along with what was said.")
    await d.hold(10)
    d.caption("Waiting for more of the lecture", 30)
    await d.until("6 minutes of notes", lambda c: one(c, "SELECT COALESCE(MAX(media_end), 0) FROM live_updates"
                                                         " WHERE video_id = ?", video_id) >= 1150, 1500)
    d.caption("", 1)
    await realtime(d)
    d.caption("19 minutes in: the board at 18:40 (z = (S - μ)/σ, α = 0.05) is in word for word, read on this "
              "laptop by a small vision model, no tokens", 1)
    await scroll_words(d, 4, dy=-300, pause=1.6)
    await d.hold(10)

    d.chapter("3. The rest of the class")
    d.caption("Fast-forwarding to the end of the 67-minute class", 90)
    await d.until("lecture finished", lambda c: finished(c, video_id), 5400)
    source.wait(timeout=60)
    d.caption("The class is finished", 1)
    await realtime(d)
    await asyncio.sleep(3)

    d.chapter("4. Revise: the board in the notes")
    await nav(d, "Revise")
    await layout(d, "Notes only")
    d.caption("Revise: each topic shows the board pictures its notes use, the final state of each page, under "
              "the note that used it. Earlier half-written states were deleted after the class.")
    await d.scroll(700, 600, 6, dy=420, pause=1.8)
    await d.hold(4)
    try:
        fig = page.locator("figure.board img").first
        await fig.scroll_into_view_if_needed(timeout=10_000)
        await asyncio.sleep(2)
        d.caption("A click opens the full picture", 1)
        async with page.context.expect_page(timeout=15_000) as opened:
            await fig.click()
        big = await opened.value
        await big.wait_for_load_state()
        await big.set_viewport_size(VIEW)
        d.page = d.rec.page = big
        await asyncio.sleep(5)
        d.page = d.rec.page = page
        await big.close()
    except Exception as exc:  # noqa: BLE001
        d.log(f"open picture failed: {exc!r}")
    await layout(d, "Notes and word for word")
    d.caption("Word for word keeps every board picture at its time, next to what was said")
    await scroll_words(d, 8, dy=320, pause=1.5)
    await d.hold(3)

    d.chapter("5. Export with the board")
    d.caption("Export notes: <b>Include board pictures</b> (on by default). Pictures are cropped and compressed, "
              "so the PDF stays small.")
    await d.to_top()
    try:
        await page.get_by_text("Export notes").first.click(timeout=10_000)
        await asyncio.sleep(3)
        async with page.expect_download(timeout=120_000) as dl:
            await page.get_by_role("button", name="PDF").first.click()
        download = await dl.value
        target = d.folder / download.suggested_filename
        await download.save_as(target)
        d.log(f"pdf saved {target} ({target.stat().st_size / 1e6:.2f} MB)")
        d.caption(f"The PDF with board pictures: {target.stat().st_size / 1e6:.1f} MB")
        await d.hold(6)
        await page.keyboard.press("Escape")
    except Exception as exc:  # noqa: BLE001
        d.log(f"export failed: {exc!r}")
    d.caption("")
    await d.hold(2)


async def main_async(args) -> int:
    folder = ROOT / "data" / "recordings" / f"board_{date.today():%Y-%m-%d}"
    folder.mkdir(parents=True, exist_ok=True)
    logf = open(folder / "record.log", "a", encoding="utf-8")

    def log(text: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {text}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    if not wait_http(URL, 120):
        log("dashboard not reachable")
        return 2
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        context = await browser.new_context(viewport=VIEW, accept_downloads=True, color_scheme="light")
        page = await context.new_page()
        await page.goto(URL)
        await asyncio.sleep(8)
        rec = Recorder(page, folder, log)
        d = Demo(page, rec, folder, log)
        task = asyncio.create_task(rec.run())
        try:
            await script(d, args.video_id, args.title)
        finally:
            rec.stop()
            await task
            await browser.close()
    rec.encode(folder / "board_demo.mp4")
    (folder / "chapters.md").write_text("\n".join(f"- {int(t // 60):02d}:{int(t % 60):02d} {name}"
                                                  for t, name in d.chapters) + "\n", encoding="utf-8")
    log(f"video {folder / 'board_demo.mp4'} ({rec.video_t / 60:.1f} min)")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--video-id", default="hypothesis_board_1210")
    parser.add_argument("--title", default="Hypothesis testing (with the board)")
    return asyncio.run(main_async(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
