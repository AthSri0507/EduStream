# EduStream

EduStream writes study notes from a lecture while the lecture is still going on. It takes audio from a recording or
from a live online class, transcribes it with Whisper on the CPU, groups the text into 30-second windows with Kafka
Streams, and has a free-tier language model turn each stretch into notes. Every sentence is checked against the
transcript before it is stored. Students read the notes, and ask questions about the lecture, in a Streamlit
dashboard.

Everything runs on one Windows laptop: no GPU, no Docker, no paid API.

```
 lecture file / live class audio
        |  10 s chunks, 16 kHz mono, keyed by lecture
        v
 [video_audio] --> transcription workers (x3, Faster-Whisper base.en, int8 CPU)
                          |
                          v
                  [transcriptions] --> Kafka Streams (Java 17): 30 s event-time windows, 10 s grace
                          |                    |                  \--> [alerts], [dlq]
                          |                    v
                          |           [window_summaries] --> note agent
                          |                                   drafts every 90 s  (gpt-oss-20b)
                          |                                   topics every ~6 min (gpt-oss-120b)
                          |                                   transcript check on every sentence
                          |                                          |
                          v                                          v
                       indexer                                 [final_notes]
                   (bge-small, CPU)                                  |
                          \------------> db-sink --> SQLite <--------/
                                                       |
                                                       v
                                         Streamlit dashboard (:8501)
                                    In class / Revise / System + assistant
```

## How it works

**Ingestion.** `producer/lecture_source.py` plays a file in real time; `producer/live_source.py` records what the
laptop plays during a Zoom, Meet or Teams class (WASAPI loopback, optionally mixed with the microphone). Both send the
same `audio_chunk.v1` records, so nothing downstream can tell a recording from a live class. Records are keyed by
lecture, which keeps each lecture on one partition and in order.

**Transcription.** Three workers share the `transcription-workers` consumer group. If one dies, Kafka hands its
partitions to the others. Decoding runs at temperature 0; a chunk that falls into a repetition loop is decoded once
more with a repetition penalty, which keeps the output reproducible.

**Windowing.** The Streams app in `stream_processor/` groups transcripts by lecture into 30-second tumbling windows on
event time, waits 10 seconds for late chunks and emits each window once. Window state sits in a changelog-backed
store, so a restart picks up where it left off. Invalid records go to `dlq`; silence, poor audio and consumer lag
raise alerts.

**Notes.** The note agent (`agents/note_agent.py`) writes at two time scales. Every 90 seconds the small model drafts
new paragraphs, worked examples and glossary terms; about every six minutes the large model merges the drafts into
topics. If a model call fails, the agent falls back to the most informative transcript sentences, so the notes never
stop. It commits its Kafka offset only after its notes are published and rebuilds its memory from `final_notes` after
a restart.

**Transcript check.** Before a sentence is stored:

1. every number it states (a decimal, or anything above ten) must have been spoken, compared in spoken form
   (`agents/study_notes.py`);
2. a verifier call to the small model (`agents/verifier.py`, temperature 0) decides whether the transcript supports
   it;
3. if the verifier does not answer, a word-overlap rule decides instead.

Filler, near-repeats and sentences without a findable quote are dropped as well.

**Storage and the assistant.** `storage/db_sink.py` is the only process that writes the database: it reads every
topic and stores it in SQLite in batched transactions, so a record read twice after a crash is stored once. The
indexer embeds transcript passages with `bge-small-en-v1.5`. The assistant ranks passages with BM25 and embeddings,
fuses the two rankings and answers only from the lecture, with a timestamp for each point.

### Kafka topics

| Topic | Written by | Read by |
|---|---|---|
| `video_audio` | lecture or live source | transcription workers |
| `transcriptions` | transcription workers | Streams app, indexer, db-sink |
| `window_summaries` | Streams app | note agent, db-sink |
| `final_notes` | note agent | db-sink |
| `user_notes` | dashboard (student additions) | db-sink |
| `alerts`, `dlq` | Streams app, lag monitor | db-sink |

Three partitions each (`dlq` has one), replication factor 1, 7-day retention. Every message is validated against a
versioned JSON Schema in `schemas/`.

## Requirements

- Windows 10 or 11 with PowerShell 5.1+
- Python 3.10
- JDK 17 or newer
- Kafka 4.3.1 unpacked to a path without spaces (default `C:\kafka_2.13-4.3.1`)
- A free Groq API key from https://console.groq.com (no card needed)
- 16 GB of RAM is what it was run with: three workers, the broker, the Streams app and the dashboard together

## Setup

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1          # venv, packages, .env, Whisper models
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -SkipModels   # same, without the ~600 MB model download
powershell -ExecutionPolicy Bypass -File scripts\preflight.ps1      # read-only checks of the environment
.venv\Scripts\python tools\fetch_dataset.py                          # optional: the MIT OpenCourseWare test lectures
```

`setup.ps1` creates `.env` from `.env.example`. Put the Groq key in `.env` and nowhere else.

## Running

Start the broker, the Streams app, three workers, the note agent, the sink, the indexer and the dashboard. Each
component gets its own window and is restarted if it exits with an error:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1 -Minimized
```

`LLM_ENABLED` is `false` in `.env.example` so that development does not use up the free quota; the notes then come
from the extractive fallback. For real notes, set it for the session before starting:

```powershell
$env:LLM_ENABLED = "true"; powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1 -Minimized
```

Then play a lecture:

```powershell
.venv\Scripts\python -m producer.lecture_source --demo                                   # the demo lectures
.venv\Scripts\python -m producer.lecture_source --lecture ocw6001_l01=python_l1          # one lecture from the dataset
.venv\Scripts\python -m producer.lecture_source --file "lecture.mkv" --video-id stats_0208 --title "Statistics"
```

or record a live class from the laptop's speakers:

```powershell
.venv\Scripts\python -m producer.live_source --list-devices
.venv\Scripts\python -m producer.live_source --video-id dbms_live_1030 --title "DBMS, live 30 Oct"
.venv\Scripts\python -m producer.live_source --video-id dbms_live_1030 --with-mic      # when you are the lecturer
```

Open http://localhost:8501. Stop everything with `scripts\stop_all.ps1`.

| Script | Use |
|---|---|
| `scripts\stop_all.ps1` | stop every component |
| `scripts\reset.ps1` | delete all topics, Streams state and the database, and reformat the broker |
| `scripts\snapshot.ps1 save <name>` / `restore <name>` / `list` | save and restore the databases |
| `scripts\kill.ps1 -Name w2` | stop one component for good, to watch Kafka fail over |

## Configuration

All settings live in `.env` and can be overridden by environment variables. The ones you are most likely to change:

| Setting | Default | Meaning |
|---|---|---|
| `LLM_ENABLED` | `false` | call the models; off means extractive notes only |
| `LLM_NOTES_LIVE_MODEL` | `openai/gpt-oss-20b` | model for the 90-second drafts and the verifier |
| `LLM_NOTES_FIRST_MODEL` | `openai/gpt-oss-120b` | model for topic consolidation |
| `NOTES_VERIFIER` | `on` | LLM verifier; `off` leaves content to the word-overlap rule |
| `NOTES_RAW_LOG` | `on` | save every raw model reply, with its tokens, to `data/raw_replies/` |
| `WHISPER_MODEL` | `base.en` | Whisper model size |
| `CHUNK_SECONDS`, `WINDOW_SECONDS`, `GRACE_SECONDS` | `10`, `30`, `10` | audio chunk, window and grace lengths |
| `NOTE_UPDATE_S` | `90` | lecture seconds per draft update |
| `LLM_TPM_LIMIT`, `LLM_NOTES_TPM_SHARE` | `8000`, `0.6` | per-minute token budget and the note agent's share of it |

## Checking a run

`bench/verify_run.py` reads every topic from the beginning and checks a finished run: all chunks transcribed once,
each window emitted once and never before its grace period ended, one draft update per 90-second block, topic passes
numbered without gaps, no late drops, an empty DLQ, and a database that matches the topics record for record.

```powershell
.venv\Scripts\python -m bench.verify_run --label my_run --db
.venv\Scripts\python -m tools.tap final_notes --from-beginning      # read any topic from the console
```

## Tests

```powershell
.venv\Scripts\python -m pytest -q                       # Python: no network, no broker needed
cd stream_processor; .\mvnw.cmd test                    # Streams topology, alert rules, message contract
```

## Measured on one laptop

Intel Core i5-12500H, 16 GB RAM, no GPU, Groq free tier:

| | |
|---|---|
| Word error rate, 10 s chunks, four MIT OCW lectures | 10.0% |
| Real-time factor, one worker / three workers sharing the CPU | 0.17 / 0.36 |
| End of chunk to stored transcript (median) | 2.1 s |
| End of a 90 s block to draft notes (median) | about 23 s |
| End of a 6-minute stretch to finished topic | 69 to 80 s |
| Small model per hour of lecture, drafts and verifier together | about half of its 200,000-token daily limit |

## Known issues

- **Kafka on Windows and retention.** When records pass the 7-day retention, the broker can fail to delete segment
  files that are still open and shuts down ("all log dirs have failed"). Run `scripts\reset.ps1` after taking a
  snapshot; the dataset and models are not touched.
- **Sleep kills the broker.** Modern Standby in the middle of a lecture takes Kafka down with it. Keep the laptop
  plugged in and awake for long runs.
- **Daily model limits.** Groq's free tier allows 200,000 tokens per model per day, counted over a rolling 24 hours,
  and reports the limit only once it is reached. About two lectures with the verifier fit in a day; the dashboard
  assistant draws on the same small model.

## Project layout

| Folder | Contents |
|---|---|
| `producer/` | lecture source (files) and live source (loopback and microphone) |
| `summarizer/transcription/` | Whisper transcription worker |
| `stream_processor/` | Kafka Streams application (Java 17, Maven wrapper) |
| `agents/` | note agent, drafts and consolidation, transcript check and verifier, LLM client, lecture assistant |
| `storage/` | SQLite schema, db-sink, indexer, lag monitor, snapshots |
| `dashboard/` | Streamlit app: In class, Revise and System pages, export to Markdown, Word and PDF |
| `common/` | configuration, Kafka helpers, schema validation, logging |
| `schemas/` | JSON Schemas of every message, with example records |
| `infra/kafka/` | broker configuration (single node, KRaft) |
| `scripts/` | setup, preflight, start, stop, reset, snapshot, kill |
| `tools/` | topic tap, dataset fetch, partition lookup, test-message senders |
| `bench/` | benchmarks, fault tests and the run verifier |
| `analysis/` | exploratory analysis of the lecture dataset |
| `tests/` | pytest suite |

`data/`, `models/` and `run/` stay on the machine: lecture media, the database, Whisper models, logs and PIDs.

## Data and licences

The test lectures are MIT OpenCourseWare videos (6.0001, Fall 2016, and 6.006, Spring 2020) under CC BY-NC-SA.
`tools/fetch_dataset.py` downloads them into `data/`; they are not redistributed here. The dashboard's fonts, Literata
and Fira Sans, are under the SIL Open Font License 1.1, with their licences next to the font files in
`dashboard/static/fonts/`.
