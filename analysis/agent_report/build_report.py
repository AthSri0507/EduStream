"""Build the agent performance report PDF from metrics.json and the figures.

    .venv\\Scripts\\python analysis\\agent_report\\evaluate.py
    .venv\\Scripts\\python analysis\\agent_report\\figures.py
    .venv\\Scripts\\python analysis\\agent_report\\build_report.py
        -> analysis/agent_report/EduStream_Agent_Performance_Report.pdf
"""

from __future__ import annotations

import json
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
import re

from reportlab.platypus import (BaseDocTemplate, Frame, Image, KeepTogether, NextPageTemplate, PageBreak,
                                PageTemplate, Paragraph, Spacer, Table, TableStyle)

HERE = Path(__file__).resolve().parent
OUT = HERE / "EduStream_Agent_Performance_Report.pdf"
M = json.loads((HERE / "metrics.json").read_text(encoding="utf-8"))

FONTS = Path("C:/Windows/Fonts")
pdfmetrics.registerFont(TTFont("Body", str(FONTS / "calibri.ttf")))
pdfmetrics.registerFont(TTFont("Body-Bold", str(FONTS / "calibrib.ttf")))
pdfmetrics.registerFont(TTFont("Body-Italic", str(FONTS / "calibrii.ttf")))
pdfmetrics.registerFont(TTFont("Body-BoldItalic", str(FONTS / "calibriz.ttf")))
pdfmetrics.registerFontFamily("Body", normal="Body", bold="Body-Bold", italic="Body-Italic",
                              boldItalic="Body-BoldItalic")
pdfmetrics.registerFont(TTFont("Mono", str(FONTS / "consola.ttf")))

INK = colors.HexColor("#191919")
MUTED = colors.HexColor("#5A5A5A")
ACCENT = colors.HexColor("#1F5FAF")
RULE = colors.HexColor("#C9D6E8")
HEAD_BG = colors.HexColor("#EEF3FA")

base = ParagraphStyle("base", fontName="Body", fontSize=10.5, leading=14.2, textColor=INK, spaceAfter=6)
small = ParagraphStyle("small", parent=base, fontSize=9, leading=11.6, spaceAfter=0)
cell = ParagraphStyle("cell", parent=base, fontSize=9, leading=11.4, spaceAfter=0)
cellb = ParagraphStyle("cellb", parent=cell, fontName="Body-Bold")
caption = ParagraphStyle("caption", parent=base, fontSize=9, leading=11.5, textColor=MUTED, spaceBefore=3,
                         spaceAfter=10)
h1 = ParagraphStyle("h1", parent=base, fontName="Body-Bold", fontSize=16, leading=20, textColor=ACCENT,
                    spaceBefore=10, spaceAfter=8, keepWithNext=1)
h2 = ParagraphStyle("h2", parent=base, fontName="Body-Bold", fontSize=12.5, leading=16, textColor=INK,
                    spaceBefore=10, spaceAfter=4, keepWithNext=1)
h3 = ParagraphStyle("h3", parent=base, fontName="Body-Bold", fontSize=10.5, leading=14, textColor=INK,
                    spaceBefore=6, spaceAfter=2, keepWithNext=1)
bullet = ParagraphStyle("bullet", parent=base, leftIndent=12, bulletIndent=2, spaceAfter=3)
title = ParagraphStyle("title", parent=base, fontName="Body-Bold", fontSize=26, leading=31, textColor=INK,
                       alignment=TA_CENTER, spaceAfter=10)
subtitle = ParagraphStyle("subtitle", parent=base, fontSize=13, leading=17, textColor=MUTED, alignment=TA_CENTER)


UNIT = re.compile(r"(\d|κ) (%|s|ms|GB|min|=|\d)(?=[\s,.;:)/=]|$|\d)")


def nb(text):
    """Keep a number with its unit ("9.8 %", "1.63 s") on one line."""
    return UNIT.sub("\\1\u00a0\\2", str(text))


def P(text, style=base):
    return Paragraph(nb(text), style)


def bullets(items):
    return [Paragraph(t, bullet, bulletText="•") for t in items]


def table(rows, widths, header=True, bold_first_col=False):
    data = []
    for i, row in enumerate(rows):
        out = []
        for j, v in enumerate(row):
            st = cellb if (header and i == 0) or (bold_first_col and j == 0 and i > 0) else cell
            out.append(Paragraph(nb(v), st))
        data.append(out)
    t = Table(data, colWidths=[w * cm for w in widths], repeatRows=1 if header else 0)
    style = [("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
             ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
             ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), HEAD_BG), ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACCENT)]
    t.setStyle(TableStyle(style))
    t.short = len(rows) <= 7  # short tables stay whole with their caption (see tie); long ones may split
    return t


def figure(name, width_cm, text):
    path = HERE / name
    from PIL import Image as PILImage
    with PILImage.open(path) as im:
        w, h = im.size
    img = Image(str(path), width=width_cm * cm, height=width_cm * cm * h / w)
    return KeepTogether([img, P(text, caption)])


def figure_h(name, height_cm, text):
    """A figure scaled to a height (the landscape diagram page)."""
    path = HERE / name
    from PIL import Image as PILImage
    with PILImage.open(path) as im:
        w, h = im.size
    img = Image(str(path), width=height_cm * cm * w / h, height=height_cm * cm)
    return [img, P(text, caption)]


def footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Body", 8.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(2 * cm, 1.2 * cm, "EduStream: agent performance report")
    canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"Page {doc.page}")
    canvas.restoreState()


def tie(flow):
    """Keep a short table on the page of its caption."""
    out = []
    for f in flow:
        if (out and isinstance(f, Paragraph) and f.style is caption and isinstance(out[-1], Table)
                and getattr(out[-1], "short", False)):
            out[-1] = KeepTogether([out[-1], f])
        else:
            out.append(f)
    return out


def glue(flow):
    """Keep an agent's heading and metric paragraph on the page of its figure."""
    out, i = [], 0
    while i < len(flow):
        f = flow[i]
        if (isinstance(f, Paragraph) and f.style is h2 and i + 2 < len(flow)
                and isinstance(flow[i + 2], KeepTogether)):
            out.append(KeepTogether([f, flow[i + 1], flow[i + 2]]))
            i += 3
            continue
        out.append(f)
        i += 1
    return out


def footer_landscape(canvas, doc):
    canvas.saveState()
    canvas.setFont("Body", 8.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(1.5 * cm, 1.0 * cm, "EduStream: agent performance report")
    canvas.drawRightString(landscape(A4)[0] - 1.5 * cm, 1.0 * cm, f"Page {doc.page}")
    canvas.restoreState()


def pc(x, nd=1):
    """Percent, rounded half-up as in the charts (0.1845 -> 18.5 %)."""
    from decimal import ROUND_HALF_UP, Decimal
    v = Decimal(str(round(x * 100, 6))).quantize(Decimal(1).scaleb(-nd), rounding=ROUND_HALF_UP)
    return f"{v} %"


# ------------------------------------------------------------------------------------------------- numbers
T = M["transcription"]
WER_DEF = T["wer"]["default decoding"]["wer"]
WER_DEP = T["wer"]["deployed: re-decode with repetition penalty"]["wer"]
NA = M["note_agent"]
CO = M["consolidation"]
VR = M["verifier"]["rules"]
VA, VD, VL = VR["Verifier alone (gpt-oss-20b)"], VR["Full check as deployed"], VR["Lexical rule instead of verifier (baseline)"]
VV = VR["Verifier + value rule"]
RS = M["assistant"]["result"]["summary"]
BR = M["board_reader"]
R3 = BR["r3"]["readers"]
Q, Q1, OLD, GLM = (R3[k] for k in ("qwen3-vl:4b", "qwen3-vl:4b, first prompt", "qwen2.5vl:3b", "glm-ocr"))
QH = Q["heldout"]
RT = M["router"]


def build():
    s = []
    # ------------------------------------------------------------------------------------------ title page
    s += [Spacer(1, 5 * cm), P("EduStream", title),
          P("Agent performance report", ParagraphStyle("t2", parent=title, fontSize=20, leading=25)),
          Spacer(1, 0.4 * cm),
          P("Six agents: their use cases, classification, test metrics, results and an improvement plan", subtitle),
          Spacer(1, 2.2 * cm),
          P("Prepared for Agentic Artificial Intelligence (AI373TA)<br/>Department of Artificial Intelligence and "
            "Machine Learning, RV College of Engineering", subtitle),
          Spacer(1, 0.6 * cm), P("10 December 2026, board reader updated 14 December", subtitle),
          Spacer(1, 4.5 * cm),
          P("All numbers in this report come from the project's evaluation scripts and result files, named in each "
            "section. Section 8 says how the report was prepared, including the use of an AI assistant.", small),
          PageBreak()]

    # ------------------------------------------------------------------------------------------ 1 summary
    s += [P("1. Summary", h1),
          P("EduStream turns a live lecture into verified study notes while the class is still running. The work is "
            "split among cooperating agents that coordinate through an Apache Kafka event log. This report looks at "
            "six of them: the transcription agent (A1), the Note Agent (A2), the Consolidation agent (A3), the "
            "Verifier (A4), the Lecture Assistant (A5) and the Board reader (A6). For each one it states the use case, "
            "classifies the agent by type, defines one primary test metric with a target, and reports the measured "
            "result."),
          P("Four agents meet their targets and two do not. The Verifier catches about three in four unsupported "
            "statements but also removes many correct ones, and the Board reader misses or invents some numbers "
            "written on the board. Both shortfalls are partly covered by other parts of the system, and Section 7 "
            "gives concrete ways to raise accuracy."),
          table([["Agent", "Type", "Primary test metric", "Target", "Result", "Verdict"],
                 ["A1 Transcription", "Simple reflex", "Word error rate (WER), lectures L2-L5", "≤ 15 %",
                  pc(WER_DEP), "Meets"],
                 ["A2 Note Agent", "Goal-based", "Unsupported statements in stored drafts", "≤ 5 %",
                  f"{NA['frozen_live_series']['unsupported_stored_pct']} %", "Meets"],
                 ["A3 Consolidation", "Goal-based (reflective)", "Unsupported statements in stored topics", "≤ 5 %",
                  f"{CO['frozen_live_series']['unsupported_stored_pct']} %", "Meets"],
                 ["A4 Verifier", "Model-based reflex (critic)", "Recall of unsupported statements", "≥ 0.80",
                  f"{VA['recall']:.2f} (precision {VA['precision']:.2f})", "<b>Below</b>"],
                 ["A5 Lecture Assistant", "Goal-based (planning)", "Recall@5 of the search tool", "≥ 0.90",
                  f"{RS['hybrid']['recall@5']:.2f}", "Meets"],
                 ["A6 Board reader", "Utility-based", "Number recall on board pages", "≥ 90 %",
                  f"{pc(QH['recall'])}, {QH['invented']} invented", "<b>Just below</b>"]],
                [3.2, 3.0, 4.6, 1.5, 2.9, 1.6]),
          P("Table 1: Scorecard. Results are explained in Section 6, the targets and their origin in Section 5.",
            caption)]

    # ------------------------------------------------------------------------------------------ 3 use cases
    s += [P("2. Use cases", h1),
          table([["Agent", "Input", "Output", "Use case for the student"],
                 ["A1 Transcription<br/>(3 Whisper workers)", "10 s audio chunks (video_audio)",
                  "Transcript per chunk with a confidence score (transcriptions)",
                  "Turns the lecture into text within about 2 s of each chunk, so everything downstream has words to "
                  "work with. The confidence score fades unsure words in the word-for-word view."],
                 ["A2 Note Agent", "30 s windows (window_summaries), board lines (board_text)",
                  "A verified draft update every 90 s (final_notes)",
                  "Answers \"what did I miss?\" during the class: short draft notes of the last 90 s, newest first."],
                 ["A3 Consolidation", "About 6 min of drafts plus the transcript of the same stretch",
                  "Topics with worked examples, glossary terms and a self-check question",
                  "Turns the drafts into organised study notes for revision, without losing worked examples."],
                 ["A4 Verifier", "Each proposed sentence or list item plus the nearby transcript",
                  "SUPPORTED or UNSUPPORTED for each statement",
                  "Keeps statements the lecturer never said out of the notes."],
                 ["A5 Lecture Assistant", "The student's question, the conversation and the lecture position",
                  "An answer drawn from the lecture, with the lecture time of each point",
                  "Explains, summarises or quizzes on demand (\"I missed the last two minutes\")."],
                 ["A6 Board reader", "Keyframes of the shared screen (board_frames)",
                  "Text and maths read from the board, new lines per page (board_text)",
                  "Brings formulas and numbers that were written but not said into the notes, with the picture "
                  "attached."]],
                [3.0, 3.6, 3.9, 6.3]),
          P("Table 2: What each agent does and what it is for.", caption)]

    # ------------------------------------------------------------------------------------------ 4 classification
    s += [P("3. Classification", h1),
          P("The agents are classified with the standard agent types of Russell and Norvig: simple reflex, "
            "model-based reflex, goal-based, utility-based and learning agents. The type describes how the agent "
            "decides what to do, not how clever its model is. A large language model inside an agent does not make "
            "it goal-based; what matters is whether the agent's choices are driven by a rule, by a goal it checks, "
            "or by a trade-off it weighs."),
          table([["Agent", "Type", "Why this type", "Agentic pattern"],
                 ["A1 Transcription", "Simple reflex",
                  "Maps each chunk to a transcript with one condition-action rule: if the compression ratio is above "
                  "2.4 or the average log-probability below -1.0, decode again with a repetition penalty. It keeps no "
                  "state between chunks and has no goal of its own.", "Perception"],
                 ["A2 Note Agent", "Goal-based",
                  "Its goal is a verified update for every 90 s block within two minutes. It keeps an internal model "
                  "(the notebook so far, rebuilt from its own output), waits until a block is complete, and picks the "
                  "LLM or the extractive fallback, whichever still reaches the goal.", "Perceive-plan-act, memory"],
                 ["A3 Consolidation", "Goal-based (reflective)",
                  "Its goal is a topic structure for each stretch that loses no worked material. It re-reads its own "
                  "drafts with the transcript and rewrites them, then checks that every worked example and every "
                  "stated number survived, carrying back any it dropped.", "Reflection (self-refine)"],
                 ["A4 Verifier", "Model-based reflex (critic)",
                  "Maps (statement, nearby transcript) to a label. It has no goal beyond the label; its model of the "
                  "world is the transcript it is given. In Russell and Norvig's learning-agent architecture it plays "
                  "the critic.", "Critic / verification"],
                 ["A5 Lecture Assistant", "Goal-based (planning)",
                  "Its goal is an answer that rests on lecture evidence. It plans (intent, time span, depth), calls "
                  "read-only tools, writes within a word budget and drops any point it cannot anchor to a quote. "
                  "The word budget per intent adds a utility element.", "Planning, tool use (ReAct-style)"],
                 ["A6 Board reader", "Utility-based",
                  "Weighs timeliness against completeness: when a backlog builds up it skips a keyframe that a later "
                  "one contains, and after the lecture it keeps only the pictures no later picture contains, "
                  "the most information for the least storage.", "Perception, resource-aware action"],
                 ["LLM router (shared)", "Utility-based",
                  "Picks, for every request, the best model whose rolling token budget still fits, and otherwise "
                  "falls back. Not counted among the six.", "Resource-aware action"]],
                [2.8, 2.6, 8.4, 3.0], bold_first_col=True),
          P("Table 3: Agent types. None of the agents is a learning agent in the strict sense: no agent updates "
            "its own model or rules while it runs. EduStream improves offline instead: evaluations such as the ones "
            "in this report are used by the developers to change prompts, rules and thresholds, so the developers "
            "close the learning loop.", caption)]

    # ------------------------------------------------------------------------------------------ 2 diagram
    s += [P("4. Agent structure and interaction", h1),
          P("Figure 1, on the next page, shows how the agents are arranged and how they interact. Apart from the two "
            "exceptions below, no agent calls another: each reads its inputs from Kafka topics and writes its "
            "outputs to topics, so the log works as a shared blackboard. It is also the agents' durable memory. An agent commits its input position only after its "
            "output is acknowledged, so a restarted agent resumes where it stopped, and the Note Agent rebuilds its "
            "memory of the notebook from its own output topic."),
          P("Two interactions do not go through Kafka. The Note Agent and the Consolidation agent call the Verifier "
            "directly, once per update, because every statement must be checked before it is published. And every "
            "agent that uses a hosted language model (A2 to A5) goes through the LLM router, which picks a model that "
            "still has token budget left and otherwise hands the request to the agent's own fallback."),
          NextPageTemplate("landscape"), PageBreak(),
          *figure_h("fig_agents.png", 15.2,
                 "Figure 1: Agent structure and interaction. Blue boxes are the six agents evaluated here. Arrows "
                 "between a box and a topic show what the component reads (consumes) and writes (publishes). The DB "
                 "sink copies every topic into SQLite, which the dashboard and the Lecture Assistant open read-only."),
          NextPageTemplate("portrait"), PageBreak()]

    # ------------------------------------------------------------------------------------------ 5 method
    s += [P("5. How the agents were evaluated", h1),
          P("<b>Data.</b> Five recorded lectures in English, 4.2 hours in total, by four lecturers: L1, a 67-minute "
            "statistics class on hypothesis testing (8 February, used with permission), and L2 to L5, four MIT "
            "OpenCourseWare lectures with human captions (Python and algorithms). The board reader was evaluated on "
            "the shared iPad screen of L1 and on slides from L2 and L3. On 10 December the whole pipeline, board reader included, was run once more "
            "on L1 in real time (run <font face='Mono' size='8.5'>hypothesis_board_1210</font>), on "
            "13 December again with an improved board reader (<font face='Mono' size='8.5'>hypothesis_board_1213</font>"
            "), and on 14 December with the final code (<font face='Mono' size='8.5'>hypothesis_board_1214</font>). "
            "The results of A2 and A3 are from 10 December, those of A6 from 13 and 14 December."),
          P("<b>Measured now or taken from earlier runs.</b> Measures that need only local computation were measured "
            "again for this report. Measures that need LLM judges and a full day of free-tier quota per lecture were "
            "taken from the project's earlier evaluation and are cited, not recomputed."),
          table([["Agent", "Measured for this report (10 Dec 2026)", "Taken from earlier evaluation (Nov 2026)"],
                 ["A1", "WER re-scored from the stored Whisper outputs; timing in the 10 Dec run", "-"],
                 ["A2", "Delay, LLM share in the 10 Dec run", "Unsupported rate (live series, L1-L5)"],
                 ["A3", "Delay, LLM share, unsaid values in the 10 Dec run", "Unsupported rate (live series, L1-L5)"],
                 ["A4", "-", "Precision, recall (live series; paper/eval/results)"],
                 ["A5", "Retrieval benchmark re-run (bench/retrieval_eval.py)", "-"],
                 ["A6", "Model comparison R3 and read time in the second run (both 13 Dec)", "-"]],
                [1.4, 7.6, 7.8]),
          P("Table 4: Sources of the measurements. The re-scored WER and the re-run retrieval benchmark reproduced the "
            "earlier published values.", caption),
          P("<b>Reference labels.</b> Whether a note statement is supported by the lecture was labelled by two LLM "
            "judges from different model families (qwen3.8-27b as the primary judge, gpt-oss-120b as the second). "
            "80 statements were also labelled by two human annotators. The judges agreed with each other on 82 % of "
            "statements (Cohen's κ = 0.40) but only weakly with the humans (κ = 0.23 and 0.26), so the "
            "faithfulness numbers for A2 to A4 are best read as consistent relative evidence, not as exact error "
            "rates. The reference readings for A6 were made by Claude, an AI assistant, from the saved pictures and "
            "were not checked by a person."),
          P("<b>Targets.</b> Each agent has one primary metric and a target. Two targets come from the project's "
            "requirements: notes within about two minutes of speech, and no stored statement with a value that was "
            "never said. The others (WER ≤ 15 %, unsupported ≤ 5 %, verifier recall ≥ 0.80, Recall@5 ≥ 0.90, "
            "board number recall ≥ 90 %) were set for this report as the level a student could rely on. They were "
            "written down after the experiments had been run, not registered before them.")]

    # ------------------------------------------------------------------------------------------ 6 results
    s += [P("6. Results by agent", h1)]

    # A1
    r10 = T["run_10dec"]
    s += [P("A1 Transcription agent", h2),
          P("<b>Metric.</b> Word error rate, WER = (S + D + I) / N, where S, D and I are the substituted, deleted and "
            "inserted words against the human captions and N is the number of reference words. Pooled over L2 to L5 "
            f"({T['wer']['default decoding']['ref_words']:,} reference words, 10 s chunks)."),
          figure("fig_wer.png", 13.5,
                 f"Figure 2: WER of Whisper base.en per lecture. Default decoding: {pc(WER_DEF)} pooled. With the "
                 f"deployed rule (re-decode a chunk that looks like a repetition loop): {pc(WER_DEP)}."),
          P(f"<b>Result.</b> {pc(WER_DEP)} with the deployed retry rule, which meets the 15 % target; with default "
            f"decoding the same agent reaches {pc(WER_DEF)} and would not, mainly because a few chunks fall into "
            f"repetition loops. In the 10 December run the agent processed a chunk in {r10['proc_s_median']} s "
            f"(median; 95th percentile {r10['proc_s_p95']} s), and a transcript was stored "
            f"{r10['end_of_chunk_to_transcript_s_median']} s after the end of its chunk (95th percentile "
            f"{r10['end_of_chunk_to_transcript_s_p95']} s). {r10['retried']} of {r10['chunks']} chunks triggered the "
            "retry rule. <b>Verdict: meets the target.</b>")]

    # A2 + A3
    fna, fco = NA["frozen_live_series"], CO["frozen_live_series"]
    rna, rco = NA["run_10dec"], CO["run_10dec"]
    s += [P("A2 Note Agent and A3 Consolidation agent", h2),
          P("<b>Metric.</b> Unsupported-statement rate: the share of note statements that the primary judge labels "
            "unsupported by the transcript. It is measured twice, on what the agent proposed and on what was stored "
            "after the Verifier and the value rule, over the five live runs (L1 to L5)."),
          figure("fig_faithfulness.png", 13.0,
                 f"Figure 3: Unsupported statements before and after verification, live series. Drafts: "
                 f"{fna['n_proposed']} proposed, {fna['n_stored']} stored. Topics: {fco['n_proposed']} proposed, "
                 f"{fco['n_stored']} stored."),
          table([["Measure", "A2 Note Agent (drafts)", "A3 Consolidation (topics)", "Target"],
                 ["Unsupported, proposed by the agent", f"{fna['unsupported_proposed_pct']} %",
                  f"{fco['unsupported_proposed_pct']} %", "-"],
                 ["Unsupported, stored (primary metric)", f"<b>{fna['unsupported_stored_pct']} %</b>",
                  f"<b>{fco['unsupported_stored_pct']} %</b>", "≤ 5 %"],
                 ["Statements with a value never said, proposed / stored",
                  f"{fna['unsaid_value_proposed_pct']} % / {fna['unsaid_value_stored_pct']:.0f} %",
                  f"{fco['unsaid_value_proposed_pct']} % / {fco['unsaid_value_stored_pct']:.0f} %", "0 % stored"],
                 ["Delay after the end of its block or stretch, 10 Dec (median, max)",
                  f"{rna['delay_s_median']} s, {rna['delay_s_max']} s",
                  f"{rco['delay_s_median']} s, {rco['delay_s_max']} s", "≤ 120 s for drafts"],
                 ["Written by the LLM, 10 Dec", f"{rna['llm']} of {rna['updates']} updates",
                  f"{rco['llm']} of {rco['passes']} passes", "-"]],
                [6.3, 3.6, 3.6, 3.3]),
          P("Table 5: Note Agent and Consolidation agent. Unsaid values for the proposed and stored sets come from "
            "offline replays of all five lectures.", caption),
          P(f"<b>Result.</b> Both agents meet the 5 % target for what is stored, and no stored statement contains a "
            f"value that was never said. A fresh check of the 10 December notes agrees: of {rco['stored_elements']} "
            f"stored topic elements, {rco['elements_with_values']} state a number and none of them states one "
            f"that was neither said nor written on the board within 7.5 minutes. "
            f"{rco['elements_grounded_on_board']} of the {rco['stored_elements']} elements rest on lines read from "
            "the board."),
          P("Two weaknesses remain. On its own, the Note Agent proposes about one unsupported statement in ten "
            f"({fna['unsupported_proposed_pct']} %); the target is met only because the Verifier removes most of them. "
            f"And on 10 December two of the {rco['passes']} consolidation passes fell back to the stored drafts: the "
            "first, which covered the six minutes before the class began, and the last, where the large model "
            "refused the request under its per-minute limit (HTTP 429) and the small model's local budget was used "
            "up. The final topic therefore kept its draft wording. <b>Verdict: both meet the target, with the "
            "caveats above.</b>")]

    # A4
    s += [P("A4 Verifier", h2),
          P("<b>Metric.</b> The Verifier is a binary classifier, so it is scored on the UNSUPPORTED class against the "
            f"primary judge, over {M['verifier']['statements']} statements of the live series "
            f"({M['verifier']['unsupported_by_judge']} labelled unsupported): recall = removed unsupported / all "
            "unsupported; precision = removed unsupported / all removed; F1 is their harmonic mean."),
          figure("fig_verifier.png", 13.0,
                 "Figure 4: The Verifier compared with the full deployed check (Verifier, value rule and the filler and "
                 "repetition rules) and with the lexical word-overlap rule it replaced."),
          table([["Check", "Precision", "Recall", "F1", "Correct statements removed", "Unsupported left"],
                 ["LLM verifier alone", f"{VA['precision']:.2f}", f"<b>{VA['recall']:.2f}</b>", f"{VA['f1']:.2f}",
                  VA["rejected_but_supported"], f"{VA['unsupported_retained_pct']} %"],
                 ["Verifier + value rule", f"{VV['precision']:.2f}", f"{VV['recall']:.2f}", f"{VV['f1']:.2f}",
                  VV["rejected_but_supported"], f"{VV['unsupported_retained_pct']} %"],
                 ["Full check as deployed", f"{VD['precision']:.2f}", f"{VD['recall']:.2f}", f"{VD['f1']:.2f}",
                  VD["rejected_but_supported"], f"{VD['unsupported_retained_pct']} %"],
                 ["Lexical rule instead (baseline)", f"{VL['precision']:.2f}", f"{VL['recall']:.2f}",
                  f"{VL['f1']:.2f}", VL["rejected_but_supported"], f"{VL['unsupported_retained_pct']} %"]],
                [5.0, 1.8, 1.6, 1.4, 3.6, 2.6]),
          P("Table 6: Verifier scores against the primary judge (paper/eval/results/verifier_live_context_e1.json). "
            "\"Correct statements removed\" counts removals the judge labelled supported.", caption),
          P(f"<b>Result.</b> The Verifier is clearly better than the rule it replaced: F1 {VA['f1']:.2f} against "
            f"{VL['f1']:.2f}, and the deployed check removes {VD['rejected_but_supported']} correct statements where "
            f"the lexical rule would remove {VL['rejected_but_supported']}. But with recall {VA['recall']:.2f} it "
            "misses about one unsupported statement in four, and with precision "
            f"{VA['precision']:.2f} about half of what it removes was not wrong. Of its 77 sentence removals, the "
            "judge called 28 unsupported, 27 partly supported and 22 supported, so much of the cost falls on "
            "statements that were partly right. It answers in a median of 0.69 to 0.75 s per call. "
            "<b>Verdict: below the recall target.</b>")]

    # A5
    s += [P("A5 Lecture Assistant", h2),
          P("<b>Metric.</b> The assistant's answers can only be as good as the evidence its search tool returns, so "
            "the tool is scored: Recall@5 is the share of questions for which one of the top five passages overlaps "
            "the moment where the lecture answers the question; MRR@5 is the mean of 1/rank of the first such "
            "passage. 30 questions about L2 and L4, 17 in the lecture's own words and 13 paraphrased."),
          table([["Search method", "Recall@5", "Recall@5, paraphrased questions", "MRR@5", "Median time"],
                 ["Keywords (BM25)", f"{RS['bm25']['recall@5']:.3f}", f"{RS['bm25']['recall@5_paraphrase']:.3f}",
                  f"{RS['bm25']['mrr']:.3f}", f"{RS['bm25']['median_ms']} ms"],
                 ["Embeddings", f"{RS['vector']['recall@5']:.3f}", f"{RS['vector']['recall@5_paraphrase']:.3f}",
                  f"{RS['vector']['mrr']:.3f}", f"{RS['vector']['median_ms']} ms"],
                 ["Hybrid (deployed)", f"<b>{RS['hybrid']['recall@5']:.3f}</b>",
                  f"{RS['hybrid']['recall@5_paraphrase']:.3f}", f"{RS['hybrid']['mrr']:.3f}",
                  f"{RS['hybrid']['median_ms']} ms"]],
                [4.4, 2.2, 4.4, 2.0, 2.6]),
          P("Table 7: Retrieval benchmark, re-run on 10 December 2026.", caption),
          P("<b>Result.</b> Keyword and embedding search each miss a different paraphrased question; combining them "
            "finds a relevant passage for all 30. <b>Verdict: meets the target</b>, with two cautions: the questions "
            "were written by the developers, so the result may be optimistic, and the quality of the final answers "
            "has not been rated by people. Answers are protected by a check that removes any point the assistant "
            "cannot anchor to a verbatim quote from the transcript.")]

    # A6
    run = BR["run_13dec"]
    row = lambda name, r: [name, f"{r['heldout']['numbers']} ({pc(r['heldout']['recall'], 0)})",  # noqa: E731
                           r["heldout"]["invented"], pc(r["heldout"]["words"], 0),
                           f"{r['slides']['numbers']}, {r['slides']['invented']}", r["none"], r["heldout"]["median_s"]]
    s += [P("A6 Board reader", h2),
          P("<b>Metric.</b> Number recall: the share of numbers written on the board that the reading contains, over 16 "
            "board pages of L1 with 199 written numbers that were not used to choose any setting. Invented numbers (in "
            "the reading but not on the page) and word recall are reported with it, because a wrong number in the notes "
            "is worse than a missing one."),
          figure("fig_board.png", 13.0,
                 "Figure 5: Reading accuracy on the 16 test pages, before and after the change of model and prompt."),
          table([["Reader", "Numbers read (of 199)", "Invented", "Words", "Typed slides: numbers, invented",
                  "Non-board pictures refused", "Seconds a page (median)"],
                 row("qwen2.5vl:3b (until 12 Dec)", OLD), row("glm-ocr", GLM), row("qwen3-vl:4b, first prompt", Q1),
                 row("<b>qwen3-vl:4b (deployed)</b>", Q)],
                [3.9, 2.6, 1.7, 1.5, 2.8, 2.2, 2.1]),
          P("Table 8: Board reader models, all run on the laptop's 4 GB GPU (bench/board_r3.py). The reference readings "
            "were made by an AI assistant and not checked by a person.", caption),
          P(f"<b>Result.</b> The deployed reader finds {QH['numbers'].replace('/', ' of ')} written numbers "
            f"({pc(QH['recall'])}) and invents {QH['invented']}; the first model found "
            f"{OLD['heldout']['numbers'].split('/')[0]} and invented {OLD['heldout']['invented']}. The last change, taking "
            "example numbers out of the prompt because the model copied them onto pages, was made after seeing errors "
            f"on these pages, so the strictly unseen result is {pc(Q1['heldout']['recall'])}. What is still wrong is "
            f"mostly hurried handwriting. Live on 13 December the agent read {run['pictures_read']} pictures in "
            f"{run['read_s_median']} s each (median; 95th percentile {run['read_s_p95']} s) and kept up with the class. "
            "When its process was killed twice during a lecture, no slot was lost or repeated. On 14 December the "
            "final code ran the whole lecture again: all checks passed, the median read took 9.0 s, and the worked "
            "examples in the notes were correct. <b>Verdict: just below the target.</b>")]

    # router
    s += [P("Shared LLM router", h3),
          P(f"In the 10 December run the router placed {RT['calls_ok']} model calls that were answered. For "
            f"{RT['requests_all_failed']} requests no model could answer; the attempts failed on the local per-minute "
            f"budget {RT['fail_reasons'].get('local_budget', 0)} times, on HTTP 400 "
            f"{RT['fail_reasons'].get('HTTP 400', 0)} time and on HTTP 429 {RT['fail_reasons'].get('HTTP 429', 0)} "
            "time. The agent's own fallback took over each time, and the run's checks found no update or pass "
            "missing.")]

    # ------------------------------------------------------------------------------------------ 7 improvements
    s += [P("7. Underperformance and how to raise accuracy", h1),
          P("Table 9 lists every shortfall found above, what EduStream already does to keep it from reaching the "
            "student, and what could raise the agent's own accuracy. Changes marked as done or rejected "
            "were measured; the others have not been tested, and their expected effect is a hypothesis."),
          table([["Agent and shortfall", "What already limits the damage", "Proposed improvement"],
                 [f"<b>A4 Verifier</b><br/>Recall {VA['recall']:.2f}, precision {VA['precision']:.2f}; weak "
                  "agreement between judges and people",
                  "The value rule removes any number never said, whatever the Verifier decides. Drafts are checked "
                  "again when they become topics. The stored unsupported rate stays below 5 %.",
                  "Ask for a three-way label (supported, partly, unsupported) and rewrite partly supported "
                  "statements instead of deleting them; 27 of 77 removals were partly right. Make the Verifier quote "
                  "the words that support each statement, as the assistant already must. Calibrate the prompt "
                  "with few-shot examples taken from the 80 human-labelled statements. Use the larger model for "
                  "topic checks when the quota allows."],
                 [f"<b>A6 Board reader</b><br/>Number recall {pc(QH['recall'])}, {QH['invented']} invented numbers "
                  f"on 199; word recall {pc(QH['words'])}",
                  "The picture is always shown next to the notes, so the student can check it. The reader writes "
                  "[unclear] instead of guessing, refuses pictures that are not the board, and only final pages are "
                  "kept.",
                  "<b>Done on 13 Dec:</b> a stronger model, the picture cropped to the writing, numbers that were "
                  "written but never said marked in the notes. <b>Tested and rejected:</b> keeping only numbers two "
                  "models agree on (removes 10 invented numbers but also 13 correct ones) and cutting pages into "
                  "strips (fewer numbers found). A larger model needs more than 4 GB of GPU memory."],
                 [f"<b>A2 Note Agent</b><br/>{fna['unsupported_proposed_pct']} % of proposed statements unsupported; "
                  "the board adds about 35 % more tokens on the small model",
                  "Every statement passes the Verifier and the value rule before it is stored; the extractive fallback "
                  "writes only sentences that were said.",
                  "Add short examples of acceptable and unacceptable draft sentences to the prompt. "
                  "<b>Done on 13 Dec:</b> board lines are sent as plain text instead of LaTeX and repeated lines are "
                  "dropped. In the full 14 Dec run no note held LaTeX (13 of 71 on 13 Dec), but the small model used "
                  "as many tokens as before (141k), so the cost is unchanged."],
                 ["<b>A3 Consolidation</b><br/>The last pass fell back on 10 Dec (per-minute limit); the \"two-sided "
                  "1.796\" reasoning error survived",
                  "The fallback stores the drafts, which were already verified, so nothing is lost.",
                  "When the large model is refused under the per-minute limit, wait for the window to reset (at most "
                  "60 s) and retry before falling back. Add a check for statistical claims, for example one-sided "
                  "against two-sided, against the lecturer's own wording."],
                 [f"<b>A1 Transcription</b><br/>Default decoding {pc(WER_DEF)}; L2 still at "
                  f"{T['wer']['deployed: re-decode with repetition penalty']['per_lecture']['ocw6001_l01'] * 100:.1f} %",
                  "The retry rule is deployed. Unsure words are faded in the word-for-word view and low scores raise "
                  "an alert.",
                  "Give Whisper the course vocabulary as an initial prompt. Try the larger small.en model on the GPU "
                  "the laptop now has, after checking that it fits next to the board reader."],
                 ["<b>A5 Lecture Assistant</b><br/>Test questions written by the developers; answers not rated",
                  "Points without a verbatim quote are removed before the answer is shown.",
                  "Collect questions from students during real classes and have people rate the answers; report "
                  "answer faithfulness, not only retrieval."]],
                [4.4, 5.4, 7.0]),
          P("Table 9: Shortfalls, existing safeguards and proposed improvements.", caption)]

    # ------------------------------------------------------------------------------------------ 8 limitations, AI use
    s += [P("8. Limitations and how this report was prepared", h1),
          *bullets([
              "Faithfulness labels for A2 to A4 come from LLM judges that agree only weakly with human annotators "
              "(κ 0.23 and 0.26 on 80 statements). The numbers show consistent differences between conditions, "
              "not exact error rates.",
              "The A6 reference covers 16 handwritten pages of one lecture and 15 slides, and was made by an AI assistant. "
              "The A5 questions were written by the developers. Both may favour the system.",
              "The 10 December measurements come from one run of one lecture.",
              "The targets were set for this report after the experiments, not before them."]),
          P("<b>Use of AI.</b> This report, the evaluation script (analysis/agent_report/evaluate.py), the figures "
            "and the diagram were prepared with the help of Claude, an AI assistant from Anthropic, working in the "
            "project repository. The assistant also made the A6 reference readings. Every number is produced by the "
            "scripts and result files named in the text, and the earlier results were read without being changed. To "
            "reproduce them, run evaluate.py, figures.py and build_report.py in analysis/agent_report.")]

    doc = BaseDocTemplate(str(OUT), pagesize=A4, title="EduStream: agent performance report",
                          author="EduStream project", subject="Agentic AI (AI373TA)")
    pw, ph = A4
    lw, lh = landscape(A4)
    doc.addPageTemplates([
        PageTemplate("cover", [Frame(2 * cm, 2 * cm, pw - 4 * cm, ph - 3.8 * cm, id="c")], pagesize=A4),
        PageTemplate("portrait", [Frame(2 * cm, 2 * cm, pw - 4 * cm, ph - 3.8 * cm, id="p")], onPage=footer,
                     pagesize=A4),
        PageTemplate("landscape", [Frame(1.5 * cm, 1.8 * cm, lw - 3 * cm, lh - 3.0 * cm, id="l")],
                     onPage=footer_landscape, pagesize=landscape(A4))])
    s.insert(0, NextPageTemplate("portrait"))
    s = tie(s)
    doc.build(s)
    print(OUT)


if __name__ == "__main__":
    build()
