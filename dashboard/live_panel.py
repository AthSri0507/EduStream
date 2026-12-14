"""Live class control (In class page, docs/UI_DESIGN.md §4): the "Join a live class" card on the landing, and the
recorder bar with Stop class while a class is recorded. Records an online class (Zoom, Meet, Teams) this laptop has joined.

The recording is producer/live_source.py in its own minimised window (scripts/run_component.ps1, pid file
run/pids/live.pid, so stop_all.ps1 and kill.ps1 -Name live reach it), and it keeps going if the dashboard reloads.
Start hands its options over in run/live/<video_id>.json (titles with spaces and symbols survive). Stop writes
run/lectures/<video_id>.stop: the source ends the lecture cleanly (flush, then the Note Agent finishes the notes).
The status comes from the source's state file, rewritten every 10 s chunk.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time

import streamlit as st

from common.config import ROOT, load
from producer.lecture_source import STATE_DIR, active_lectures
from producer.live_source import free_video_id

REQUEST_DIR = ROOT / "run" / "live"
PID_FILE = ROOT / "run" / "pids" / "live.pid"
RUNNER = ROOT / "scripts" / "run_component.ps1"
FRESH_S = 30                         # a state file older than this: the source is gone
FINISHED_SHOWN_S = 300


@st.cache_data(ttl=60, show_spinner=False)
def audio_devices() -> dict:
    """Asked of a child process: the dashboard's own threads never load Windows audio (COM)."""
    out = subprocess.run([sys.executable, "-m", "producer.live_source", "--list-devices", "--json"], cwd=ROOT,
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    lines = [ln for ln in out.stdout.splitlines() if ln.startswith("{")]
    return json.loads(lines[-1]) if lines else {"speakers": [], "default_speaker": None, "mics": [], "default_mic": None}


def latest_live() -> dict | None:
    """The newest live lecture's state (run/lectures/*.json with item_id "live")."""
    best = None
    for path in STATE_DIR.glob("*.json"):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if state.get("item_id") == "live" and (best is None or state.get("updated_ts", 0) > best.get("updated_ts", 0)):
            best = state
    return best


def phase(state: dict | None, now_ms: int) -> str:
    """idle | recording | stopping | finished"""
    if state is None:
        return "idle"
    age = (now_ms - state.get("updated_ts", 0)) / 1000
    if state.get("status") == "active" and age < FRESH_S:
        return "stopping" if (STATE_DIR / f"{state['video_id']}.stop").exists() else "recording"
    if state.get("status") == "flushed" and age < FINISHED_SHOWN_S:
        return "finished"
    return "idle"


@st.cache_data(ttl=5, show_spinner=False)
def open_windows() -> list[dict]:
    """The open windows ({hwnd, title}) for "Read the board": EduStream's own browser tab and the consoles of
    EduStream's parts (titled "edustream-<part>" by scripts/start_all.ps1) are left out."""
    try:
        from board import window_capture
        browsers = ("Chrome", "Edge", "Firefox", "Brave", "Opera")
        return [w for w in window_capture.list_windows()
                if not ("EduStream" in w["title"] and any(b in w["title"] for b in browsers))
                and not w["title"].lower().startswith("edustream-")]
    except OSError:
        return []


BOARD_TIP = ("Use this only when the lecturer shares their screen: slides, or writing on a tablet. It doesn't read "
             "a whiteboard filmed by a camera, and it is off by default.")
BOARD_HINT = "Open the class on its own, not as a tab beside EduStream, or side by side with it. Don't minimise it."


def board_picker() -> dict | None:
    """"Read the board" (docs/BOARD_DESIGN.md §7a), above the Start button: off by default. On: choose where the
    class is open and trim the picture to the shared screen. Returns {hwnd, title, box} or None."""
    on = st.toggle("Read the board", key="board_on", help=BOARD_TIP)
    st.caption(BOARD_TIP if not on else BOARD_HINT)
    if not on:
        return None
    choices = open_windows()
    if not choices:
        st.warning("No open class found. Open the class first, then turn this on again.")
        return None
    by_title = {w["title"]: w for w in choices}
    title = st.selectbox("Where the class is open", list(by_title), key="board_where")
    chosen = by_title[title]
    left, right = st.slider("Keep from left to right", 0, 100, (0, 100), key="board_lr", format="%d%%")
    top, bottom = st.slider("Keep from top to bottom", 0, 100, (0, 100), key="board_tb", format="%d%%")
    if right - left < 10 or bottom - top < 10:
        st.warning("Keep at least a tenth of the picture.")
        return None
    box = (left / 100, top / 100, right / 100, bottom / 100)
    try:
        from board import window_capture
        problem = window_capture.state(chosen["hwnd"], title)
        picture = None if problem else window_capture.grab(chosen["hwnd"])
    except OSError:
        problem, picture = None, None
    if problem:                  # a minimised class draws nothing: say so instead of showing a black picture
        from dashboard.status import BOARD_LINES
        st.warning(BOARD_LINES[problem], icon=":material/visibility_off:")
    elif picture is not None:
        st.image(window_capture.crop_fraction(picture, box), caption="What EduStream will read: trim it to the "
                 "shared screen, without names or faces.", width="stretch")
    return {"hwnd": chosen["hwnd"], "title": title, "box": ",".join(f"{v:.3f}" for v in box)}


def set_board(video_id: str, on: bool) -> None:
    """The switch during the class: a file the recorder checks every 2 s."""
    off = STATE_DIR / f"{video_id}.board_off"
    if on:
        off.unlink(missing_ok=True)
    else:
        off.touch()


def start(title: str, device: str | None, with_mic: bool, board: dict | None = None) -> str:
    settings = load()
    title = title.strip() or f"Live lecture {time.strftime('%d %b %H:%M')}"
    video_id = free_video_id(title, settings.partitions, active_lectures(int(time.time() * 1000)))
    REQUEST_DIR.mkdir(parents=True, exist_ok=True)
    request = REQUEST_DIR / f"{video_id}.json"
    request.write_text(json.dumps({"video_id": video_id, "title": title[:120], "device": device,
                                   "with_mic": "" if with_mic else None,
                                   "board_window": board["hwnd"] if board else None,
                                   "board_title": board["title"] if board else None,
                                   "board_box": board["box"] if board else None}, ensure_ascii=False),
                       encoding="utf-8")
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 7                                  # minimised, not focused
    proc = subprocess.Popen(["powershell.exe", "-ExecutionPolicy", "Bypass", "-File", str(RUNNER), "-Name", "live",
                             "-Module", "producer.live_source",
                             "-ModuleArgs", f"--request {request.relative_to(ROOT).as_posix()}"],
                            cwd=ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=info)
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(proc.pid))
    st.session_state["live_started"] = (video_id, time.time())
    st.session_state["follow_live"] = video_id            # app.py opens its notes once its first chunk is stored
    return video_id


def stop(video_id: str) -> None:
    (STATE_DIR / f"{video_id}.stop").touch()


def live_phase(now_ms: int | None = None) -> str:
    """idle | starting | failed | recording | stopping | finished, for this session's view of the recorder."""
    now = phase(latest_live(), now_ms or int(time.time() * 1000))
    started = st.session_state.get("live_started")
    if now == "idle" and started and time.time() - started[1] < 60:
        return "starting"
    if now == "idle" and started and time.time() - started[1] < 600:
        return "failed"
    return now


def sound_level(dbfs_value: float) -> float:
    """0..1 for the sound bar: -60 dBFS (silence) to -10 dBFS (loud speech)."""
    return min(1.0, max(0.0, (dbfs_value + 60) / 50))


@st.fragment(run_every="2s")
def recorder_bar() -> None:
    """Above the live notes: Stop class while this laptop records (sound warnings are in the status row, once).
    Reruns the page when the phase changes, so In class switches between the landing and the live notes."""
    now = live_phase()
    if st.session_state.get("live_phase") not in (None, now):
        st.session_state["live_phase"] = now
        st.rerun(scope="app")
    st.session_state["live_phase"] = now
    state = latest_live()
    if now == "starting":
        st.info("Starting: the recording begins at the next 30-second mark.", icon=":material/hourglass_top:")
    elif now == "stopping":
        st.info("Stopping: the last notes are written in about 30 s, then the class is finished.",
                icon=":material/hourglass_bottom:")
    elif now == "recording" and state:
        with st.container(horizontal=True, vertical_alignment="center"):
            minutes = (state.get("last_chunk_sent", -1) + 1) * 10 / 60
            st.markdown(f"**Recording** {state.get('title', state['video_id'])}  \n"
                        f":gray[{minutes:.1f} min so far]")
            level = state.get("level_dbfs")
            if level is not None:                         # moves every 10 s: the page is alive before the first notes
                st.progress(sound_level(level), text="Sound level", width=220)
            if state.get("board_state") is not None:          # only when the class started with the board on
                on = not (STATE_DIR / f"{state['video_id']}.board_off").exists()
                st.toggle("Read the board", value=on, key=f"board_live_{state['video_id']}",
                          on_change=lambda vid=state["video_id"]: set_board(
                              vid, st.session_state[f"board_live_{vid}"]))
            with st.container(key="act_stop", width="content"):
                st.button("Stop class", type="primary", icon=":material/stop_circle:", on_click=stop,
                          args=(state["video_id"],), key="live_stop")


def finished_banner() -> str | None:
    """The title of a class this laptop recorded that finished in the last 5 minutes, for the landing's banner."""
    state = latest_live()
    return state.get("title", state["video_id"]) if phase(state, int(time.time() * 1000)) == "finished" else None


def join_form() -> None:
    """The "Join a live class" card on the In class landing."""
    if live_phase() == "failed":
        st.error("The last live class did not start. Is EduStream running on this laptop (scripts\\start_all.ps1)? "
                 "The minimised 'edustream-live' console on the taskbar says why.")
    devices = audio_devices()
    board = board_picker()
    with st.form("live_start", border=False):
        title = st.text_input("Title", placeholder="e.g. DBMS · Unit 3", max_chars=120)
        speakers = devices["speakers"]
        device = st.selectbox("Record what plays on", speakers,
                              index=speakers.index(devices["default_speaker"])
                              if devices["default_speaker"] in speakers else 0,
                              help="Where this laptop plays the meeting's sound (speaker or headphones)")
        with_mic = st.checkbox("Also record my microphone", help="Tick this if you are the lecturer on this laptop: "
                                                                  "Zoom, Meet and Teams don't play your own voice back")
        with st.container(key="act_start"):
            go = st.form_submit_button("Start class", type="primary", icon=":material/radio_button_checked:",
                                       width="stretch", disabled=not speakers)
    if go:
        try:
            start(title, device, with_mic, board)
            st.rerun(scope="app")
        except SystemExit as exc:                          # every partition busy (S1)
            st.error(str(exc))
    st.caption("Join the class in Zoom, Meet or Teams on this laptop first. The first notes appear about 2 minutes "
               "after it starts.")
