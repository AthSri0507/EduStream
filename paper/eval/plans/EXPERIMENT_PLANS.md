# Proposed experiments (3 Dec 2026). None has been run.

Token figures come from the five counted live runs (249.8 lecture-minutes):

- the small model (gpt-oss-20b) used 514,843 tokens, about 2,060 per lecture-minute;
- the large model (gpt-oss-120b) used 142,231 tokens, about 570 per lecture-minute;
- one draft update with its verifier call costs about 3,030 tokens, and one topic pass about 3,230;
- a judge call costs about 2,400 tokens on median (`results/calls.jsonl`).

The daily allowance is 200,000 tokens per model. The per-minute limit is unconfirmed: the code paces at 7,000–8,000 tokens per minute.

## E1. Re-judge the table rows with their column headers (model calls: about 5,000 tokens)

**Why.** `faithfulness.units_of` joins a table row's cells with " | " and drops the column names and caption. The live series has 7 such rows (L3, 16:00, a truth table for and/or/not): 4 proposed and 3 stored. The primary judge labelled all 7 unsupported. They are 7 of the 22 unsupported stored live drafts. No replay statement is a table row.

**What.**
1. Build each row as `<caption>: <col1> = <v1>, <col2> = <v2>, ...`, taking the columns from the raw reply and from the stored element body.
2. Send the 7 rows to the primary judge with the same prompt, the same segment context (12:00–18:00 ± 90 s), temperature 0, in one batch.
3. Optionally send them to the second judge as well.

**Report.** The original and the corrected labels side by side, and `tab:live` with both versions.

**Cost.** One call to qwen3.8-27b (about 2,500 tokens) plus, optionally, one to gpt-oss-120b (about 2,300).

**Also fix.** The `kept` matcher compares content words. Rows made only of "True"/"False" all look alike to it, so the kept/added split for these rows is unreliable. Match table rows on the full cell sequence instead. No model calls are needed for this.

## E2. Note-agent fault injection with models on (model calls: about 80,000–140,000 small-model and 15,000–25,000 large-model tokens)

**Question.** With the current note agent, models and verifier enabled, do hard crashes lose, duplicate or reorder any record, and does the agent rebuild its state from Kafka? The question is not whether it writes identical notes: model replies differ between calls.

**Set-up.**
- Code as in the live series: commit 920add2 plus the verifier change.
- Three 8-minute excerpts played at once, as in the 28 Oct test with models off, so the two runs can be compared: `python -m producer.lecture_source --demo --limit-seconds 480`.
- Three transcription workers.

**Faults.**
- 10 hard kills of the note agent: `bench/kill_python_module.ps1 -Module agents.note_agent`. `run_component.ps1` restarts the agent.
- The kills are spread over the run and logged to `run/faults.csv`.
- Each kill is classified from the agent's last log line before it:
  - (a) idle;
  - (b) during a draft call;
  - (c) during a verifier call;
  - (d) during a consolidation call;
  - (e) between produce and commit.
- At least two kills should fall in each of (b)–(d). Phase (e) is a window of milliseconds and will rarely be hit by chance. Hitting it deliberately needs a test-only switch, e.g. `FAULT_EXIT_AFTER_PRODUCE=n`, which exits after the n-th produce and before its commit. That is a code change and is proposed separately.

**Checks.**
- **Already in `bench/verify_run.py`:**
  - completeness;
  - each window, update and pass exactly once;
  - every window in exactly one update;
  - passes back to back;
  - finished once;
  - database = topics;
  - no late drops;
  - DLQ as expected.
- **Added for this test** (a separate script, so `verify_run.py` stays unchanged):
  - (i) per partition, the notebook topic holds update indices in increasing order, with no gap and no repeat;
  - (ii) passes in increasing order;
  - (iii) after the run, the note-agent group's committed offset equals the end offset of every partition of `window_summaries`;
  - (iv) for each restart, the records read by the rebuild (`memory_rebuilt` log) equal the notebook records that partition held at the kill;
  - (v) the first window processed after a restart is the first one not yet in an update (no window skipped, none redone into a second update);
  - (vi) time from kill to the first record produced after the restart.
- **Not required:** identical note text. Report the generator per update (model / extractive) so the reader can see how many updates the kills pushed to the fallback.

**Cost.**
- 24 lecture-minutes: about 49,000 small-model and 14,000 large-model tokens.
- Each kill during a call repeats that call: about 3,000 tokens per lecture affected, up to about 9,000 per kill.
- Three lectures at once draw about 6,200 small-model tokens per minute on average, close to the per-minute limit, so some calls will wait or fall back. That does not affect the delivery checks.
- If fewer fallbacks are wanted, run two lectures instead, at about 4,100 per minute.

**Time.** About 15 minutes of running plus set-up. Run it on a day with no other model-using experiment.

## E3. Kafka broker stop and restart (no model calls; models off)

**Question.** What happens to the application when the single broker stops and comes back?

**What this does not test.** It is not a test of broker availability or replication. With one broker and replication factor 1, the whole pipeline has no Kafka while the broker is down, and data survives only through the broker's own log on disk.

**Set-up.** As in E2, but with `LLM_ENABLED=false`, so the result depends on no external service. Each trial is a fresh run (`scripts/reset.ps1`).

**Trials** (2 per condition if time allows):

| Trial | Fault | Outage |
|---|---|---|
| B1 | clean stop (`kafka-server-stop`) | 30 s, at minute 3 |
| B2 | hard kill of the broker JVM (`taskkill /F /T` on the broker pid) | 30 s, at minute 3 |
| B3 | hard kill | 150 s: longer than the producers' `delivery.timeout.ms` of 120 s |

**What the code implies, to be confirmed:**
- **Producers.** They block in `send_and_wait` and retry until the delivery timeout. In B1 and B2 they should continue after the restart with no duplicate, since they are idempotent with `acks=all`.
- **B3, lecture source.** `producer.lecture_source` aborts the lecture on `ProduceFailed`, so the rest of the lecture is never sent. This is application-level loss at the source, not loss by Kafka.
- **B3, workers.** They exit with `EXIT_PRODUCE_FAILED`, are restarted, and resume from their committed offsets.
- **Kafka Streams.** It runs at-least-once, so a duplicate window is possible if its task fails. The once-only checks would catch one.

**Checks.**
- the E2 checks plus `verify_run --db`;
- chunks produced against chunks sent (source log);
- LATE_DROP count;
- time from restart to the first new record on each topic;
- peak consumer lag (lag table).

**Report.** Separately:
- (1) application-level recovery: offsets, restarts, deduplication, the source's behaviour;
- (2) what a single broker cannot provide: availability during the outage, and durability against disk loss or an OS crash. With replication factor 1, an acknowledged record can be lost if the machine fails before the page cache is flushed.

**Optional** (about 50,000 small-model and 14,000 large-model tokens): repeat B2 with models on, to see the effect on note delays.

## E4. Offline verifier on the replay statements with the live context (model calls: about 300,000 small-model tokens over two days)

The live series already gives the verifier's verdicts in its real live context for 866 statements (`results/verifier_live_context.json`), at no extra cost. Re-verifying the 907 replay statements with the live context would take about 212 calls × about 1,400 tokens. It would mainly let the offline and live verdicts be compared on the same statements. **I do not recommend it** unless a reviewer asks for it.

## Not proposed

- Repeated live runs for run-to-run variance: about 105,000 small-model tokens per lecture.
- A real classroom capture: it needs a lecturer's consent.
- A larger human sample: annotator time, and the identity and consent questions are still open.

All three remain worthwhile, but they are beyond what this revision needs.
