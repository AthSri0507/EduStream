"""Regression test for the per-minute token budget across one live stretch of the note agent, with the small model's
calls in the order a live run makes them. Token sizes are from the 23 Nov live run of a dense lecture (MIT 6.0001
lecture 1): estimates count the full max_tokens, as the client does; actual use is what the provider reported.

  t = 0    live draft update        (waits up to 20 s)
  t = 1    its verifier check       (waits up to verifier.WAIT_S)
  t = 48   topic-pass verifier      (waits up to verifier.PASS_WAIT_S; the pass itself runs on the large model)
  t = 90   next live draft update   (waits up to 20 s)
  t = 91   its verifier check

On 23 Nov two settings each broke this stretch in a live run: a 30 s topic-pass wait pushed the topic check into the
minute of the next update, which then fell back to extractive notes; and the default 60% share of the per-minute
limit held back the topic check itself (7 of 8 passes). The run uses the full allowance and a short wait.
"""

from agents import verifier
from agents.llm import TokenBudget

LIMIT = 8000                                   # Groq free tier, tokens per minute per model
#            name             t    estimate  actual   wait_s
LIVE = ("live update", 0.0, 2800, 1450, 20.0)
LIVE_CHECK = ("update check", 1.0, 1760, 1530, verifier.WAIT_S)
NEXT = ("next live update", 90.0, 2800, 1450, 20.0)
NEXT_CHECK = ("next update check", 91.0, 1760, 1530, verifier.WAIT_S)


def stretch(share: float, pass_wait: float) -> dict[str, bool]:
    """Runs the stretch against the client's budget; True for a call that ran (possibly after waiting)."""
    budget, ran = TokenBudget(int(LIMIT * share), ceiling=LIMIT), {}
    topic = ("topic check", 48.0, 2980, 2200, pass_wait)
    for name, t, estimate, actual, wait in (LIVE, LIVE_CHECK, topic, NEXT, NEXT_CHECK):
        start = t
        while not budget.allows("small", estimate, now=start) and start < t + wait:
            start += 1.0
        ran[name] = budget.allows("small", estimate, now=start)
        if ran[name]:
            budget.record("small", actual, now=start + 0.7)
    return ran


def test_with_the_full_allowance_every_call_of_a_stretch_runs():
    assert all(stretch(1.0, verifier.PASS_WAIT_S).values())


def test_the_topic_check_never_waits_longer_than_an_update_check():
    assert verifier.PASS_WAIT_S <= verifier.WAIT_S


def test_the_two_failures_of_23_november_are_reproduced():
    long_wait = stretch(1.0 * 0.6, 30.0)                  # 60% share, 30 s wait: the next draft update is starved
    assert long_wait["topic check"] and not long_wait["next live update"]
    small_share = stretch(0.6, verifier.PASS_WAIT_S)      # 60% share, short wait: the topic check is held back
    assert not small_share["topic check"] and small_share["next live update"]
