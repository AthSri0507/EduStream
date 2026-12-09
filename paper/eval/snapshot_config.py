"""Record the code, settings and library versions behind the evaluation (reproducibility). No model calls.

Writes paper/eval/configs/:
  snapshot_<date>.json        sha256 of every source file of the pipeline and the evaluation, file times, and every
                              module-level UPPER_CASE constant with a literal value (read with ast, nothing imported,
                              so no settings or keys are loaded); experiment seeds and model settings are among them
  requirements-eval.lock.txt  pip freeze of .venv
  live_series_2026-11-25_30/  a copy of the files that differ from commit 920add2 and were in force during the five
                              counted live runs (agents/verifier.py modified 23 Nov 18:14, after the excluded attempt of
                              23 Nov and before the first counted run on 25 Nov), with their sha256
Settings in .env are NOT read: any value set there overrides the defaults recorded here.

    .venv\\Scripts\\python paper\\eval\\snapshot_config.py
"""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE / "configs"
SOURCES = ["agents/*.py", "common/*.py", "producer/*.py", "storage/*.py", "summarizer/**/*.py", "dashboard/*.py",
           "bench/*.py", "bench/*.ps1", "scripts/*.ps1", "tools/*.py", "schemas/**/*", "paper/eval/*.py",
           "stream_processor/src/main/**/*.java", "stream_processor/pom.xml", "requirements.txt", ".env.example"]
LIVE_SERIES_FILES = ["agents/verifier.py", "tests/test_verifier.py", "tests/test_verifier_budget.py"]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def constants(p: Path) -> dict:
    try:
        tree = ast.parse(p.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return {}
    out = {}
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, ast.AnnAssign) and node.value is not None else [])
        pairs = []
        for t in targets:
            if isinstance(t, ast.Tuple) and isinstance(node.value, ast.Tuple) and len(t.elts) == len(node.value.elts):
                pairs += list(zip(t.elts, node.value.elts))
            else:
                pairs.append((t, node.value))
        for t, val in pairs:
            if isinstance(t, ast.Name) and t.id.isupper() and len(t.id) > 1:
                try:
                    value = ast.literal_eval(val)
                except (ValueError, SyntaxError, TypeError):
                    continue
                if isinstance(value, (set, frozenset)):
                    value = sorted(value, key=str)
                if any(k in t.id for k in ("KEY", "TOKEN_SECRET", "PASSWORD")):
                    continue
                out[t.id] = value if not isinstance(value, bytes) else value.decode("latin-1")
    return out


def main() -> None:
    OUT.mkdir(exist_ok=True)
    files = sorted({p for pat in SOURCES for p in ROOT.glob(pat) if p.is_file() and "__pycache__" not in p.parts})
    snap = {"written": dt.datetime.now().isoformat(timespec="seconds"),
            "note": "values in .env (not read) override the defaults below; code state = commit 920add2 plus the "
                    "uncommitted files listed under live_series",
            "python": sys.version.split()[0], "files": {}, "constants": {}}
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        snap["files"][rel] = {"sha256": sha(p),
                              "modified": dt.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="minutes")}
        if p.suffix == ".py":
            c = constants(p)
            if c:
                snap["constants"][rel] = c
    live = OUT / "live_series_2026-11-25_30"
    live.mkdir(exist_ok=True)
    snap["live_series"] = {"runs": ["ocw6001_l02_live_1125", "ocw6006_l01_live_1126", "ocw6006_l02_live_1127",
                                    "ocw6001_l01_live_1128", "hypothesis_live_1130"], "files": {}}
    for rel in LIVE_SERIES_FILES:
        src = ROOT / rel
        if src.exists():
            dst = live / rel.replace("/", "__")
            shutil.copy2(src, dst)
            snap["live_series"]["files"][rel] = {
                "sha256": sha(src), "copy": dst.relative_to(ROOT).as_posix(),
                "modified": dt.datetime.fromtimestamp(src.stat().st_mtime).isoformat(timespec="minutes")}
    freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True).stdout
    (OUT / "requirements-eval.lock.txt").write_text(freeze, encoding="utf-8")
    snap["pip_freeze_sha256"] = hashlib.sha256(freeze.encode()).hexdigest()
    name = OUT / f"snapshot_{dt.date.today().isoformat()}.json"
    name.write_text(json.dumps(snap, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"{len(files)} files, {sum(map(len, snap['constants'].values()))} constants -> {name.name}; "
          f"{len(freeze.splitlines())} packages; live-series copies: {list(snap['live_series']['files'])}")


if __name__ == "__main__":
    main()
