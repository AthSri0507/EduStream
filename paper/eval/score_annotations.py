"""Scores the human check (human_check/annotator_A.xlsx and annotator_B.xlsx) against the two LLM judges.

    .venv\\Scripts\\python paper\\eval\\score_annotations.py

Step 1, after both annotators finish: writes human_check/to_discuss.xlsx with the statements A and B labelled
differently. The two talk each one through and fill in 'Agreed answer'. Rows they leave empty stay unresolved.
Step 2, run again: the consensus is A's label where A = B, otherwise the agreed answer from to_discuss.xlsx.

Reports, over three labels and over supported vs not supported:
  - agreement and Cohen's kappa for A vs B, each annotator vs each judge, consensus vs each judge;
  - the same for consensus vs each judge weighted back to all 1,446 statements (the sample over-represents
    statements the judges disagree on; see make_annotation_sheet.py);
  - the tie-break: on the statements where the judges disagree, how often the consensus sides with each judge.
Writes human_check/agreement.json and prints a short summary in plain words.
"""
import json
from collections import Counter, defaultdict
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

HERE = Path(__file__).resolve().parent / "human_check"
J1, J2 = "qwen/qwen3.8-27b", "openai/gpt-oss-120b"
NAMES = {J1: "primary judge (Qwen)", J2: "second judge (gpt-oss-120b)"}
LABELS = {"YES": "SUPPORTED", "PARTLY": "PARTIAL", "NO": "UNSUPPORTED"}
key = json.loads((HERE / "key.json").read_text(encoding="utf-8"))


def read(who: str) -> dict:
    ws = load_workbook(HERE / f"annotator_{who}.xlsx")["Label"]
    out = {}
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[0] is not None and r[5]:
            out[str(r[0])] = LABELS.get(str(r[5]).strip().upper())
    return out


A, B = read("A"), read("B")
missing = {w: [n for n in key if n not in d] for w, d in (("A", A), ("B", B))}
for w, m in missing.items():
    if m:
        print(f"Annotator {w} has {len(m)} rows without an answer: {', '.join(m[:15])}{' ...' if len(m) > 15 else ''}")

# ---------------------------------------------------------------------------------------- disagreements A vs B
DISCUSS = HERE / "to_discuss.xlsx"
agreed = {}
if DISCUSS.exists():
    for r in load_workbook(DISCUSS)["Discuss"].iter_rows(min_row=2, values_only=True):
        if r[0] is not None and r[5]:
            agreed[str(r[0])] = LABELS.get(str(r[5]).strip().upper())
split = [n for n in key if A.get(n) and B.get(n) and A[n] != B[n]]
if split and not DISCUSS.exists():
    back = {v: k.capitalize() for k, v in LABELS.items()}
    wb = Workbook()
    ws = wb.active
    ws.title = "Discuss"
    ws.append(["#", "Note statement", "A said", "B said", "Why (A and B notes)", "Agreed answer"])
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F")
    notes = {}
    for who in "AB":
        for r in load_workbook(HERE / f"annotator_{who}.xlsx")["Label"].iter_rows(min_row=2, values_only=True):
            if r[0] is not None and r[6]:
                notes.setdefault(str(r[0]), []).append(f"{who}: {r[6]}")
    for n in split:
        ws.append([int(n), key[n]["text"], back[A[n]], back[B[n]], "\n".join(notes.get(n, [])), None])
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    for col, w in zip("ABCDEF", (5, 70, 10, 10, 50, 16)):
        ws.column_dimensions[col].width = w
    dv = DataValidation(type="list", formula1='"Yes,Partly,No"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"F2:F{len(split) + 1}")
    wb.save(DISCUSS)
    print(f"\n{len(split)} statements were labelled differently by A and B. Open {DISCUSS.name}, use the row number "
          f"to find each one on the Label tab, agree on an answer together, then run this script again.")

consensus = {}
for n in key:
    if A.get(n) and A.get(n) == B.get(n):
        consensus[n] = A[n]
    elif agreed.get(n):
        consensus[n] = agreed[n]

# ---------------------------------------------------------------------------------------- agreement
CATS = ("SUPPORTED", "PARTIAL", "UNSUPPORTED")


def kappa_w(pairs: list[tuple[str, str, float]], cats) -> float | None:
    """Cohen's kappa with per-item weights (all weights 1 gives the usual kappa)."""
    tot = sum(w for _, _, w in pairs)
    if not tot:
        return None
    po = sum(w for x, y, w in pairs if x == y) / tot
    px, py = defaultdict(float), defaultdict(float)
    for x, y, w in pairs:
        px[x] += w / tot
        py[y] += w / tot
    pe = sum(px[c] * py[c] for c in cats)
    return round((po - pe) / (1 - pe), 3) if pe < 1 else None


def compare(x: dict, y: dict, weighted: bool = False) -> dict:
    res = {}
    for name, f, cats in (("three_labels", lambda v: v, CATS),
                          ("supported_vs_not", lambda v: "S" if v == "SUPPORTED" else "N", ("S", "N"))):
        ps = [(f(x[n]), f(y[n]), key[n]["weight"] if weighted else 1.0) for n in key if x.get(n) and y.get(n)]
        tot = sum(w for *_, w in ps)
        res[name] = {"n": len(ps), "agree_pct": round(100 * sum(w for a, b, w in ps if a == b) / tot, 1) if tot else None,
                     "kappa": kappa_w(ps, cats)}
    return res


judge = {j: {n: key[n]["labels"][j] for n in key} for j in (J1, J2)}
out = {"A vs B": compare(A, B)}
for j in (J1, J2):
    out[f"A vs {j}"] = compare(A, judge[j])
    out[f"B vs {j}"] = compare(B, judge[j])
    out[f"consensus vs {j}"] = compare(consensus, judge[j])
    out[f"consensus vs {j} (weighted to all statements)"] = compare(consensus, judge[j], weighted=True)

# tie-break: statements where the judges disagree
tie = Counter()
for n in key:
    if key[n]["judges_agree"] or not consensus.get(n):
        continue
    h, a, b = consensus[n], judge[J1][n], judge[J2][n]
    tie["primary" if h == a else "second" if h == b else "neither"] += 1
out["judges_disagree_tiebreak"] = dict(tie)
out["consensus_labels"] = dict(Counter(consensus.values()))
out["unresolved"] = [n for n in key if n not in consensus]
(HERE / "agreement.json").write_text(json.dumps(out, indent=2), encoding="utf-8")

# ---------------------------------------------------------------------------------------- plain summary
def line(label: str, r: dict) -> str:
    t, s = r["three_labels"], r["supported_vs_not"]
    if not t["n"]:
        return f"  {label}: no rows yet"
    return (f"  {label}: agree on {t['agree_pct']}% (kappa {t['kappa']}); supported vs not: {s['agree_pct']}% "
            f"(kappa {s['kappa']})   [{t['n']} statements]")


print("\nHuman check summary")
print(line("Annotator A vs annotator B", out["A vs B"]))
for j in (J1, J2):
    print(line(f"People vs {NAMES[j]}", out[f"consensus vs {j}"]))
    print(line(f"  same, weighted to all statements", out[f"consensus vs {j} (weighted to all statements)"]))
if tie:
    print(f"  Where the judges disagree ({sum(tie.values())} statements), people sided with the primary judge "
          f"{tie['primary']} times, the second judge {tie['second']} times, and neither {tie['neither']} times.")
if out["unresolved"]:
    print(f"  {len(out['unresolved'])} statements have no consensus yet (unanswered, or not settled in "
          f"{DISCUSS.name}).")
print(f"\nFull numbers: {HERE / 'agreement.json'}")
