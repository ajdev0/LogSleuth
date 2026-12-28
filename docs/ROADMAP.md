# Roadmap

LogSleuth v2: from a working demo to a lightweight, self-hosted product. One pull request per step; each PR ticks its items here and adds a changelog line.

## Phase 0 · Housekeeping

- [x] Pull request template
- [x] This roadmap
- [x] Branches: `overview-answers` merged (#1); `incident-labels` parked (see below)

**Parked:** `incident-labels` (focused answers for background issues, and incident labels in the prompt) is unfinished local work, not yet pushed. It changes `ask.py`, `issues.py`, `prompt.py` and the answer evals. It needs its own PR, ideally before "Issues at ingest time", which touches the same code.

## Phase 1 · Speed first

**Goal:** fast ingest on one CPU core, without adding infrastructure.

- [x] Perf benchmark (`backend/benchmarks/ingest.py`), baseline recorded, smaller run in CI with a time budget
- [ ] Profile the ingest path; top 10 hotspots in the PR
- [ ] Fix the measured hotspots, one PR each where practical
- [ ] Optional workers: `--workers N` (default 1), after single-core work is done
- [ ] Issues at ingest time: persisted Drain state and an incrementally updated `issues` table
- [ ] Ingest dedupe by SHA-256, plus `--replace`

**Done when:** the 600k-line benchmark ingests in under 60 seconds with 1 worker, the PII benchmark is unchanged, all evals still pass, and the perf benchmark runs in CI.

## Phase 2 · Upload in the dashboard + access control

**Goal:** a new user goes from a log file to issues without the terminal, and everyone (including the AI) sees only what they are allowed to.

Access control (before the upload UI):

- [ ] Users and sessions: Argon2 password hashes, HTTP-only cookies, CSRF protection
- [ ] Projects and roles: Admin, Member, Ingest token
- [ ] One authorization function: `can(user, action, project)`
- [ ] Project scope in every storage query
- [ ] The AI runs as the user, with a fail-closed evidence scope check
- [ ] Audit log
- [ ] Isolation test in CI

Upload:

- [ ] Streaming upload endpoint
- [ ] Upload safety: allowed types, content checks, no archives, size, line-length, nesting and rate limits
- [ ] Format preview before ingest
- [ ] Background job and progress bar
- [ ] Security tests

**Done when:** a new user uploads a file and sees issues without the terminal, and the isolation and security tests pass in CI.

## Phase 3 · Live sources

**Goal:** logs arrive continuously from Docker, Kubernetes and OpenTelemetry, using the shippers teams already run.

- [ ] Batch ingest endpoint (`POST /ingest`, NDJSON, ingest-token auth)
- [ ] Tested Vector and Fluent Bit configs for Docker and Kubernetes
- [ ] OpenTelemetry logs (OTLP over HTTP, JSON first)
- [ ] More formats: Kubernetes CRI, logfmt, nginx access logs, Spring Boot
- [ ] Sources page: last seen, lines per minute, parse rate
- [ ] End-to-end test with Vector in a Compose profile

**Done when:** the Sources page shows a live Docker source and a Kubernetes example, and the integration docs are tested.

## Phase 4 · Live dashboard

**Goal:** the Overview page, running on live data.

- [ ] Server-side aggregates: error rate over time by level and service, scoped by project
- [ ] Overview page
- [ ] Time range and service filters shared across pages
- [ ] Per-project retention with scheduled cleanup
- [ ] Resource limits in `compose.yaml` and a documented minimum machine

**Done when:** Overview runs on live data with working filters, retention deletes old data on schedule, and the app runs within the documented limits.

## Ingest speed

`cd backend && uv run --with faker==40.83.0 python benchmarks/ingest.py` (600,000 synthetic Docker + Pino lines, 1 worker, fresh database).

| Date | Change | Time | Lines/s | Machine |
|---|---|---|---|---|
| 2026-12-28 | Baseline | 284.5 s | 2,109 | M1, 8 GB, on battery, ~39% memory free, other apps open |

## Changelog

| Date | PR | What changed | Key number |
|---|---|---|---|
| 2026-12-28 | #2 | PR template, roadmap, ingest benchmark | baseline: 600k lines in 284.5 s (2,109 lines/s) |
