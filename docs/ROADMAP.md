# Roadmap

LogSleuth v2: from a working demo to a lightweight, self-hosted product. One pull request per step; each PR ticks its items here and adds a changelog line.

## Phase 0 · Housekeeping

- [x] Pull request template
- [x] This roadmap
- [x] Branches: `overview-answers` merged (#1); `incident-labels` finished in its own PR (#3)

## Phase 1 · Speed first

**Goal:** fast ingest on one CPU core, without adding infrastructure.

- [x] Perf benchmark (`backend/benchmarks/ingest.py`), baseline recorded, smaller run in CI with a time budget
- [x] Profile the ingest path; top 10 hotspots in the PR (#4)
- [x] Fix the measured hotspots, one PR each where practical
  - [x] Bulk insert (#5)
  - [x] Cheaper detector prechecks (#6)
- [x] Optional workers: `--workers N` (default 1), after single-core work is done (#11)
- [x] Issues grouped once and reused until the logs change (#12). This replaces "issues at ingest time", moved to Phase 3: grouping takes about 0.6 s on 600,000 lines, against 17–40 s for the AI's answer, so a table would not pay off yet
- [x] Ingest dedupe by SHA-256, plus `--replace` (#13)

Bugs found along the way:

- [x] One bad line (broken Unicode, impossible time, huge number, extreme nesting) stopped the whole ingest (#7)
- [x] The Privacy Report counted only values found in `message`, not those only in `raw` (#10)
- [x] The `time` field in raw Pino lines was masked as a phone number (#9)
- [x] Cut-off JSON lines were kept as plain text, so their secret fields were not dropped (#8). Still open: the middle piece of a secret split into three or more pieces
- [x] Coordinates in quotes (`"lat": "24.7"`) were not masked (#16)
- [ ] Parts of longer IDs are masked as card numbers, phone numbers or national IDs (no leak, but harder to read)

**Done when:** the 600k-line benchmark ingests in under 60 seconds with 1 worker, the PII benchmark is unchanged, all evals still pass, and the perf benchmark runs in CI.

### Phase 1 summary

**Shipped:** ingest is 3.8× faster on one core (600,000 lines: 186.9 s → 49.2 s, goal under 60 s), with `--workers` for more cores (16.1 s with 4). Files already loaded are skipped, each file is stored completely or not at all, and the Issues page answers repeat requests in about 20 ms. PII recall stayed at 100% on the benchmark, and all 30 AI answers passed (10 questions, 3 runs each). Four bugs found along the way are fixed, two of them about privacy.

**Known limitations:**

- Real logs take longer than the synthetic benchmark, because their lines are longer: a real 589,230-line file (1.1 GB) takes 2 min 7 s with one worker, so the under-60-seconds goal is met on the benchmark, not on that file.
- On battery in Low Power Mode, the same ingest takes 79.9 s.
- The middle piece of a secret split into three or more pieces can still be stored.
- A log that has grown since it was loaded is stored again in full, with a note.
- AI answers can describe the few example lines they see as if they were all of them, and sometimes add a guess. (Fixed in #23.)
- The issues table moved to Phase 3.

## Phase 2 · Upload in the dashboard + access control

**Goal:** a new user goes from a log file to issues without the terminal, and everyone (including the AI) sees only what they are allowed to.

Decided on 2026-12-28:

1. Accounts live in their own SQLite file, `accounts.db`. While DuckDB is being written, no other program can open it, so a long ingest would block logins.
2. Projects are separated by a `project_id` on every row.
3. Existing logs move to a project named Default, only when `logsleuth migrate` is run.
4. Only the owner creates accounts, with one-time invite links.
5. The owner can't read every project automatically; adding themselves is recorded.
6. Questions cover one project at a time.

Access control (before the upload UI):

- [ ] Users and sessions: Argon2 password hashes, HTTP-only cookies, CSRF protection
  - [x] Accounts file, password hashing and `logsleuth create-owner` (#17). Nothing asks for a login yet
  - [x] Sign-in endpoints: login, logout, sessions, CSRF protection, waiting after wrong passwords (#18)
  - [x] Login page; every page and endpoint needs a login (#19)
  - [ ] Invite links and managing members (last, once the limits below are in place)
- [x] Projects and roles: Admin, Member, Ingest token
  - [x] Projects, Admin and Member, and a project switcher (#21)
  - [x] Ingest token: create, list and revoke (#24). The upload endpoint will accept it
- [x] One authorization function: `can(user, action, project)` (#21)
- [x] Project scope in every storage query, `--project`, and `logsleuth migrate` for existing databases (#20)
- [x] The AI runs as the user, with a fail-closed evidence scope check (#22)
- [x] Audit log (#24)
- [x] Isolation test in CI (#22)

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
- [ ] Issues at ingest time (moved from Phase 1): persisted Drain state and an incrementally updated `issues` table, scoped by project. Live logs would make the remembered issues out of date all the time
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
| 2026-12-28 | First baseline, on battery: not comparable with the rows below | 284.5 s | 2,109 | M1, 8 GB, ~39% memory free, other apps open |
| 2026-12-28 | Baseline, rerun plugged in | 186.9 s | 3,210 | M1, 8 GB, 61% memory free |
| 2026-12-28 | Bulk insert (#5) | 79.2 s | 7,580 | M1, 8 GB, 58% memory free |
| 2026-12-28 | Cheaper detector prechecks (#6) | 52.2 s | 11,493 | M1, 8 GB, 48% memory free |
| 2026-12-28 | End of Phase 1 (#14) | **49.2 s** | 12,195 | M1, 8 GB, 71% memory free |
| 2026-12-28 | End of Phase 1, on battery in Low Power Mode | 79.9 s | 7,514 | M1, 8 GB, 36% memory free |

### More workers

Same 600,000-line file, M1 (4 fast and 4 slow cores), 8 GB, one run each. All runs stored identical data.

| Workers | Plugged in | Speedup | On battery (#11) | Speedup |
|---|---|---|---|---|
| 1 (default) | 49.2 s | | 85.8 s | |
| 2 | 24.4 s | 2.0× | 41.8 s | 2.1× |
| 4 | 16.1 s | 3.1× | 33.1 s | 2.6× |

Each worker adds about 30 MB of memory.

### A real file

589,230 lines of Docker + Pino logs, 1.1 GB (about four times the bytes of the synthetic file), M1, 8 GB, plugged in, one run each:

| Version | Workers | Time | Speedup |
|---|---|---|---|
| Before Phase 1 | 1 | 8 min 33 s | |
| End of Phase 1 | 1 | 2 min 7 s | 4.1× |
| End of Phase 1 | 4 | 44 s | 11.6× |

Power and memory conditions of the first run were not recorded. Both new runs stored identical data.

### Where the time goes

Measured 2026-12-28, before the bulk insert, on an M1 (8 GB, plugged in) with 50,000 benchmark lines, each stage timed alone. Full ingest: 15.5 s.

| Stage | Time | Main cause |
|---|---|---|
| Insert | 9.3 s | `executemany` inserts row by row; sharing one transaction is 2.6× faster, so commits are likely most of the cost |
| Redact | 4.7 s | Eight regex detectors over the full `raw` line; `ip` (1.1 s) and `phone` (0.8 s) cost most |
| Parse | 1.1 s | Checking every JSON key against the secret-key list |

What this says about the planned fixes:

1. **Bulk insert first.** Passing whole columns per batch of 1,000 stored the same rows in 0.33 s, using only DuckDB. One transaction around today's insert: 3.6 s.
2. **Then cheap prechecks for detectors.** With the insert fixed, 600k lines would take about 75 s (estimate from the 50k run), so redaction must get faster to reach 60 s.
3. **Redacting `message` separately is not worth much:** 0.5 s of the 4.7 s.

Insert speed didn't change as the table grew from 0 to 200k rows.

## Changelog

| Date | PR | What changed | Key number |
|---|---|---|---|
| 2026-12-28 | #2 | PR template, roadmap, ingest benchmark | baseline: 600k lines in 284.5 s (2,109 lines/s) |
| 2026-12-28 | #3 | Focused answers for background issues; issues labeled by when they started | targeted evals 9/9, no regression elsewhere |
| 2026-12-28 | #4 | Profiled ingest; `--profile` option for the benchmark | insert is 60% of the time; a bulk insert prototype is about 28× faster |
| 2026-12-28 | #5 | Bulk insert: whole columns per batch | ingest 186.9 s → 79.2 s |
| 2026-12-28 | #6 | Faster detectors with identical matches | ingest 79.2 s → 52.2 s (goal: under 60 s) |
| 2026-12-28 | #7 | One bad line no longer stops the ingest | four kinds of crash fixed |
| 2026-12-28 | #8 | Secret fields are dropped from cut-off JSON lines | 0 leaks in 238,379 random two-way splits |
| 2026-12-28 | #9 | Pino log times are no longer masked as phone numbers | 49,727 false phone matches gone in 50k lines, nothing else changed |
| 2026-12-28 | #10 | The Privacy Report counts values found only in the raw line | IP addresses counted in the 50k-line file: 0 → 55,084 |
| 2026-12-28 | #11 | `--workers N` for ingest | 600k lines on battery: 85.8 s with 1 worker, 41.8 s with 2, 33.1 s with 4 |
| 2026-12-28 | #12 | Issues are grouped once and reused until the logs change; the issues table moves to Phase 3 | Issues page on 600k lines, repeat loads: 570 ms → 20 ms |
| 2026-12-28 | #13 | Files already ingested are skipped; `--replace` loads them again; each file is stored completely or not at all | skipping a 285 MB file: 0.7 s |
| 2026-12-28 | #14 | Phase 1 wrap-up: README, threat model, summary | 600k lines with 1 worker, plugged in: 49.2 s |
| 2026-12-28 | #15 | Real 589,230-line file measured | 8 min 33 s → 2 min 7 s with 1 worker, 44 s with 4 |
| 2026-12-28 | #16 | Quoted coordinates are masked; the PII benchmark now includes locations | locations leaked in the new benchmark: 488 of 1,000 → 0 |
| 2026-12-28 | #17 | Accounts file, password hashing and `create-owner` | one password check: 28 ms, 64 MiB |
| 2026-12-29 | #18 | Sign-in endpoints; the other endpoints don't need a login yet | 16 new tests, 228 in total |
| 2026-12-29 | #19 | Login page; every endpoint is closed unless listed as open; Docker listens on this computer only | 230 tests; login flows checked in a browser |
| 2026-12-29 | #20 | Every log line belongs to a project; `logsleuth migrate` moves older databases | migrating 600k lines: 0.4 s, data identical; ingest speed unchanged |
| 2026-12-29 | #21 | Roles, `can()`, endpoints per project, project switcher, `create-project` | every project endpoint refuses people without a role |
| 2026-12-29 | #22 | The AI never gets lines from another project; isolation test in CI | prompts unchanged; 30/30 answers, 6/6 retrieval |
| 2026-12-29 | #23 | AI answers: real ranges, services in the right order, guesses flagged; stricter evals | 30/30 answers under stricter checks, 6/6 retrieval |
| 2026-12-29 | #24 | Audit log of sign-ins, questions, uploads and access changes; ingest tokens | 11 new tests |
