# LogSleuth

**Privacy-first AI log investigator.** LogSleuth ingests backend logs, masks sensitive data before anything is stored, groups thousands of lines into a handful of issues, and answers questions like *"Why did checkout fail?"* with a local LLM — citing the exact log lines it used.

[![CI](https://github.com/ajdev0/LogSleuth/actions/workflows/ci.yml/badge.svg)](https://github.com/ajdev0/LogSleuth/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue)

![Ask AI answering "Why did checkout fail?" with clickable citations](docs/screenshots/ask-ai.png)

## Why

When production breaks, the answer is usually somewhere in the logs — buried under thousands of near-identical lines and background noise. AI can help find it, but logs are full of personal data, secrets and attacker-controlled text. Most teams can't send them to a cloud model.

LogSleuth is built for that constraint:

- **Redacts before it stores.** Emails, card numbers, phone numbers, IPs, national IDs, JWTs and API keys become consistent tokens like `<email:2568b9573c>` at ingest. Raw values never reach the database or the model.
- **Runs fully local.** The LLM and embedding model run on your machine through [Ollama](https://ollama.com). Tested on an 8 GB M1 MacBook.
- **Shows its evidence.** Every answer cites numbered log lines you can click and check.
- **Treats logs as untrusted.** Log text is fenced off from instructions, and both the prompt and the answer pass through guardrails.

## Features

| | |
|---|---|
| **Ingest** | Plain-text and JSON logs, files or folders; unknown formats are kept, not dropped. Files already loaded are skipped, and each file is stored completely or not at all |
| **PII redaction** | Keyed HMAC-SHA256 tokens: irreversible, but the same value always maps to the same token, so you can still trace one user across services. Passwords, tokens and cookies in JSON fields are dropped entirely, also when a line was cut off |
| **Issues** | Drain3 template mining turns thousands of lines into a few distinct problems with counts and first/last seen |
| **Request tracing** | Follow one request ID across every service, with timing |
| **Ask AI** | Picks the answer shape from the question (see below), with clickable citations |
| **Privacy Report** | What was masked per run, plus log lines that look like prompt-injection attempts |
| **Login** | The web UI and every API endpoint need a login. Passwords are stored as Argon2id hashes; sessions end after 12 hours unused |
| **Projects and roles** | Each project has its own logs, issues and answers. Admins and members see only the projects they were added to, and the web UI has a project switcher |
| **Web UI + CLI** | React UI and a `logsleuth` command share the same backend logic |

## Quick start (Docker)

You need [Docker](https://docs.docker.com/get-docker/) and [Ollama](https://ollama.com).

```bash
# 1. Models (run on your machine, outside Docker, so Macs keep GPU speed)
ollama pull qwen3.5:4b
ollama pull nomic-embed-text

# 2. Clone and configure
git clone https://github.com/ajdev0/LogSleuth.git && cd LogSleuth
echo "LOGSLEUTH_HMAC_KEY=$(openssl rand -hex 32)" > .env

# 3. Generate demo logs with a planted incident, then start everything
uv run --with faker python demo/generate_logs.py --incident bad_config --noise 0.3
docker compose up --build -d
docker compose exec backend logsleuth ingest /logs

# 4. Create your account (asks for an email and a password of at least 15 characters)
docker compose exec backend logsleuth create-owner
```

Open **http://localhost:8080**, sign in and ask: *"Why did checkout fail?"*

The first answer can take up to a minute while the model loads; later answers take roughly 25–50 seconds on an 8 GB M1.

LogSleuth listens only on the computer it runs on. To open it from other computers, put a reverse proxy with HTTPS in front of port 8080; without HTTPS the browser won't keep the login.

## Development setup

```bash
# Backend (Python 3.12, uv)
cd backend
echo "LOGSLEUTH_HMAC_KEY=$(openssl rand -hex 32)" > .env
uv sync
uv run --env-file .env logsleuth ingest ../demo/logs
uv run --env-file .env logsleuth create-owner                 # once: your account for the web UI
uv run --env-file .env uvicorn logsleuth.api:app --reload

# Frontend (Node 24) — in a second terminal
cd frontend
npm install
npm run dev        # http://localhost:5173
```

CLI examples:

```bash
uv run --env-file .env logsleuth ingest app.log --workers 2   # faster on big files (default 1)
uv run --env-file .env logsleuth ingest app.log --replace     # load a file again (files already loaded are skipped)
uv run logsleuth create-project shop                          # keep logs apart by project
uv run --env-file .env logsleuth ingest app.log --project shop # every command about logs takes --project
uv run logsleuth issues
uv run logsleuth search timeout --level error
uv run logsleuth trace r-1c80317f
uv run --env-file .env logsleuth ask "Why did checkout fail?"
uv run logsleuth audit --project shop                         # who asked, uploaded or changed access
uv run logsleuth create-token vector --project shop           # lets a program send logs, never read them
```

**Updating from a version without projects:** run `logsleuth migrate` once (with Docker: `docker compose exec backend logsleuth migrate`). It makes a backup, then moves your logs into the project `default`. Until then LogSleuth stops and names this command. A database made before the privacy fixes of 28 December 2026 may still hold unmasked values, so load those logs again instead.

## How it works

```mermaid
flowchart TD
    A[Log files] --> B[Parse<br/>JSON + plain text]
    B --> C[PII redaction<br/>HMAC tokens]
    C --> D[(DuckDB<br/>redacted only)]
    D --> E[Drain3 issues]
    E --> F[Incident ranking<br/>severity + timing]
    E --> G[Embedding search<br/>RAG]
    F --> H[Prompt + PII guard]
    G --> H
    H --> I[Local LLM]
    I --> J[Output guard<br/>citations, PII, injection]
    J --> K[Web UI / CLI]
```

**Evidence selection is hybrid.** A small model can only read so much, so LogSleuth picks evidence two ways and merges them:

1. **Incident suspects (5):** issues scored by severity (FATAL > ERROR > WARN) and timing — anything that *first appeared when errors started* gets a large bonus, because background noise was there all along.
2. **Related to the question (3):** issues closest in meaning to the question, using `nomic-embed-text` embeddings and cosine similarity.

**Guardrails are layered:**

| Stage | Guardrail |
|---|---|
| Ingest | PII redaction before storage |
| Request | Question length limits (3–500 characters) |
| Before the model | Fail-closed PII scan of the full prompt; log text wrapped in randomly named tags |
| After the model | Withhold answers that dump redacted values; remove raw PII; drop citations to missing lines |
| Access | API uses read-only database connections; backend not exposed outside Docker |

See [THREAT_MODEL.md](THREAT_MODEL.md) for what is and isn't protected.

## Measured results

All numbers come from scripts in this repo, run on demo data with planted incidents.

### PII redaction — `backend/benchmarks/pii.py` (runs in CI, fails below 99% recall)

| Type | Planted | Leaked | Recall |
|---|---|---|---|
| Credit card | 1,781 | 0 | 100% |
| Email | 2,000 | 0 | 100% |
| IP address | 2,000 | 0 | 100% |
| Phone | 1,781 | 0 | 100% |
| Location (coordinates) | 1,000 | 0 | 100% |

4 phone numbers were masked but labeled as national IDs (both pass the same checksum), and 1 value was masked that wasn't planted. Demo data is cleaner than real logs, so treat these as an upper bound.

### Ingest speed — `backend/benchmarks/ingest.py` (a 50,000-line run in CI, with a time budget)

600,000 synthetic Docker + Pino lines (285 MB), M1 with 8 GB:

| Workers | Time | Lines per second |
|---|---|---|
| 1 (default) | 49.2 s | 12,195 |
| 2 (`--workers 2`) | 24.4 s | 24,600 |
| 4 (`--workers 4`) | 16.1 s | 37,300 |

One run each, plugged in; laptops on battery can be much slower. The same file took 186.9 s before Phase 1.

Real logs often have longer lines: a real 589,230-line file (1.1 GB) went from 8 min 33 s to 2 min 7 s with one worker, and to 44 s with four. The full history is in [docs/ROADMAP.md](docs/ROADMAP.md#ingest-speed).

### Answer quality — `backend/evals/answers.py` (needs Ollama; `qwen3.5:4b`, thinking off)

Three planted incidents, each with a known root cause: DB connection-pool exhaustion, a payment-provider timeout, and a deploy that lost an API key (logged **once**, among hundreds of symptoms).

| Retrieval | Logs | Result |
|---|---|---|
| Top 8 issues by count | Clean | Correct root cause in all runs |
| Top 8 issues by count | With noise | **Failed** the config incident: the one-time cause was dropped, and the AI blamed the payment provider |
| Severity + timing ranking | With noise | Correct root cause in 9/9 runs |
| Ranking only, targeted questions about background issues | With noise | 1/3 |
| **Ranking + embedding RAG**, targeted questions | With noise | **3/3** (single run), no regression on incident questions |
| Current version (end of Phase 1), all question types | Clean and with noise | **30/30** answers passed (10 questions, 3 runs each) |

Grading checks for root-cause terms, valid citations, and that the planted prompt-injection line was ignored. Keyword grading is coarse; LLM-as-judge grading is on the roadmap.

## How Ask AI picks the answer shape

One routing function (`choose_kind` in `ask.py`, unit-tested with the eval questions) picks one of three formats. Each eval answer records the route it took, so when an answer looks odd, check the route first.

| Shape | When | What the model sees and returns |
|---|---|---|
| **Incident** | "Why did checkout fail?" | Suspects ranked by severity and timing, each labeled *started with the incident* or *background*. Root cause, chain of events, impact and next step, streamed word by word |
| **Overview** | "What are the most frequent errors?" | The top problems, counted, sorted (errors first) and merged by request ID in code. JSON reply with only each problem's cause and citations; code writes counts and times, and the examples show each value's real range |
| **Focused** | A question whose closest issue was already there before the incident ("Why are email notifications failing?") | Only that issue's lines, plus lines that share its request IDs. JSON reply with an explanation; citations are limited by the schema to those lines, so the model can't blame an incident it never sees |

The principle: **code does the facts, the model explains**, and constraints are built in (what the model sees, what the schema allows) rather than asked for in the prompt.

## Known limitations

- **Detectors are pattern-based.** Formats they don't know (names in free text, new ID formats, PII in other languages) can be missed. Presidio-style NER is on the roadmap.
- **Only `message` and `raw` are redacted.** Structured fields like `service` are assumed not to contain personal data.
- **Incident onset is a simple estimate** (first sighting of the biggest error issue). Slow-building or overlapping incidents can confuse it.
- **Prompt-injection defenses reduce risk; they don't eliminate it.** The model gets no tools and can only write text, which limits the impact.
- **The injection flags in the Privacy Report** use phrase matching and will miss reworded attacks.
- **Duplicate files are recognized by their exact content.** A log that has grown since it was loaded counts as a new file, so its old lines are stored twice; LogSleuth prints a note when that may have happened.
- **Guessed causes are recognized by phrases** ("high load", "memory leak"…). A warning appears when no log line shown mentions them; other wordings are missed.
- **Issue clustering runs on demand.** The server remembers the result until new logs arrive; the first use after an ingest takes about 0.6 s for 600,000 lines. Continuous ingest will need issues grouped as lines arrive.
- **Overview and focused answers don't stream.** The model replies in JSON (a schema enforced by Ollama) so code can write the counts and times; half-finished JSON isn't readable, so the evidence shows first and the whole answer appears when it's done.
- **Routing depends on the onset estimate and on retrieval.** If the wrong issue is closest to the question, or nothing is background, the question gets the incident format.
- **Overview questions are recognized by phrases** ("most frequent", "top errors", "summary"…). Other wordings get the incident format.
- **Only the owner has an account for now.** Inviting other people is the next step. A long AI request holds a database connection.

## Roadmap

The step-by-step plan and progress are in [docs/ROADMAP.md](docs/ROADMAP.md). Longer-term ideas:

- [ ] Persist embeddings in DuckDB and add **incident memory** ("has this happened before?")
- [ ] Login and role-based access (redacted view for developers, audited un-mask for admins)
- [ ] Tamper-evident audit log and retention policies
- [ ] Connectors: Kubernetes, Loki, Elasticsearch, OpenTelemetry
- [ ] NER-based detection for names and addresses
- [ ] LLM-as-judge evals: a second model asks "does this answer claim a cause-and-effect link the evidence doesn't show?", which word lists can't fully catch
- [ ] More incident scenarios

## Tech stack

Python 3.12 · FastAPI · DuckDB · Drain3 · Ollama (`qwen3.5:4b`, `nomic-embed-text`) · React · TypeScript · Vite · Tailwind CSS · Docker Compose · GitHub Actions

## Project layout

```
backend/
  src/logsleuth/   parser, redactor, pipeline, store, issues, ask, guard, prompt, llm, embed, api, cli
  tests/           unit and API tests (no Ollama needed)
  benchmarks/      PII redaction and ingest speed benchmarks (CI quality gates)
  evals/           AI answer evals with planted incidents
frontend/          React UI (Issues, Log explorer, Ask AI, Privacy Report)
demo/              log generator with incidents, noise and planted PII
docs/              eval history and screenshots
```

## License

[MIT](LICENSE)

---

Built by **Abrar Ibrahim** · [LinkedIn](https://www.linkedin.com/in/ajdev0/) · [GitHub](https://github.com/ajdev0)
