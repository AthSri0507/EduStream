"""Human check of the LLM judges (review item 9): one workbook per annotator, 80 statements from the five lectures.

Sample: 16 statements per lecture, all labelled by both judges (the extractive fallback is left out because the second
judge did not label it). In each lecture, 8 are statements the two judges agree on (spread over SUPPORTED / PARTIAL /
UNSUPPORTED) and 8 are statements they disagree on (spread over the kinds of disagreement), so the sheet can tell
which judge is closer to people. Each statement carries a weight (its stratum's size over the number drawn from it),
so score_annotations.py can also report agreement for the whole population, not only for this enriched sample.

The workbook never shows the judges' labels, the note set (draft, consolidated, post-lecture) or whether EduStream
kept the statement. For each statement it shows the two 30-second passages most similar to it (bge-small embedding
plus word overlap) as a place to start, and links to the full context the judges saw: the statement's 6-minute
segment plus 90 s either side, on the lecture's transcript tab.

    .venv\\Scripts\\python paper\\eval\\make_annotation_sheet.py
writes paper/eval/human_check/annotator_A.xlsx, annotator_B.xlsx (to fill in) and key.json (for scoring only)
"""
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from agents import embeddings  # noqa: E402
from agents.text import support  # noqa: E402

J1, J2 = "qwen/qwen3.8-27b", "openai/gpt-oss-120b"
SEG, PAD = 360.0, 90.0                    # the judges' context (faithfulness.py)
PER_LECTURE, SEED = 16, 20261122
LABELS = {"Yes": "SUPPORTED", "Partly": "PARTIAL", "No": "UNSUPPORTED"}     # what the annotator picks -> judge label
# (folder, transcript file, tab name, shown name)
LECTURES = [
    ("hypothesis", "run3_chunks.jsonl", "L1 Statistics", "Statistics: hypothesis testing"),
    ("ocw6001_l01", "ocw6001_l01_chunks.jsonl", "L2 Python 1", "Python, lecture 1"),
    ("ocw6001_l02", "ocw6001_l02_chunks.jsonl", "L3 Python 2", "Python, lecture 2"),
    ("ocw6006_l01", "ocw6006_l01_chunks.jsonl", "L4 Algorithms 1", "Algorithms, lecture 1"),
    ("ocw6006_l02", "ocw6006_l02_chunks.jsonl", "L5 Algorithms 2", "Algorithms, lecture 2"),
]
OUT = HERE / "human_check"


def mmss(t: float) -> str:
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


def draw(rng: random.Random, strata: dict, n: int) -> list[tuple]:
    """n items, round robin over the strata (rare strata get as many as common ones), with the stratum key."""
    pools = {k: v[:] for k, v in strata.items()}
    picked = []
    while len(picked) < n and any(pools.values()):
        for k in sorted(pools, key=str):
            if pools[k] and len(picked) < n:
                picked.append((k, pools[k].pop(rng.randrange(len(pools[k])))))
    return picked


rng = random.Random(SEED)
emb = embeddings.get()
items, lines_by_lecture = [], {}
for folder, chunk_file, tab, shown in LECTURES:
    chunks = [json.loads(x) for x in (HERE / "data" / chunk_file).read_text(encoding="utf-8").splitlines()]
    chunks = [c for c in chunks if (c.get("text") or "").strip()]
    lines_by_lecture[tab] = chunks
    end = chunks[-1]["end_time"]
    path = HERE / "results" / ("statements.jsonl" if folder == "hypothesis" else f"{folder}/statements.jsonl")
    units = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    units = [u for u in units if u["pool"] != "extractive" and all((u.get("labels") or {}).get(j) for j in (J1, J2))]
    agree, differ = defaultdict(list), defaultdict(list)
    for u in units:
        a, b = u["labels"][J1], u["labels"][J2]
        (agree if a == b else differ)[(a, b)].append(u)
    picked = draw(rng, agree, PER_LECTURE // 2) + draw(rng, differ, PER_LECTURE // 2)
    n_from = defaultdict(int)
    for k, _ in picked:
        n_from[k] += 1
    # 30-second passages (three 10-s chunks, sliding by one) for the "start here" hint
    windows = [(i, " ".join(c["text"] for c in chunks[i:i + 3])) for i in range(len(chunks))]
    wvec = emb.passages([w for _, w in windows]) if emb else None
    for k, u in picked:
        seg = int(u["t"] // SEG)
        a, b = max(0.0, seg * SEG - PAD), min(end, (seg + 1) * SEG + PAD)
        inside = [j for j, (i, _) in enumerate(windows) if chunks[i]["start_time"] >= a and chunks[i]["end_time"] <= b]
        q = emb.query(u["text"]) if emb else None
        score = {j: (float(wvec[j] @ q) if emb else 0.0) + 0.3 * support(u["text"], windows[j][1]) for j in inside}
        best = []
        for j in sorted(score, key=score.get, reverse=True):          # two passages that do not overlap
            if all(abs(j - h) >= 3 for h in best):
                best.append(j)
            if len(best) == 2:
                break
        hint = "\n\n".join(
            "\n".join(f"[{mmss(c['start_time'])}] {c['text'].strip()}" for c in chunks[windows[j][0]:windows[j][0] + 3])
            for j in sorted(best))
        first_row = 3 + next(i for i, c in enumerate(chunks) if c["end_time"] > a)
        items.append({"tab": tab, "lecture": shown, "t": u["t"], "text": u["text"], "hint": hint, "a": a, "b": b,
                      "row": first_row, "pool": u["pool"], "kept": u.get("kept"), "labels": u["labels"],
                      "weight": round(len((agree if k[0] == k[1] else differ)[k]) / n_from[k], 3),
                      "judges_agree": k[0] == k[1], "lecture_id": folder})

# Lecture by lecture and in time order: consecutive statements share context, which makes the work faster.
order = {t[2]: n for n, t in enumerate(LECTURES)}
items.sort(key=lambda x: (order[x["tab"]], x["t"], rng.random()))

# ------------------------------------------------------------------------------------------------ workbook
THIN = Side(style="thin", color="BBBBBB")
HEAD_FILL = PatternFill("solid", fgColor="1F3A5F")
HEAD_FONT = Font(bold=True, color="FFFFFF")
TOP = Alignment(wrap_text=True, vertical="top")
N = len(items)


def lines_needed(text: str, width_chars: int) -> int:
    return sum(max(1, -(-len(p) // width_chars)) for p in str(text).split("\n"))


def build(annotator: str) -> Workbook:
    wb = Workbook()
    st = wb.active
    st.title = "Start here"
    st.sheet_view.showGridLines = False
    st.column_dimensions["A"].width = 3
    st.column_dimensions["B"].width = 120
    rows = [
        ("title", f"EduStream human check - annotator {annotator}"),
        ("", ""),
        ("h", "What you are doing"),
        ("p", "EduStream wrote study notes while lectures were playing. For each of the 80 note statements on the "
              "'Label' tab, decide one thing: did the lecturer actually say this?"),
        ("p", "Two AI judges already answered this question, and they disagree on some statements. Your answers tell "
              "us which judge to trust. Work on your own: do not discuss statements with the other annotator until "
              "you have both finished."),
        ("", ""),
        ("h", "How to do one row (about 1 minute)"),
        ("p", "1.  Read the note statement (column C)."),
        ("p", "2.  Read 'Start here' (column D). These are the two short passages of the lecture that look most "
              "similar to the statement. They are only a shortcut, picked by a computer."),
        ("p", "3.  If those passages do not settle it, click the link in column E. It opens the lecture's transcript "
              "at the start of the part you should check (about 9 minutes). Skim it before you answer 'No'."),
        ("p", "4.  Pick Yes, Partly or No in column F (a drop-down list). Add a note in column G if you were unsure."),
        ("", ""),
        ("h", "The three answers"),
        ("yes", "Yes    The lecturer said it, in any wording, or it follows directly from what was said."),
        ("part", "Partly    The main point was said, but the statement adds a detail the lecturer did not say: a "
                 "number, a name, a condition, an example or a step."),
        ("no", "No    The lecturer did not say it, or the statement contradicts what was said. This includes facts "
               "that are true but were never mentioned in the lecture."),
        ("", ""),
        ("h", "Rules of thumb"),
        ("p", "Judge only against the transcript, not against what you know. A correct textbook fact that the lecturer "
              "never said is 'No'."),
        ("p", "The transcript was typed by speech recognition, so some words are misheard and symbols are spelled "
              "out ('H naught' is H0, 'type two error' is Type II error). Read it charitably, the way you would "
              "understand the spoken lecture."),
        ("p", "Different wording, symbols or formatting do not matter. 'alpha = 0.05' and 'a significance level of "
              "five percent' say the same thing."),
        ("p", "If a statement has two parts and only one was said, choose 'Partly' when the missing part is a detail "
              "and 'No' when the missing part is the main claim."),
        ("p", "If you cannot decide, choose the closest answer and write why in column G. Do not leave a row empty."),
        ("", ""),
        ("h", "Three worked examples (not part of the 80)"),
        *EXAMPLES,
        ("", ""),
        ("h", "Progress"),
        ("progress", f'=COUNTA(Label!F2:F{N + 1})&" of {N} statements labelled"'),
        ("p", "When you are done, save the file and send it back. Please do not open key.json."),
    ]
    styles = {"title": Font(bold=True, size=16, color="1F3A5F"), "h": Font(bold=True, size=12, color="1F3A5F"),
              "progress": Font(bold=True, size=12)}
    fills = {"yes": "D9EAD3", "part": "FFF2CC", "no": "F4CCCC"}
    for i, (kind, text) in enumerate(rows, 1):
        c = st.cell(i, 2, text)
        c.alignment = Alignment(wrap_text=True, vertical="center")
        if kind in styles:
            c.font = styles[kind]
        if kind in fills:
            c.fill = PatternFill("solid", fgColor=fills[kind])
            c.font = Font(bold=False)
        if kind == "ex":
            c.fill = PatternFill("solid", fgColor="F3F3F3")
        st.row_dimensions[i].height = max(18, 15 * lines_needed(text, 125)) if kind != "title" else 26

    ws = wb.create_sheet("Label")
    head = ["#", "Lecture", "Note statement", "Start here: the most similar parts of the lecture",
            "Full context", "Did the lecturer say this?", "Your note (optional)"]
    ws.append(head)
    for c in ws[1]:
        c.font, c.fill, c.alignment = HEAD_FONT, HEAD_FILL, Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[1].height = 32
    for n, it in enumerate(items, 1):
        link = f"=HYPERLINK(\"#'{it['tab']}'!A{it['row']}\",\"Open transcript {mmss(it['a'])} to {mmss(it['b'])}\")"
        ws.append([n, it["lecture"], it["text"], it["hint"], link, None, None])
        r = n + 1
        for c in ws[r]:
            c.alignment, c.border = TOP, Border(bottom=THIN)
        ws.cell(r, 3).font = Font(bold=True, size=11)
        ws.cell(r, 4).font = Font(size=9, color="444444")
        ws.cell(r, 5).font = Font(color="1155CC", underline="single")
        ws.cell(r, 6).alignment = Alignment(horizontal="center", vertical="top")
        ws.cell(r, 6).fill = PatternFill("solid", fgColor="EEF3FB")             # the cell to fill in
        ws.cell(r, 6).border = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
        ws.row_dimensions[r].height = min(409, max(60, 11.5 * max(lines_needed(it["hint"], 82),
                                                                  1.3 * lines_needed(it["text"], 48))))
    for col, w in zip("ABCDEFG", (4, 14, 48, 80, 17, 14, 28)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "C2"
    dv = DataValidation(type="list", formula1='"Yes,Partly,No"', allow_blank=True, showErrorMessage=True,
                        errorTitle="Pick from the list", error="Choose Yes, Partly or No.")
    ws.add_data_validation(dv)
    dv.add(f"F2:F{N + 1}")
    for word, colour in (("Yes", "D9EAD3"), ("Partly", "FFF2CC"), ("No", "F4CCCC")):
        ws.conditional_formatting.add(f"F2:F{N + 1}", FormulaRule(formula=[f'$F2="{word}"'], fill=PatternFill(
            "solid", start_color=colour, end_color=colour), font=Font(bold=True)))
    ws.conditional_formatting.add(f"A2:A{N + 1}", FormulaRule(formula=['LEN($F2)=0'], fill=PatternFill(
        "solid", start_color="FCE5CD", end_color="FCE5CD")))

    for _, _, tab, shown in LECTURES:
        ts = wb.create_sheet(tab)
        ts["A1"] = '=HYPERLINK("#\'Label\'!A1","<< back to Label")'
        ts["A1"].font = Font(color="1155CC", underline="single")
        ts["B1"] = f"Transcript: {shown} (speech recognition, one line per 10 seconds)"
        ts["B1"].font = Font(bold=True)
        ts.append(["Time", "What was said"])
        for c in ts[2]:
            c.font, c.fill = HEAD_FONT, HEAD_FILL
        for c in lines_by_lecture[tab]:
            ts.append([mmss(c["start_time"]), c["text"].strip()])
        for row in ts.iter_rows(min_row=3):
            row[0].alignment, row[1].alignment = Alignment(vertical="top"), TOP
            row[0].font = Font(color="666666")
        ts.column_dimensions["A"].width, ts.column_dimensions["B"].width = 12, 130
        ts.freeze_panes = "A3"
    wb.active = 0
    return wb


# Worked examples: statements outside the sample on which both judges agreed, checked by hand against the transcript.
EXAMPLES = []
EX_FILE = OUT / "examples.json"
if EX_FILE.exists():
    for ex in json.loads(EX_FILE.read_text(encoding="utf-8")):
        EXAMPLES += [("ex", f"Statement: {ex['statement']}"), ("ex", f"Lecturer ({ex['time']}): {ex['said']}"),
                     ({"Yes": "yes", "Partly": "part", "No": "no"}[ex["answer"]], f"{ex['answer']}    {ex['why']}"),
                     ("", "")]

OUT.mkdir(exist_ok=True)
for who in ("A", "B"):
    build(who).save(OUT / f"annotator_{who}.xlsx")
key = {str(n): {k: it[k] for k in ("lecture_id", "t", "text", "pool", "kept", "labels", "weight", "judges_agree")}
       for n, it in enumerate(items, 1)}
(OUT / "key.json").write_text(json.dumps(key, indent=1, ensure_ascii=False), encoding="utf-8")
print(N, "statements;", sum(it["judges_agree"] for it in items), "where the judges agree")
