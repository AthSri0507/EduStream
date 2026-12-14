"""The board (docs/BOARD_DESIGN.md): keyframes, final pictures, slots, the reader's text, the Note Agent's hold and
commit, the sink, the dashboard's choice of pictures, the export and the status line. No Kafka, no model."""

import json
import sqlite3

import numpy as np
import pytest
from PIL import Image, ImageDraw

from agents.note_agent import BoardHeld
from agents.notebook import BOARD_TAG, Memory, board_chunks, with_board
from board import keyframes as kf
from board import reader
from board.slots import SlotMaker
from common import schemas
from dashboard import board_view, export, status
from storage.db_sink import apply_record

DARK = (40, 40, 44)


def page(lines: list[str], shift: int = 0, size=(640, 360)) -> Image.Image:
    """A dark notes page with light handwriting-like text, scrolled up by `shift` pixels."""
    im = Image.new("RGB", size, DARK)
    d = ImageDraw.Draw(im)
    for i, text in enumerate(lines):
        d.text((30, 30 + i * 40 - shift), text, fill=(235, 235, 235), font_size=28)
    return im


# ----------------------------------------------------------------------------------------------- keyframes
def test_a_keyframe_is_kept_only_when_the_board_changed_and_then_settled():
    p = kf.Picker()
    a, b = kf.small(page(["alpha = 0.05"])), kf.small(page(["alpha = 0.05", "z = (S - mu) / sigma"]))
    assert p.feed(0, a) is None                    # first sample: nothing to compare with yet
    assert p.feed(2, a).page == 1                  # settled: kept
    assert p.feed(4, a) is None                    # unchanged
    assert p.feed(6, b) is None                    # changed, still moving
    key = p.feed(8, b)
    assert key and key.t == 8 and key.page == 1 and not key.forced


def test_a_board_that_never_settles_still_gives_a_keyframe_after_force_s():
    p = kf.Picker(force_s=10)
    rng = np.random.default_rng(0)                                   # a different picture every sample
    frames = [kf.small(Image.fromarray(rng.integers(0, 255, (90, 160), dtype=np.uint8))) for _ in range(12)]
    keys = [p.feed(i * 2.0, f) for i, f in enumerate(frames)]
    forced = [k for k in keys if k is not None and k.forced]
    assert forced and forced[0].t >= 10


def test_a_scrolled_page_still_contains_what_was_written_but_a_new_page_does_not():
    first = kf.ink(page(["Recall H0 and H1", "Type I error", "alpha = 0.05"]))
    scrolled_more = kf.ink(page(["Recall H0 and H1", "Type I error", "alpha = 0.05", "Type II error"], shift=40))
    other = kf.ink(page(["A potato wafer company", "454 g bags"]))
    assert kf.containment(first, scrolled_more)[0] >= kf.CONTAINED
    assert kf.containment(first, other)[0] < kf.CONTAINED


def test_final_pictures_drop_states_a_later_picture_contains_and_empty_pages():
    states = [page(["H0: mu = 100"]), page(["H0: mu = 100", "t = 2.284"]), page([]), page(["new page", "df = 11"])]
    finals = kf.final_pictures([kf.Page.of(s) for s in states])
    assert finals == [False, True, False, True]


def slide(title: str, lines: list[str], bars: bool = True) -> Image.Image:
    """A typed slide as a recording shows it: white, black side bars, a blue footer."""
    im = Image.new("RGB", (640, 360), "white")
    d = ImageDraw.Draw(im)
    if bars:
        d.rectangle((0, 0, 79, 359), fill="black")
        d.rectangle((560, 0, 639, 359), fill="black")
    d.rectangle((80, 345, 559, 359), fill=(0, 32, 96))
    d.text((100, 30), title, fill="black", font_size=30)
    for i, text in enumerate(lines):
        d.text((110, 90 + i * 32), text, fill="black", font_size=20)
    return im


def test_typed_slides_with_side_bars_and_a_shared_footer_are_all_kept():
    """13 Dec: solid bars counted as writing, so 27 of 30 slides of a real lecture would have been deleted."""
    slides = [slide("Welcome", ["slides to follow along"]), slide("Type casts", ["float(3) gives 3.0"]),
              slide("Strings", ["letters, digits and spaces", "joined with a plus sign", "repeated with a star"]),
              slide("Loops", ["while needs a counter", "for walks through a range", "break leaves the loop",
                              "range(7, 10) gives 7, 8, 9", "the last value is left out"])]
    growing = slide("Strings", ["letters, digits and spaces"])
    finals = kf.final_pictures([kf.Page.of(s) for s in [slides[0], slides[1], growing, slides[2], slides[3]]])
    assert finals == [True, True, False, True, True]


def test_two_slides_in_one_slot_are_both_sent(tmp_path):
    maker = SlotMaker("lec", frames_dir=tmp_path)
    a, b = slide("Type casts", ["float(3) gives 3.0"]), slide("Loops", ["while needs a counter", "break leaves"])
    first = maker.slot(0, [(0.0, a), (2.0, a), (4.0, b), (6.0, b), (8.0, b)])
    second = maker.slot(1, [(10.0, b), (12.0, b)])
    third = maker.slot(2, [(20.0, b)])
    assert (first["state"], second["state"], third["state"]) == ("keyframe", "keyframe", "same")
    assert first["t"] == 2.0 and second["t"] == 6.0 and first["sha256"] != second["sha256"]


# ----------------------------------------------------------------------------------------------- slots
def test_slots_save_only_keyframes_and_carry_path_and_hash(tmp_path):
    maker = SlotMaker("lec", frames_dir=tmp_path)
    a = page(["alpha = 0.05"])
    s0 = maker.slot(0, [(0.0, a), (2.0, a), (4.0, a)])
    s1 = maker.slot(1, [(10.0, a), (12.0, a)])
    s2 = maker.slot(2, [], state="minimised")
    assert s0["state"] == "keyframe" and s0["page"] == 1 and len(s0["sha256"]) == 64
    assert (tmp_path / "lec" / "0000.webp").is_file()
    assert s1 == {"slot": 1, "t": 10.0, "state": "same"} and s2["state"] == "minimised"
    for fields in (s0, s1, s2):
        schemas.validate("frame.v1", {"schema": "frame.v1", "type": "slot", "video_id": "lec",
                                      "session_start": 0, "event_ts": 0, **fields})


# ----------------------------------------------------------------------------------------------- reader
def test_new_lines_are_the_lines_not_read_before_on_that_page():
    before = "H_0: \\mu = 100\nH_a: \\mu > 100"
    after = "H_0: \\mu = 100\nH_a:  \\mu > 100\nt = \\frac{106 - 100}{9.1/\\sqrt{12}}"
    assert reader.new_lines(before, after) == "t = \\frac{106 - 100}{9.1/\\sqrt{12}}"


def test_clean_strips_fences_and_blank_lines():
    assert reader.clean("```latex\n\\alpha = 0.05\n\n z \n```") == "\\alpha = 0.05\n z"


# ----------------------------------------------------------------------------------------------- note agent
def test_board_lines_join_the_transcript_after_the_speech_of_their_slot():
    chunks = [{"chunk_id": k, "start_time": k * 10.0, "end_time": k * 10.0 + 10, "text": f"said {k}"}
              for k in range(3)]
    merged = with_board(chunks, [{"slot": 1, "t": 14.0, "text": "z = 1.96\nalpha = 0.05"}])
    assert [c["chunk_id"] for c in merged] == [0, 1, 1.5, 2]
    assert merged[2]["text"] == BOARD_TAG + "z = 1.96 ; alpha = 0.05"
    capped = board_chunks([{"slot": 1, "t": 14.0, "text": "x" * 50}, {"slot": 2, "t": 20.0, "text": "y" * 50}], 60)
    assert len(capped) == 2 and capped[1]["text"].endswith("y" * 10)


def test_held_board_records_commit_only_as_a_done_prefix():
    held = BoardHeld()
    held.add(10, None)                                              # "same": done at once
    held.add(11, {"video_id": "lec", "slot": 3, "t": 31.0, "text": "z"})
    held.add(12, None)
    assert held.commit_offset() == 11                               # stops at the unused text
    assert [r["slot"] for r in held.take("lec", 90.0)] == [3]
    held.finish("lec")
    assert held.commit_offset() == 13


def test_memory_rebuilds_the_board_used_from_notes_v3():
    m = Memory("lec")
    m.apply_update({"update_index": 0, "transcript": [], "elements": [], "media_end": 90.0, "window_starts": [0],
                    "board": [{"slot": 3, "t": 31.0, "text": "z = 1.96"}]})
    assert m.board_used == {3} and m.board_items(90.0)[0]["text"] == "z = 1.96"


# ----------------------------------------------------------------------------------------------- sink
@pytest.fixture()
def conn(tmp_path):
    from storage.db import connect_writer
    c = connect_writer(tmp_path / "t.db")
    yield c
    c.close()


def put(conn, topic, payload, offset):
    return apply_record(conn, topic, json.dumps(payload).encode(), 0, offset, b"lec", 1, 30000)


def board_slot(slot, path=None, text="", reason=None):
    return {"schema": "board.v1", "type": "slot", "video_id": "lec", "slot": slot, "t": slot * 10.0, "page": 1,
            "path": path, "text": text, "new_text": text, "reader": "qwen2.5vl:3b", "reason": reason,
            "created_ts": 1}


def test_sink_stores_frames_board_text_and_marks_final_pictures_once(conn):
    frame = {"schema": "frame.v1", "type": "slot", "video_id": "lec", "session_start": 0, "event_ts": 5,
             "slot": 0, "t": 0.0, "state": "same"}
    assert put(conn, "board_frames", frame, 0) == "stored"
    assert put(conn, "board_frames", frame, 0) == "duplicate"
    put(conn, "board_text", board_slot(1, "p/0001.webp", "a"), 1)
    put(conn, "board_text", board_slot(2, "p/0002.webp", "b"), 2)
    pics = {"schema": "board.v1", "type": "pictures", "video_id": "lec", "last_slot": 2, "final_slots": [2],
            "created_ts": 9}
    assert put(conn, "board_text", pics, 3) == "stored"
    assert put(conn, "board_text", {**pics, "final_slots": [1]}, 4) == "duplicate"
    assert conn.execute("SELECT slot, final FROM board ORDER BY slot").fetchall() == [(1, 0), (2, 1)]


# ----------------------------------------------------------------------------------------------- dashboard
def test_pictures_shown_live_are_the_read_ones_and_after_the_lecture_only_the_final_ones(conn):
    for slot, reason in ((1, None), (2, "skipped_superseded"), (3, "not_board"), (4, None)):
        put(conn, "board_text", board_slot(slot, f"dashboard/static/frames/lec/{slot:04d}.webp", "z", reason), slot)
    live = board_view.pictures(conn, "lec", check_files=False)
    assert [p["slot"] for p in live] == [1, 4] and live[0]["url"] == "/app/static/frames/lec/0001.webp"
    put(conn, "board_text", {"schema": "board.v1", "type": "pictures", "video_id": "lec", "last_slot": 4,
                             "final_slots": [3, 4], "created_ts": 9}, 9)
    assert [p["slot"] for p in board_view.pictures(conn, "lec", check_files=False)] == [4]   # 3 is not the board


def test_a_topic_gets_a_picture_only_when_its_notes_use_it():
    topics = [{"start": 0.0, "end": 100.0, "elements": [{"t": 10.0, "text": "We reject when z exceeds 1.96 here"},
                                                        {"t": 60.0, "text": "The level alpha is 0.05"}]}]
    pics = [{"t": 70.0, "text": "\\alpha = 0.05 ; z > 1.96", "url": "u"}, {"t": 80.0, "text": "SASA SHAL", "url": "v"},
            {"t": 150.0, "text": "0.05 1.96", "url": "w"}]
    board_view.attach(topics, pics, lambda el: el["text"])
    assert [(p["url"], p["after"]) for p in topics[0]["board"]] == [("u", 1)]


def test_a_picture_a_later_one_of_the_topic_repeats_is_left_out_and_latex_words_do_not_count():
    assert board_view.tokens(r"rac{106 - 100}{9.1} \quad 	ext{Recall}") == {"106", "100", "9.1", "recall"}
    topics = [{"start": 0.0, "end": 100.0, "elements": [{"t": 10.0, "text": "mean 106 against 100, s = 9.1"}]}]
    pics = [{"t": 20.0, "text": r"ar{x} = 106 \quad 100", "url": "a"},
            {"t": 40.0, "text": r"ar{x} = 106, 100, s = 9.1", "url": "b"}]
    board_view.attach(topics, pics, lambda el: el["text"])
    assert [p["url"] for p in topics[0]["board"]] == ["b"]


def test_export_puts_board_pictures_after_their_element_and_can_leave_them_out():
    topic = {"elements": [{"t": 1}, {"t": 2}], "additions": [], "board": [{"t": 5, "after": 0}]}
    assert [k for k, _ in export.topic_sequence(topic, True)] == ["el", "board", "el"]
    assert [k for k, _ in export.topic_sequence(topic, True, board=False)] == ["el", "el"]


def test_board_line_waits_20_s_and_never_says_window():
    rec = {"status": "active", "board_state": "minimised", "board_state_since": 0}
    assert status.board_line(rec, 5_000) == ("plain", "Reading the board")
    kind, text = status.board_line(rec, 25_000)
    assert kind == "caution" and "minimised" in text
    assert status.board_line({**rec, "board_state": "off"}, 25_000) is None
    assert not any("window" in t.lower() for t in status.BOARD_LINES.values())


def test_pictures_without_a_board_table_are_none():
    old = sqlite3.connect(":memory:")
    assert board_view.pictures(old, "lec") == []


def test_a_final_picture_gets_a_copy_cropped_to_its_writing_only_when_that_saves_space(tmp_path):
    from board.board_reader import crop_final
    page = Image.new("RGB", (640, 360), (40, 40, 44))
    ImageDraw.Draw(page).rectangle((60, 40, 300, 120), fill=(240, 240, 240))     # writing in the top-left corner
    page.save(tmp_path / "0007.webp")
    assert crop_final(tmp_path / "0007.webp")
    with Image.open(kf.crop_path(tmp_path / "0007.webp")) as crop:
        assert crop.width < 320 and crop.height < 140
    full = Image.new("RGB", (640, 360), (40, 40, 44))
    ImageDraw.Draw(full).rectangle((10, 10, 630, 350), outline=(240, 240, 240), width=4)
    full.save(tmp_path / "0008.webp")
    assert not crop_final(tmp_path / "0008.webp") and not kf.crop_path(tmp_path / "0008.webp").exists()


# ----------------------------------------------------------------------------------------------- 13 Dec (§12)
def test_a_line_read_again_with_other_latex_spacing_is_not_new_but_a_changed_number_sign_or_word_is():
    before = r"z_1 = 1.96 \quad \Rightarrow x = 39.84" + "\n" + r"\text{Reject } H_0 \text{ if z < 2}"
    again = r"z_1 = 1.96 \implies x = 39.84" + "\n" + r"Reject $H_0$ if $z < 2$"
    assert reader.new_lines(before, again) == ""
    for changed in (r"z_1 = -1.96 \implies x = 39.84", r"z_1 = 1.96 \implies x = 39.94", r"Accept $H_0$ if $z < 2$",
                    r"Reject $H_0$ if $z > 2$"):
        assert reader.new_lines(before, changed) == changed


def test_a_model_stuck_in_a_loop_is_cut_but_a_line_written_twice_stays():
    assert reader.clean("a\n" + "b\n" * 50 + "c") == "a\nb\nb\nc"
    assert reader.clean("a\na\nb") == "a\na\nb"


def test_the_meeting_s_own_messages_are_not_the_board():
    text = "You're sharing your screen with everyone\nStop sharing\nTrying to speak? Turn on your microphone.\nz = 1.96"
    assert reader.clean(text) == "z = 1.96"
    kept = "The rule to stop sharing a pointer\nWhy is presenting data hard?"
    assert reader.clean(kept) == kept


def test_the_prompt_s_examples_hold_no_number_the_model_could_copy_onto_the_page():
    assert not any(c.isdigit() for c in reader.PROMPT)


def test_the_reader_falls_back_when_the_model_does_not_fit_on_the_gpu_and_never_raises(monkeypatch, tmp_path):
    import urllib.error
    path = tmp_path / "p.webp"
    page(["z = 1.96"]).save(path)
    asked = []

    def post(_, body, timeout):
        asked.append(body["options"].get("num_gpu"))
        if "num_gpu" in body["options"]:
            raise urllib.error.HTTPError("u", 500, "model failed to load", None, None)
        return {"message": {"content": "z = 1.96"}}
    monkeypatch.setattr(reader, "_full_after", 0.0)
    monkeypatch.setattr(reader, "_post", post)
    monkeypatch.setattr(reader.time, "monotonic", lambda: 1000.0)
    assert reader.read(path).text == "z = 1.96" and asked == [99, None]
    assert reader.read(path).text == "z = 1.96" and asked == [99, None, None]      # the choice is kept for a while

    def down(*_):
        raise urllib.error.URLError("refused")
    monkeypatch.setattr(reader, "_post", down)
    assert reader.read(path).reason == "reader_down"


def chunk(conn, n, text):
    conn.execute("INSERT INTO chunks(video_id, chunk_id, start_time, end_time, text) VALUES ('lec', ?, ?, ?, ?)",
                 (n, n * 10.0, n * 10.0 + 10, text))


def test_the_assistant_finds_and_reads_what_was_only_written(conn):
    from agents import lecture_tools as tools
    put(conn, "board_text", board_slot(3, "p/0003.webp", "t = 2.284\n\\alpha = 0.05"), 0)
    assert tools.bm25_moments(conn, "lec", "where was 2.284 found") == [30.0]
    assert tools.bm25_moments(conn, "lec", "where was 2.284 found", until=20) == []
    lines = tools.transcript(conn, "lec", 0, 60)
    assert [ln["text"] for ln in lines] == [BOARD_TAG + "t = 2.284 ; α = 0.05"] and lines[0]["board"]
    assert tools.board_lines(sqlite3.connect(":memory:"), "lec", 0, 60) == []


def test_an_older_database_gets_the_board_index_once(tmp_path):
    from storage.db import connect_writer
    c = connect_writer(tmp_path / "o.db")
    put(c, "board_text", board_slot(3, "p/0003.webp", "t = 2.284"), 0)
    c.execute("DELETE FROM board_fts")
    c.commit()
    c.close()
    for _ in range(2):
        c = connect_writer(tmp_path / "o.db")
        assert c.execute("SELECT COUNT(*) FROM board_fts").fetchone()[0] == 1
        c.commit()
        c.close()


def test_a_number_written_but_never_said_is_marked_and_the_note_has_no_jargon(conn):
    from dashboard.notebook_html import source_label, written_note
    chunk(conn, 0, "the critical value is 1.796 here")
    put(conn, "board_text", board_slot(1, "p/0001.webp", "t = 2.284 > 1.796"), 0)
    els = [{"t": 5.0, "text": "t is 2.284, above 1.796"}, {"t": 5.0, "text": "above 1.796"},
           {"t": 900.0, "text": "2.284"}]
    board_view.mark_written(conn, "lec", els, lambda el: el["text"])
    assert [el.get("written") for el in els] == [["2.284"], None, None]
    assert written_note(els[0]) == "Only written on the board, not said: 2.284. Check with the picture."
    assert source_label(BOARD_TAG + "t = 2.284") == "Written on the board: “t = 2.284”"
    assert source_label("so we reject") == "Said: “so we reject”"
    assert [k for k, _ in export.topic_sequence({"elements": els[:2], "additions": []}, True)] == ["el", "note", "el"]


def test_pictures_of_people_are_deleted_after_the_lecture_not_kept_as_final(tmp_path):
    from board.board_reader import choose_finals
    (tmp_path / "lec").mkdir()
    for n, lines in ((1, ["Participants", "A. Student"]), (2, ["z = 1.96", "reject H0"])):
        slide(lines[0], lines).save(tmp_path / "lec" / f"{n:04d}.webp")
    assert choose_finals("lec", tmp_path)[0] == [1, 2]
    finals, delete = choose_finals("lec", tmp_path, not_board={1})
    assert finals == [2] and [p.stem for p in delete] == ["0001"]
