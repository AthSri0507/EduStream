"""X-1: downloadable notes (PLAN M6c): Markdown, Word and PDF carry the same notebook as the page, in the same order,
with the answers at the end; model-written text cannot break any format."""

import io
import json
from pathlib import Path

import pytest

from dashboard import export

EXAMPLES = Path(__file__).resolve().parents[1] / "schemas" / "examples"
TRICKY = 'Use a[i](x) -- not **this** or __init__; C:\\path\\to # 50% < 3 > 1 “quoted” – ≥ → ✓ 😀'


ADD_TABLE = {"addition_id": "a" * 32, "after": 0, "question": "compare the two kinds | as a table", "span": [600.0, 700.0],
             "figure": {"shape": "table", "title": "Two kinds", "columns": ["Kind", "Symbol"],
                        "rows": [{"cells": ["Imperative", "→"], "added": [False, True], "t": 610.0}]}}
ADD_FLOW = {"addition_id": "b" * 32, "after": None, "question": "", "span": None,
            "figure": {"shape": "flowchart", "title": "Decide", "nodes": [
                {"id": "a", "label": "Is it a recipe?", "kind": "decision", "added": False, "t": None},
                {"id": "b", "label": "Imperative", "kind": "end", "added": False, "t": None},
                {"id": "c", "label": "Declarative", "kind": "end", "added": True, "t": None}],
                "edges": [{"from": "a", "to": "b", "label": "yes"}, {"from": "a", "to": "c", "label": "no"}]}}
ADD_BEYOND = {"addition_id": "c" * 32, "after": None, "question": "", "span": None,
              "figure": {"shape": "steps", "title": "Power", "steps": [
                  {"text": "Power is one minus beta", "code": None, "result": "0.8", "added": True, "t": None},
                  {"text": "Higher power, fewer type II errors", "code": None, "result": None, "added": True, "t": None}]}}


def notebook(finished=True) -> dict:
    """Every element kind once (from the consolidation fixture), a fallback topic, drafts, glossary, info."""
    done = json.loads((EXAMPLES / "consolidation" / "valid-llm.json").read_text(encoding="utf-8"))
    els = [{k: v for k, v in e.items() if k != "topic"} for e in done["elements"]]
    example = {"kind": "example", "t": 640.0, "said": "", "title": "Picking a random responder",
               "sentences": ["random.randint(16, 272) returned 75."], "steps": ["Import random", "Call randint"],
               "code": "import random\nrandom.randint(16, 272)"}
    tricky = {"kind": "para", "t": 700.0, "said": "", "lead": "Edge cases", "sentences": [TRICKY], "terms": [],
              "background": "Not said: " + TRICKY}
    return {
        "topics": [
            {"n": 1, "title": "Part 1", "start": 0.0, "end": 360.0, "question": None, "answer": None,
             "generator": "fallback", "elements": [{"kind": "para", "t": 130.0, "said": "", "lead": "",
                                                     "sentences": ["Today is about computation."], "terms": [],
                                                     "background": None}]},
            {"n": 2, "title": "Imperative knowledge", "start": 360.0, "end": 750.0,
             "question": "What is imperative knowledge?", "answer": "A recipe: steps that say how to do something.",
             "generator": "llm", "elements": els + [example, tricky],
             "additions": [ADD_TABLE, ADD_FLOW]},
        ],
        "drafts": [] if finished else [{"kind": "para", "t": 760.0, "said": "", "lead": "Still live",
                                        "sentences": ["A draft sentence."], "terms": [], "background": None,
                                        "sentence_k": [8]}],
        "latest_k": 8, "since": 750.0, "reach": 840.0 if not finished else 750.0, "said_until": 850.0,
        "now_text": "", "glossary": [{"term": "Imperative knowledge", "definition": els[0]["terms"][0]["definition"]}],
        "info": [{"text": "Problem set 0 is due on Thursday.", "t": 640.0}], "updates": 9, "finished": finished,
        "status": "", "live_additions": [], "beyond": [ADD_BEYOND],
    }


def test_markdown_follows_the_page_and_puts_the_answers_at_the_end():
    md = export.to_markdown(notebook(), "Python · Lecture 1")
    order = ["# Python · Lecture 1", "## Contents", "## 1. Part 1", "Draft notes as written during the class",
             "## 2. Imperative knowledge", "**Imperative knowledge.** **Imperative knowledge** is a recipe",
             "**Your addition · Table · Two kinds**", "| Imperative | → † | 10:10 |", "| Kind | What it is |",
             "**The recipe the students gave:**", "**Remember:**", "> **Example · Picking",
             "**Your addition · Flowchart · Decide**", "```mermaid", "**Check yourself:** What is imperative knowledge?",
             "## Beyond the lecture", "1. Power is one minus beta † → 0.8", "## Glossary",
             "## Answers to “Check yourself”", "2. *What is imperative knowledge?* A recipe", "## Course info"]
    positions = [md.index(x) for x in order]
    assert positions == sorted(positions)
    assert "*[06:50]*" in md and "Background (not from the lecture)" in md
    assert "Live notes since" not in md                                          # finished: no drafts
    assert "You asked: “compare the two kinds \\| as a table” (10:00–11:40)" in md
    plain = export.to_markdown(notebook(), "Python · Lecture 1", include_additions=False)
    assert "Your addition" not in plain and "Beyond the lecture" not in plain     # "Include my additions" off


def test_markdown_escapes_model_text():
    md = export.to_markdown(notebook(), "x")
    assert r"a\[i\](x) -- not \*\*this\*\* or \_\_init\_\_" in md and r"\# 50% \< 3 \> 1" in md


def test_a_live_lecture_exports_its_drafts_and_says_how_far_the_notes_reach():
    md = export.to_markdown(notebook(finished=False), "x")
    assert "Live lecture: organised notes up to 12:30, draft notes up to 14:00" in md
    assert "## Live notes since 12:30 (draft)" in md and "A draft sentence." in md


def test_word_has_the_headings_tables_and_runs():
    from docx import Document
    doc = Document(io.BytesIO(export.to_docx(notebook(), "Python · Lecture 1")))
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith(("Heading", "Title"))]
    assert headings[:4] == ["Python · Lecture 1", "Contents", "1. Part 1", "2. Imperative knowledge"]
    assert "Beyond the lecture" in headings and headings[-3:] == ["Glossary", "Answers to “Check yourself”",
                                                                  "Course info"]
    assert any(p.text == "Your addition · Table · Two kinds" for p in doc.paragraphs)
    assert len(doc.inline_shapes) == 1                                           # the flowchart, drawn
    para = next(p for p in doc.paragraphs if p.text.startswith("Imperative knowledge. Imperative"))
    assert [r.text for r in para.runs if r.bold][:2] == ["Imperative knowledge. ", "Imperative knowledge"]
    heads = [[c.text for c in t.rows[0].cells] for t in doc.tables]
    assert heads[:2] == [["Kind", "Symbol", "Source"], ["Kind", "What it is"]]      # the addition, after element 0
    assert any(TRICKY in p.text for p in doc.paragraphs)                        # text kept as is


@pytest.mark.parametrize("finished", [True, False])
def test_pdf_renders_every_element_and_any_text(finished):
    pdf = export.to_pdf(notebook(finished), "Python · Lecture 1 – “notes”")
    assert pdf.startswith(b"%PDF") and pdf.rstrip().endswith(b"%%EOF") and len(pdf) > 10_000


def test_formats_table_drives_the_download_buttons():
    assert list(export.FORMATS) == ["Markdown", "Word", "PDF"]
    for fmt, (ext, mime, build) in export.FORMATS.items():
        data = build(notebook(), "t")
        assert isinstance(data, bytes) and data and ext in ("md", "docx", "pdf")
        # notebook_page.export_menu calls every format with (nb, title, include, board); Markdown used to raise.
        for board in (True, False):
            assert build(notebook(), "t", True, board), fmt
    assert export.file_stem("Python · Lecture 1 (Bell)") == "Python_Lecture_1_Bell"


def test_control_characters_never_break_an_export():
    # Live run 31 Oct: "\bar X" in a model's JSON became backspace + "ar X"; Word refused it and Export -> Word crashed.
    nb = {"topics": [{"n": 1, "title": "Z", "start": 0.0, "end": 60.0, "question": None, "answer": None,
                      "generator": "llm", "elements": [{"kind": "para", "t": 1.0, "said": "", "lead": "Z score",
                                                        "sentences": ["Z=(ar X-mu)/sigma."], "terms": []}]}],
          "drafts": [], "glossary": [], "info": [], "finished": True, "said_until": 60.0, "reach": 60.0,
          "since": 60.0, "status": "", "beyond": [], "live_additions": [], "latest_k": None, "now_text": ""}
    for fmt, (_, _, build) in export.FORMATS.items():
        out = build(nb, "T", True)                         # Word and PDF used to raise here
        assert out, fmt
    assert "" not in export.to_markdown(nb, "T") and "Z=(ar X-mu)/sigma." in export.to_markdown(nb, "T")
