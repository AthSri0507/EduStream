"""The transcript verifier (agents/verifier.py) and how study_notes uses its verdicts: the verdict replaces the lexical
overlap threshold for content, data values are still checked deterministically, and without a complete answer the
lexical threshold applies as before. No network: a fake client."""

from collections import Counter

from agents import study_notes as sn
from agents import verifier
from agents.llm import Result
from tests.test_study_notes import CHUNKS


def validate(raw, verdicts):
    flags, stats = [], Counter()
    return sn.validate(raw, CHUNKS, flags, stats, [], False, verdicts=verdicts), flags, stats


PARAPHRASE = "Machines carry out arithmetic extremely quickly."       # true to the lecture, few shared words
INVENTED_VALUE = "A computer performs 472 calculations per second."   # data values: decimals or above ten
RAW = {"kind": "para", "lead": "What a computer does", "quote": "It performs calculations, a billion calculations",
       "text": f"A computer performs calculations, a billion per second. {PARAPHRASE} It remembers the results."}


def test_a_supported_paraphrase_survives_when_the_verifier_vouches_for_it():
    lexical, _, _ = validate(RAW, None)
    assert PARAPHRASE not in (lexical or {}).get("sentences", [])        # the overlap threshold drops it
    verdicts = {s: True for s in sn.split_sentences(RAW["text"])}
    el, _, stats = validate(RAW, verdicts)
    assert PARAPHRASE in el["sentences"] and stats["sentences_kept"] == 3


def test_a_sentence_the_verifier_rejects_is_removed_even_with_high_overlap():
    verdicts = {s: True for s in sn.split_sentences(RAW["text"])}
    verdicts["It remembers the results."] = False
    el, flags, stats = validate(RAW, verdicts)
    assert "It remembers the results." not in el["sentences"]
    assert stats["sentences_verifier_rejected"] == 1 and any("(verifier)" in f for f in flags)


def test_an_unsaid_value_is_rejected_even_when_the_verifier_accepts_it():
    raw = {**RAW, "text": f"{INVENTED_VALUE} It remembers the results in memory."}
    el, flags, stats = validate(raw, {s: True for s in sn.split_sentences(raw["text"])})
    assert el is None or INVENTED_VALUE not in el["sentences"]
    assert stats["sentences_number_unsaid"] == 1


def test_sentences_without_a_verdict_fall_back_to_the_lexical_threshold():
    el_none, _, _ = validate(RAW, None)
    el_empty, _, _ = validate(RAW, {})
    assert el_none == el_empty


class FakeClient:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def complete_json(self, system, user, **kw):
        self.calls.append((system, user, kw))
        r = self.replies.pop(0)
        return r if isinstance(r, Result) else Result(True, data=r, model="openai/gpt-oss-20b")


REPLY = {"elements": [{"kind": "para", "text": "First claim. Second claim."},
                      {"kind": "steps", "items": ["Step one", {"text": "Step two"}]}]}


def test_check_asks_once_for_every_candidate_and_maps_the_verdicts(monkeypatch):
    monkeypatch.setenv("NOTES_VERIFIER", "on")
    client = FakeClient([{"verdicts": [{"id": 1, "verdict": "SUPPORTED"}, {"id": 2, "verdict": "UNSUPPORTED"},
                                       {"id": 3, "verdict": "SUPPORTED"}, {"id": 4, "verdict": "supported"}]}])
    out = verifier.check(client, REPLY, CHUNKS)
    assert out == {"First claim.": True, "Second claim.": False, "Step one": True, "Step two": True}
    system, user, kw = client.calls[0]
    assert system == verifier.SYSTEM and kw["first_only"] and kw["prefer"] == verifier.LIVE_MODEL
    assert "[00:20] Declarative knowledge" in user


def test_missing_verdicts_are_asked_again_then_the_update_falls_back(monkeypatch):
    monkeypatch.setenv("NOTES_VERIFIER", "on")
    partial = {"verdicts": [{"id": 1, "verdict": "SUPPORTED"}]}
    client = FakeClient([partial, {"verdicts": [{"id": 1, "verdict": "SUPPORTED"}]}])
    assert verifier.check(client, REPLY, CHUNKS) is None           # still incomplete: lexical rule for the lot
    assert len(client.calls) == 2 and client.calls[1][2]["max_tokens"] >= 1500


def test_a_live_update_is_verified_against_the_last_minutes_said_before_it():
    earlier = [{"chunk_id": i, "start_time": 10.0 * i, "end_time": 10.0 * (i + 1), "text": f"c{i}"} for i in range(60)]
    update = earlier[51:]                                          # 510-600 s
    ctx = verifier.context(earlier, update, seconds=120)
    assert [c["chunk_id"] for c in ctx] == list(range(48, 60))     # 480-600 s, in order, no duplicates
    assert verifier.context(earlier, []) == []


def test_an_unavailable_or_disabled_verifier_returns_none(monkeypatch):
    monkeypatch.setenv("NOTES_VERIFIER", "on")
    assert verifier.check(FakeClient([Result(False, reason="all_failed")]), REPLY, CHUNKS) is None
    monkeypatch.setenv("NOTES_VERIFIER", "off")
    client = FakeClient([])
    assert verifier.check(client, REPLY, CHUNKS) is None and client.calls == []


def test_the_verifier_asks_at_temperature_zero_and_a_topic_pass_can_wait_longer(monkeypatch):
    monkeypatch.setenv("NOTES_VERIFIER", "on")
    ok = {"verdicts": [{"id": i, "verdict": "SUPPORTED"} for i in range(1, 5)]}
    client = FakeClient([ok, ok])
    verifier.check(client, REPLY, CHUNKS)
    verifier.check(client, REPLY, CHUNKS, wait_s=verifier.PASS_WAIT_S)
    (_, _, live_kw), (_, _, pass_kw) = client.calls
    assert live_kw["temperature"] == pass_kw["temperature"] == 0.0
    assert live_kw["wait_s"] == verifier.WAIT_S and pass_kw["wait_s"] == verifier.PASS_WAIT_S
    assert verifier.PASS_WAIT_S <= verifier.WAIT_S        # a longer wait starves the next live update (23 Nov)


def test_a_reply_rejected_with_http_400_is_asked_once_more_with_a_larger_budget(monkeypatch):
    monkeypatch.setenv("NOTES_VERIFIER", "on")
    rejected = Result(False, reason="all_failed", attempts=[("openai/gpt-oss-20b", "HTTP 400")])
    ok = {"verdicts": [{"id": i, "verdict": "SUPPORTED"} for i in range(1, 5)]}
    client = FakeClient([rejected, ok])
    assert verifier.check(client, REPLY, CHUNKS) == {t: True for t in verifier.candidates(REPLY)}
    first, second = client.calls[1][2]["max_tokens"], client.calls[0][2]["max_tokens"]
    assert first > second and first >= verifier.RETRY_TOKENS


def test_a_call_held_back_by_the_budget_is_not_retried(monkeypatch):
    monkeypatch.setenv("NOTES_VERIFIER", "on")
    held = Result(False, reason="all_failed", attempts=[("openai/gpt-oss-20b", "local_budget")])
    client = FakeClient([held])
    assert verifier.check(client, REPLY, CHUNKS) is None and len(client.calls) == 1
