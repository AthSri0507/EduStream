"""The raw-reply log of the live note agent (agents/raw_log.py): every call passes through unchanged and is written
with its stage and context; a logging failure never reaches the agent; the switch turns it off. No network."""

import json

from agents import raw_log
from agents.llm import Result


class FakeClient:
    def __init__(self, result):
        self.result, self.calls = result, []

    def complete_json(self, system, user, max_tokens=1500, **kw):
        self.calls.append((system, user, max_tokens, kw))
        return self.result


OK = Result(ok=True, data={"notes": [{"text": "A hypothesis is a claim."}]}, model="openai/gpt-oss-20b",
            latency_s=0.7, prompt_tokens=900, completion_tokens=300)


def lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_each_call_is_passed_through_and_logged_with_stage_and_context(tmp_path):
    client = FakeClient(OK)
    rec = raw_log.Recorder(client, {"LIVE": "live", "VERIFY": "verifier"}, default="consolidation",
                           directory=tmp_path)
    rec.set(video_id="lecture_1", update=4)
    assert client.complete_json("LIVE", "transcript", max_tokens=800, wait_s=20) is OK
    client.complete_json("VERIFY", "statements")
    rec.set(video_id="lecture_1", pass_start=0.0, pass_end=360.0, mode="normal")
    client.complete_json("a consolidation prompt", "drafts")
    rows = lines(tmp_path / "lecture_1.jsonl")
    assert [r["stage"] for r in rows] == ["live", "verifier", "consolidation"]
    assert rows[0]["update"] == 4 and rows[0]["tokens"] == 1200 and rows[0]["max_tokens"] == 800
    assert rows[0]["data"] == OK.data and rows[0]["user"] == "transcript"
    assert rows[2]["pass_end"] == 360.0 and "update" not in rows[2]
    assert client.calls[0][3] == {"wait_s": 20}                      # keyword arguments reach the client


def test_a_failed_call_is_logged_without_data(tmp_path):
    failed = Result(ok=False, model=None, reason="rate_limited", attempts=[("openai/gpt-oss-20b", "429")])
    client = FakeClient(failed)
    rec = raw_log.Recorder(client, {}, directory=tmp_path)
    rec.set(video_id="v")
    assert client.complete_json("x", "y") is failed
    row = lines(tmp_path / "v.jsonl")[0]
    assert row["ok"] is False and row["data"] is None and row["reason"] == "rate_limited"
    assert row["attempts"] == [["openai/gpt-oss-20b", "429"]]


def test_a_logging_failure_never_reaches_the_agent(tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x")                                          # the directory cannot be created
    client = FakeClient(OK)
    raw_log.Recorder(client, {}, directory=blocker / "sub")
    assert client.complete_json("x", "y") is OK


def test_odd_video_ids_make_safe_file_names(tmp_path):
    client = FakeClient(OK)
    rec = raw_log.Recorder(client, {}, directory=tmp_path)
    rec.set(video_id="../live class: 5 Nov")
    client.complete_json("x", "y")
    assert [p.name for p in tmp_path.iterdir()] == [".._live_class__5_Nov.jsonl"]


def test_the_switch(monkeypatch):
    monkeypatch.setenv("NOTES_RAW_LOG", "off")
    assert not raw_log.enabled()
    monkeypatch.setenv("NOTES_RAW_LOG", "on")
    assert raw_log.enabled()
    monkeypatch.delenv("NOTES_RAW_LOG")
    assert raw_log.enabled()                                         # on by default in the live agent
