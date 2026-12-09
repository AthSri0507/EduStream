# Experiment register (written 3 Dec 2026)

Code state for everything below: commit `920add2` plus the uncommitted files copied to
`live_series_2026-11-25_30/` (sha256 in `snapshot_2026-12-03.json`). Earlier experiments ran on earlier code; the
commit noted for them is the last commit before the run, and the working tree held uncommitted changes in each case,
so they cannot be checked out exactly. Library versions: `requirements-eval.lock.txt`. Settings in `.env` are not
recorded here (the file holds the API key and is never read by these scripts); any value set there overrides the
defaults in the snapshot.

| Experiment | Dates | Code (last commit) | Mode | Model settings | Seeds | Inputs | Outputs |
|---|---|---|---|---|---|---|---|
| Pilot runs 1-3 (L1) | 29-31 Oct | 224f250 + changes | real-time replay, lexical rule | generators T = 0.2, reasoning low | none | L1 recording | `bench/results/coverage_*`, `verify_hypothesis_*` |
| Recognition benchmark (L2-L5) | Oct | (see bench/whisper_*.py) | offline decoding | Whisper base.en, beam 5, T = 0, VAD, no previous-text conditioning; retry: repetition penalty 1.3 | none | MIT recordings + captions | `bench/results/whisper_*` |
| Note replays (L1-L5) | 13-14 Nov | ad7062b + changes | offline replay, LLM cache on | generators T = 0.2; routing to the other model when rate-limited | none (cache makes them repeatable) | `paper/eval/data/*_chunks.jsonl` | `results[/<lecture>]/` |
| Offline verifier | Nov | ad7062b + changes | judges' context | gpt-oss-20b, T = 0, batch 30 | none | replay raw statements | `results[/<lecture>]/verifier.jsonl` |
| Judges | Nov | - | segment ±90 s, batches of 30 | qwen3.8-27b (reasoning hidden), gpt-oss-120b (reasoning low), T = 0 | none | statements | `statements.jsonl` labels |
| Human check | 22 Nov | - | 80 statements | - | 20261122 (`make_annotation_sheet.py`) | annotation sheets | `human_check/agreement.json` |
| MiniCheck | Nov | - | CPU | flan-t5-large, default threshold | none | the 80 statements | `results/minicheck.jsonl` |
| Live series (5 runs) | 25-30 Nov | 920add2 + verifier change | real-time replay, split check | as above; verifier T = 0, BATCH 30, WAIT_S 5, RETRY_TOKENS 1500, CONTEXT_S 360 | none | lecture recordings | `results/live/<run>/` |
| Retrieval benchmark | 28 Oct | (bench/retrieval_eval.py) | offline index | bge-small-en-v1.5, MIN_SIMILARITY 0.55, RRF_K 60, TOP_EACH 20 | none | 10 s transcripts of L2, L4 | `bench/results/retrieval_eval.json` |
| Retrieval sweep | 3 Dec | 920add2 + changes | offline | as above, settings varied | none | same | `results/retrieval_sweep.json` |
| Worker failover | Oct | - | real-time replay, 3 × 8-min excerpts, models on | - | - | demo lectures | `bench/results/verify_rehearsal_failover.json` |
| Note-agent kills (current agent) | 28 Oct | - | real-time replay, 3 × 8-min excerpts, models off, 10 kills | - | - | demo lectures | `bench/results/verify_n3_kills.json` |
| Revised statistics | 3 Dec | - | no model calls | - | 20261203, 10,000 replicates | statement files | `results/stats_revised.json` |
| Verifier rules, replay (operational) | 3 Dec | - | no model calls | - | - | replay artefacts | `results/audit_verifier_rules.json` |
| Verifier rules, live context | 3 Dec | - | no model calls | - | - | live artefacts | `results/verifier_live_context.json` |
| E1 table rows with headers | 3 Dec | 920add2 + changes | 7 judge calls (4 + 4 rows, both judges) | judges as above, T = 0 | none | live L3, update 10 table | `results/e1_table_rows.json`; `*_e1.json` |
| Match validation | 3 Dec | - | no model calls; 49 pairs inspected (by the assistant, to be confirmed) | - | 20261203 | all statement files | `results/match_validation*.json` |
| Strict matching (sensitivity) | 3 Dec | - | no model calls; match within own update / pass | - | 20261203 | all statement files | `results/match_strict_summary.json`, `*_strict.json` |
| E3 B1 (void attempt) | 3 Dec 13:41 | 920add2 + changes | Ctrl+C not delivered (inherited ignore flag); unintended hard kill | models off | - | demo lectures, 480 s | `results/faults/b1_clean_stop_VOID_1345/VOID.md` |
| E3 B1 controlled broker stop | 3 Dec 13:50 | same | Ctrl+C at +180 s, restart after 30 s | models off | - | demo lectures, 3 × 480 s | `results/faults/b1_clean_stop/` |
| E3 B2 broker hard kill | 3 Dec 15:42 | same | taskkill /F at +180 s, restart after 30 s | models off | - | same | `results/faults/b2_hard_kill_30s/` |
| E3 B3 broker hard kill, long | 3 Dec 15:54 | same | taskkill /F at +180 s, restart after 150 s (> 120 s delivery timeout) | models off | - | same | `results/faults/b3_hard_kill_150s/` |
| E2 note-agent kills | 3 Dec 16:12 | same | 10 kills planned, 5 executed (lectures ended first) | models on, LLM_NOTES_TPM_SHARE 1.0 | - | same | `results/faults/e2_note_agent_kills/` |
| Fault analysis | 3 Dec | - | no model calls | - | - | fault folders | `results/fault_analysis.json`, `faults/*/analysis.json` |

Fault trials: `fault_harness.py` (B1-B3, E2) and `fault_analysis.py`. Harness fixes made between trials (none changes a
criterion): Ctrl+C re-enabled before start-up (after the void B1 attempt); committed-offset snapshot on the kafka-python
3.x API; abort instead of hard kill when a clean stop fails; give-up rule waits 240 s past the lecture end (B2 ran with
the older rule; its final passes were logged before the dump); rotated Kafka logs collected (B3 re-collected).

Open provenance items (author answers needed): the per-minute token limit in force (only the 200k daily limit is
recorded), the origin of the three dead-letter records in the 30 Oct database, and which `.env` overrides, if
any, were active in each experiment.
