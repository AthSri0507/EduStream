"""Transcript verifier: a small language model asks, for every sentence a note model proposed, whether the transcript
supports it (paper, Section V; paper/eval/verifier_baseline.py measured it on 907 raw statements of five lectures).

The check is split by job:
  * values: study_notes.unsaid_numbers() still rejects any data value that was not said (deterministic, no call);
  * everything else: the verifier's SUPPORTED / UNSUPPORTED verdict replaces the lexical overlap threshold
    (study_notes.SENTENCE_MIN), which discarded many correct paraphrases.
If the verifier is switched off, over its budget or unavailable, check() returns None and the lexical threshold
applies as before, so the notes never wait for it.

One call per live update or consolidation pass, on the notes model's own small model (free tier).
    NOTES_VERIFIER=on|off      default on
"""
from __future__ import annotations

import os

from agents import study_notes as sn
from agents.notebook import LIVE_MODEL

SYSTEM = (
    "You check lecture notes against the lecture transcript before a student sees them. For each numbered "
    "statement decide whether the transcript supports it.\n"
    "SUPPORTED: the lecturer says it, or it follows directly from what was said (paraphrase is fine; the transcript "
    "comes from speech recognition, so read misheard words charitably).\n"
    "UNSUPPORTED: it adds a fact, value, name, condition or claim that the transcript does not contain, or it "
    "contradicts the transcript.\n"
    'Reply as a JSON object {"verdicts": [{"id": 1, "verdict": "SUPPORTED"}, ...]} with one entry per statement.')
BATCH = 30
WAIT_S = 5.0
PASS_WAIT_S = WAIT_S             # a topic pass may not wait longer: 30 s (live run 23 Nov) moved its tokens into the
                                 # minute of the next live update, which then found both models' budgets used and fell
                                 # back to extractive notes every six minutes; a pass checked lexically now and then is
                                 # the smaller loss (live run 22 Nov: 1 of 12 passes)
TEMPERATURE = 0.0                # repeatable verdicts, as in the offline comparison
RETRY_TOKENS = 1500              # reply budget for the one retry after an HTTP 400
CONTEXT_S = 360.0                # transcript a live update's verifier reads: the last six minutes, as far as kept


def enabled() -> bool:
    return os.environ.get("NOTES_VERIFIER", "on").strip().lower() not in ("off", "false", "0", "no")


def candidates(reply: dict) -> list[str]:
    """The texts study_notes checks sentence by sentence, exactly as it will see them: paragraph and example
    sentences (check_sentences) and list items (clean_items). Tables and code keep their own checks."""
    out: list[str] = []
    for raw in reply.get("elements") if isinstance(reply.get("elements"), list) else []:
        if not isinstance(raw, dict):
            continue
        out += [s[:400] for s in sn.split_sentences(raw.get("text"))]
        for key in ("items", "steps"):
            items = raw.get(key)
            for it in items if isinstance(items, list) else []:
                text = str((it.get("text") if isinstance(it, dict) else it) or "").strip()[:220]
                if text:
                    out.append(text)
    return list(dict.fromkeys(s for s in out if s.strip()))


def context(earlier: list[dict], chunks: list[dict], seconds: float = CONTEXT_S) -> list[dict]:
    """The transcript the verifier reads for a live update: the update's own chunks plus what was said before them,
    up to `seconds` in all (measured with a six-minute segment plus 90 s either side; live, only the past exists)."""
    if not chunks:
        return []
    start = chunks[-1]["end_time"] - seconds
    seen = {c["chunk_id"]: c for c in earlier if c["start_time"] >= start}
    seen.update({c["chunk_id"]: c for c in chunks})
    return [seen[k] for k in sorted(seen)]


def transcript(chunks: list[dict]) -> str:
    return "\n".join(f"[{sn.mmss(c['start_time'])}] {c['text']}" for c in chunks if str(c.get("text") or "").strip())


def check(client, reply: dict, chunks: list[dict], wait_s: float = WAIT_S) -> dict[str, bool] | None:
    """{text: supported} for every candidate of the reply, or None when the verifier did not answer for all of
    them (the caller then keeps the lexical threshold for the lot: one rule per update, never a mix)."""
    if not enabled():
        return None
    texts = candidates(reply)
    if not texts:
        return {}
    said = transcript(chunks)
    out: dict[str, bool] = {}

    def ask(part: list[str], max_tokens: int) -> bool:
        notes = "\n".join(f"{j + 1}. {t}" for j, t in enumerate(part))
        user = f"TRANSCRIPT:\n{said}\n\nNOTE STATEMENTS:\n{notes}"
        result = client.complete_json(SYSTEM, user, max_tokens=max_tokens, wait_s=wait_s, first_only=True,
                                      prefer=LIVE_MODEL, temperature=TEMPERATURE)
        if not result.ok and any(r == "HTTP 400" for _, r in result.attempts or []):
            # the provider rejects a reply whose JSON was cut off, mostly when hidden reasoning used up the budget
            # (live run 23 Nov: 2 of 37 calls); once more with room to finish
            result = client.complete_json(SYSTEM, user, max_tokens=RETRY_TOKENS + 80 * len(part), wait_s=wait_s,
                                          first_only=True, prefer=LIVE_MODEL, temperature=TEMPERATURE)
        if not result.ok:
            return False
        for x in (result.data or {}).get("verdicts") or []:
            try:
                j, v = int(x["id"]), str(x.get("verdict", "")).upper()
            except (KeyError, TypeError, ValueError):
                continue
            if 1 <= j <= len(part) and v in ("SUPPORTED", "UNSUPPORTED"):
                out[part[j - 1]] = v == "SUPPORTED"
        return True

    for s0 in range(0, len(texts), BATCH):
        if not ask(texts[s0:s0 + BATCH], 300 + 40 * len(texts[s0:s0 + BATCH])):
            return None
    missing = [t for t in texts if t not in out]
    if missing:                          # hidden reasoning can use up the budget: once more, smaller, larger budget
        for s0 in range(0, len(missing), 10):
            ask(missing[s0:s0 + 10], 1500 + 80 * len(missing[s0:s0 + 10]))
    return out if len(out) == len(texts) else None
