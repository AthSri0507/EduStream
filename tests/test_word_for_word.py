"""Word for word (dashboard/word_for_word.py): paragraphs from 10 s pieces, unmarked silences, faded unsure pieces, escaping,
find, the download, and no pipeline words (.claude/skills/edustream-ui/SKILL.md rules 2 and 3)."""

from dashboard import word_for_word as wfw
from tests.test_dashboard import JARGON


def piece(start, text, score=0.7):
    return {"start": float(start), "end": float(start + 10), "text": text, "score": score}


TOPICS = [{"n": 1, "title": "Alpha and Confidence", "start": 20.0, "end": 200.0}]


def test_pieces_join_into_paragraphs_at_a_sentence_end_after_40_s():
    items = [piece(0, "So we say"), piece(10, "reject H0."), piece(20, "Type 2"), piece(30, "fail to reject."),
             piece(40, "Is this clear?"), piece(50, "Next part")]
    paras = wfw.paragraphs(items)
    assert [p["start"] for p in paras] == [0.0, 40.0]       # ends at "reject." (40 s), the first end after 40 s
    assert [t for t, _ in paras[0]["parts"]][-1] == "fail to reject."


def test_a_paragraph_ends_by_70_s_even_without_a_full_stop():
    paras = wfw.paragraphs([piece(10 * i, "and then") for i in range(9)])
    assert [p["start"] for p in paras] == [0.0, 70.0]


def test_a_silence_is_not_marked_but_starts_a_new_paragraph():
    # Owner, 9 Dec: "Nothing heard" markers read as text lost by the 30 s windows; silences only break paragraphs.
    items = [piece(0, "Hello"), piece(10, "", None), piece(20, "", None), piece(30, "Back.")]
    assert [p["start"] for p in wfw.paragraphs(items)] == [0.0, 30.0]
    html, _ = wfw.body_html(items, [])
    assert "Nothing heard" not in html and html.count('class="para"') == 2
    assert "nothing heard" not in wfw.plain_text("T", items, [])


def test_headings_follow_the_notes_topics_and_unsure_pieces_are_faded_not_changed():
    items = [piece(0, "Good morning."), piece(20, "It's got iPad on it.", 0.39), piece(30, "Alpha is 0.05.")]
    html, _ = wfw.body_html(items, TOPICS)
    assert html.index("Before the first topic") < html.index("Alpha and confidence")     # sentence case, in order
    assert '<span class="unsure" title="EduStream was not sure it heard this right">It&#x27;s got iPad on it.</span>' \
        in html
    assert 'data-start="20"' in html


def test_text_is_escaped_and_find_marks_every_match():
    items = [piece(0, "<script>x</script> alpha and Alpha.")]
    html, hits = wfw.body_html(items, [], find="alpha")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert hits == 2 and html.count('<mark class="hit">') == 2 and 'data-find="alpha"' in html


def test_the_download_keeps_the_words_exactly():
    text = wfw.plain_text("Hypothesis Testing", [piece(0, "", None), piece(10, "fail to reject H naught.")], TOPICS)
    assert text.startswith("Hypothesis Testing: word for word")
    assert "[00:10] fail to reject H naught." in text


def test_no_pipeline_words_in_the_panel():
    items = [piece(0, "Hello."), piece(10, "", None), piece(20, "unsure", 0.2)]
    texts = [wfw.body_html(items, TOPICS, live=True)[0], wfw.body_html([], [])[0],
             wfw.plain_text("T", items, TOPICS)]
    found = sorted({m.group(0).lower() for t in texts for m in JARGON.finditer(t)})
    assert not found, found
