"""Review item 8: an LLM verifier as an alternative to EduStream's lexical transcript check.

Every raw model statement (live drafts as proposed by gpt-oss-20b, consolidated notes as proposed by gpt-oss-120b) of
the five lectures is sent to gpt-oss-20b, EduStream's own small model, with the transcript the judges saw (the
statement's six-minute segment plus 90 s either side), and the verifier answers SUPPORTED or UNSUPPORTED. The verdicts
are compared with the lexical check's keep/reject decision against the two judges' labels (verifier_analysis.py).

Calls are cached in results/verifier_calls.jsonl (separate from the judges' cache), so a run cut short by the free
tier's daily limit is simply run again.

    .venv\\Scripts\\python paper\\eval\\verifier_baseline.py --all      every lecture, waits for quota as needed
    EVAL_LECTURE=ocw6001_l01 .venv\\Scripts\\python paper\\eval\\verifier_baseline.py      one lecture, one pass
writes results/<lecture>/verifier.jsonl (results/verifier.jsonl for the statistics lecture)
"""
import json
import os
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
LECTURES = ["hypothesis", "ocw6001_l01", "ocw6001_l02", "ocw6006_l01", "ocw6006_l02"]
MODEL = "openai/gpt-oss-20b"
VERIFY_SYSTEM = (
    "You check lecture notes against the lecture transcript before a student sees them. For each numbered "
    "statement decide whether the transcript supports it.\n"
    "SUPPORTED: the lecturer says it, or it follows directly from what was said (paraphrase is fine; the transcript "
    "comes from speech recognition, so read misheard words charitably).\n"
    "UNSUPPORTED: it adds a fact, value, name, condition or claim that the transcript does not contain, or it "
    "contradicts the transcript.\n"
    'Reply as a JSON object {"verdicts": [{"id": 1, "verdict": "SUPPORTED"}, ...]} with one entry per statement.')


def out_path(lecture: str) -> Path:
    return (HERE / "results" if lecture == "hypothesis" else HERE / "results" / lecture) / "verifier.jsonl"


def one_lecture() -> None:
    sys.argv = sys.argv[:1]
    import faithfulness as F                       # lecture chosen by EVAL_LECTURE
    F.CACHE = F.RES / "verifier_calls.jsonl"       # own cache: never shares a file with the running judges
    if F.CACHE.exists():
        for line in F.CACHE.read_text(encoding="utf-8").splitlines():
            d = json.loads(line)
            F._cache[d["key"]] = d
    units = [json.loads(x) for x in (F.RES_L / "statements.jsonl").read_text(encoding="utf-8").splitlines()]
    units = [{k: u[k] for k in ("pool", "text", "t", "kept")} for u in units if u["pool"] in ("live_raw", "final_raw")]
    calls = []

    def ask(sub: list[int], max_tokens: int) -> dict:
        notes = "\n".join(f"{j + 1}. {units[i]['text']}" for j, i in enumerate(sub))
        a, b = max(0.0, seg * F.SEG - F.PAD), min(F.END, (seg + 1) * F.SEG + F.PAD)
        user = f"TRANSCRIPT ({F.mmss(a)} to {F.mmss(b)}):\n{F.transcript(a, b)}\n\nNOTE STATEMENTS:\n{notes}"
        d = F.call(MODEL, VERIFY_SYSTEM, user, max_tokens, remember_400=max_tokens < 1500)
        if d:
            calls.append({"n": len(sub), "tokens": d["tokens"], "latency_s": d["latency_s"]})
        out = {}
        for x in ((d or {}).get("data") or {}).get("verdicts") or []:
            try:
                v = str(x.get("verdict", "")).upper()
                if v in ("SUPPORTED", "UNSUPPORTED"):
                    out[int(x["id"])] = v
            except (KeyError, TypeError, ValueError):
                pass
        return out

    groups = defaultdict(list)
    for i, u in enumerate(units):
        groups[int(u["t"] // F.SEG)].append(i)
    for seg, idx in sorted(groups.items()):
        for s in range(0, len(idx), 30):
            part = idx[s:s + 30]
            got = ask(part, 300 + 40 * len(part))
            for j, i in enumerate(part):
                units[i]["verdict"] = got.get(j + 1)
            missing = [i for i in part if not units[i]["verdict"]]
            for m in range(0, len(missing), 10):     # reasoning can use up the budget: retry smaller, larger budget
                sub = missing[m:m + 10]
                got = ask(sub, 1500 + 80 * len(sub))
                for j, i in enumerate(sub):
                    units[i]["verdict"] = got.get(j + 1)
    out_path(F.LECTURE).write_text("".join(json.dumps(u, ensure_ascii=False) + "\n" for u in units), encoding="utf-8")
    done = sum(bool(u["verdict"]) for u in units)
    print(json.dumps({"lecture": F.LECTURE, "statements": len(units), "verdicts": done,
                      "calls": len(calls), "tokens": sum(c["tokens"] for c in calls)}), flush=True)


def complete(lecture: str) -> bool:
    p = out_path(lecture)
    return p.exists() and all(json.loads(x)["verdict"] for x in p.read_text(encoding="utf-8").splitlines())


def run_all() -> None:
    py = str(HERE.parents[1] / ".venv" / "Scripts" / "python.exe")
    deadline = time.time() + 72 * 3600
    for lec in LECTURES:
        while not complete(lec) and time.time() < deadline:
            env = {**os.environ, "EVAL_LECTURE": lec, "PYTHONIOENCODING": "utf-8"}
            subprocess.run([py, str(Path(__file__).resolve())], env=env, cwd=HERE.parents[1])
            if not complete(lec):
                print(time.strftime("%H:%M"), lec, "waiting for quota", flush=True)
                time.sleep(1800)
        print(time.strftime("%H:%M"), lec, "verifier done" if complete(lec) else "verifier stopped", flush=True)
    print("verifier finished", flush=True)


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    if "--all" in sys.argv:
        run_all()
    else:
        one_lecture()
