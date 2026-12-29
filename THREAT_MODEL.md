# Threat model

This document describes what LogSleuth protects, against whom, how, and what is out of scope. It covers a self-hosted deployment with one account, the owner. Projects and more accounts are being added in Phase 2.

## What we protect

| Asset | Why it matters |
|---|---|
| **Personal data in logs** (emails, phone numbers, card numbers, IPs, national IDs) | Exposure harms users and breaks privacy laws such as GDPR and Saudi PDPL |
| **Secrets in logs** (API keys, JWTs) | Leaked secrets give attackers access to other systems |
| **The HMAC key** | With the key, an attacker could check guesses against tokens (e.g. "is `<email:…>` alice@example.com?") |
| **Integrity of AI answers** | A manipulated answer can send an on-call team in the wrong direction during an incident |
| **Source log files** | Users trust that LogSleuth only reads their logs, never changes them |

## Who we defend against

1. **Attackers who control text that ends up in logs** — user agents, form fields, URLs, error messages. They may try to hijack the AI (prompt injection) or smuggle data out through its answers.
2. **Anyone who gets a copy of the database** — a stolen backup, a misconfigured volume, a curious admin.
3. **The AI model itself**, treated as untrusted: it can hallucinate, follow injected instructions, or repeat what it reads.
4. **Accidental leaks by developers** — a future code change or new log format that lets raw data slip through.

## Trust boundaries

```
Log files ──► [ingest: parse + redact] ──► DuckDB ──► [retrieval] ──► [PII guard] ──► LLM ──► [output guard] ──► user
   untrusted          boundary 1          redacted only                 boundary 2           boundary 3
```

- **Boundary 1 (ingest):** raw data stops here. Only redacted records are written.
- **Boundary 2 (before the model):** the complete prompt is scanned; any raw sensitive value blocks the request.
- **Boundary 3 (after the model):** the answer is checked before anyone sees it.

## Threats and mitigations

| Threat | Mitigation | Where |
|---|---|---|
| Raw PII stored in the database | Redaction runs before storage; a test checks every column of every row for raw values | `cli.py` ingest, `redactor.py`, `tests/test_cli.py` |
| Passwords, tokens and cookies in JSON logs, which no pattern can recognize | Values under secret-looking keys are dropped while parsing, before anything is stored | `parser.py` |
| A cut-off JSON line hides which field a secret belongs to | Secret fields are dropped from the pieces too; a piece that starts mid-value is dropped up to the next clear field. Tested by cutting a line at every position | `parser.py`, `tests/test_parser.py` |
| JSON too deep or too large to read, so its secrets can't be found | Fails closed: a placeholder is stored instead of the line | `parser.py` |
| One malformed line stops an ingest (broken Unicode, impossible time) | Such lines are cleaned up and kept; the ingest continues | `parser.py`, `tests/test_parser.py` |
| A speed-up of the detectors quietly misses values | A test compares the fast patterns with plain versions on 20,000 random strings | `tests/test_redactor.py` |
| `--replace` deletes the wrong lines | Deletes only if the number of lines matches the file's record exactly; otherwise it refuses. Each file is replaced completely or not at all | `store.delete_file`, `tests/test_duplicate_files.py` |
| Stolen `accounts.db` reveals passwords | Only Argon2id hashes with their own salts are stored, above the OWASP minimum; only the system user running LogSleuth can read the file | `accounts.py`, `tests/test_accounts.py` |
| Password leaks through shell history or the list of running programs | `create-owner` accepts it only at a hidden prompt; there is no default password | `cli.py` |
| Someone without an account reads logs or uses the AI | Every endpoint needs a login unless it is listed as open (health check, login, session status). A test calls all of them without a login | `auth.require_login`, `tests/test_auth.py` |
| Passwords or cookies read on the network | Docker listens only on this computer. From anywhere else the cookie needs HTTPS, and the login page says so instead of asking for a password | `compose.yaml`, `Login.tsx` |
| Stolen login cookie or `accounts.db` | Scripts can't read the cookie, and it needs HTTPS except on localhost. The file holds only hashes of session tokens. Sessions end after 12 hours unused, after 7 days, or at logout | `auth.py`, `accounts.py`, `tests/test_auth.py` |
| Another website acts in the user's name (CSRF) | The cookie is `SameSite=Strict`, and changes need a header tied to the session. Login accepts only JSON, which other sites can't send | `auth.py` |
| Password guessing | After 5 wrong tries for an account from one address, waits grow from 30 seconds to 15 minutes; 20 tries per address across accounts | `auth.Throttle` |
| Finding out who has an account | Unknown emails and wrong passwords get the same answer after the same slow check | `accounts.check_login` |
| Nobody can tell who asked, uploaded or changed access | An audit log, written before the action finishes: what can't be recorded doesn't happen. The database refuses to change or delete entries | `audit.py`, `tests/test_audit.py` |
| The audit log collects personal data or passwords | Questions and file names are masked first. An email typed at login is kept only if it is an account, because people type passwords there by mistake | `audit.mask`, `auth.login` |
| A leaked ingest token | It can only send logs to one project, never read. Only its hash is stored, and revoking it works at once. The `lsi_` prefix makes it easy to find in code | `access.can`, `accounts.py` |
| Someone opens a project they weren't added to | `can()` decides every request from one table of rules, and unknown combinations are refused. A test calls every project endpoint as people without a role | `access.py`, `tests/test_access.py` |
| Finding out which projects exist | A project without access and a missing one get the same "not found" | `auth.allowed` |
| The owner reads projects unnoticed | The owner has no reading rights by default, only in the first project and in ones they create | `access.py` |
| A bug lets another project's logs reach the AI, a page or a command | Each line carries the project stored in its own database row. If one doesn't match, the request stops: nothing is shown and the model is never called. A test in CI breaks the filters on purpose to prove it | `guard.check_scope`, `tests/test_isolation.py` |
| Logs of one project show up in another | Every storage function requires a project, and the database refuses lines without one. Issues are remembered per project. Tests compare each reading function with and without a second project | `store.py`, `issues.py`, `tests/test_projects.py` |
| "Already ingested" tells one project what another loaded | Duplicate files are checked within the project only | `store.find_file` |
| Migrating damages or loses logs | Runs only on request, copies the file first, checks the row counts, and changes everything or nothing | `migrate.py`, `tests/test_projects.py` |
| Redaction misses values | Benchmark with an answer key; CI fails below 99% recall | `benchmarks/pii.py` |
| Missing HMAC key leads to weak tokens | Ingest refuses to run without a key (fails closed); compose refuses to start | `Redactor.from_env()`, `compose.yaml` |
| Tokens reversed by guessing | Keyed HMAC-SHA256, so guesses can't be checked without the key | `redactor.py` |
| Raw data reaches the model (bug, new format, user typed it) | Fail-closed scan of the full prompt, including the user's question | `guard.check_prompt` |
| Prompt injection via log text | Log text wrapped in randomly named tags the attacker can't guess; system rules say to treat it as evidence only | `prompt.py` |
| Model obeys an injection and dumps data | Answers listing many redacted values are withheld; streaming stops early | `guard.check_answer`, `guard.unsafe_partial` |
| Model output contains raw PII | Output scan replaces it with `[removed]` | `guard.check_answer` |
| Hallucinated evidence | Citations to missing lines are removed; prompt requires citations and "say so" when logs lack the answer | `guard.check_answer`, `prompt.py` |
| Model output injects scripts into the browser (XSS) | Answers rendered with `react-markdown`, which never renders raw HTML | `AskAI.tsx` |
| SQL injection through search | All queries use parameters; tested with a real injection string | `store.py`, `tests/test_store.py` |
| API bug modifies data | API uses read-only database connections | `api.py` |
| Oversized requests | Question length and result limits enforced by validation | `api.py` |
| Source logs modified | Logs mounted read-only in Docker; LogSleuth only reads files | `compose.yaml` |
| Container compromise | Backend runs as a non-root user; not exposed outside the Docker network | `backend/Dockerfile`, `compose.yaml` |

## Out of scope (v1)

- **People who can use the terminal or open the database files.** The commands don't ask for a login, because whoever can run them can already read the files.
- **Encryption at rest.** The database file is not encrypted; rely on disk encryption.
- **Un-masking.** Original values are never stored, so they can't be recovered — by design.
- **Personal data the detectors don't recognize** (names in free text, unusual ID formats, non-English formats).
- **Personal data in structured fields** other than `message` and the raw line.
- **A compromised host.** If the machine running LogSleuth is compromised, the HMAC key in `.env` is exposed.
- **Model supply chain.** Models pulled through Ollama are trusted as published.

## Residual risks

- **Guessing from many addresses at once is not limited.** A limit per account alone would let anyone lock the owner out. The 15-character minimum makes such guessing impractical. Counts are kept in memory, so a restart clears them.
- **The audit log isn't protected from the server's own operator.** Whoever can write to `accounts.db` directly can remove the triggers and the entries. Names in questions aren't masked, as in logs. Commands are recorded as "terminal", without a person.
- **Prompt-injection defenses are not complete.** Tagging and system rules reduce risk but no prompt technique is fully reliable. The impact is limited because the model has no tools and can only write text, and its output is checked.
- **Streaming can briefly show text before a check catches it.** The guard runs after every piece and stops early, and the final checked answer replaces what was streamed. Because the model never receives raw data, the realistic exposure is limited to redacted tokens.
- **Pattern-based detection will miss new formats.** The benchmark measures known formats only.
- **Some pieces of split lines can't be recognized.** If one secret is split into three or more pieces, a middle piece has no key or quotes and is stored unless a detector matches it. The same goes for a secret that is a JSON object cut between its own fields.
- **Log times are not masked.** A 10- or 13-digit number starting with 1, right after a `time`, `ts` or `timestamp` key, is left as it is. A national ID logged under such a key would be too.
- **Raw lines pass between processes with `--workers`.** They and the HMAC key travel through local pipes, never to disk or a command line.
- **File fingerprints are plain SHA-256.** Someone with the database could confirm a guess of a file's entire content, which is realistic only for tiny files.
- **Migration backups hold the same logs.** They stay next to the database until someone deletes them.
- **Fixes don't reach data already stored.** After a redaction fix, load the files again: `--replace` for files LogSleuth recognizes, a new database for ones loaded before it kept fingerprints.

## Reporting a vulnerability

Please open a private security advisory on GitHub (Security → Report a vulnerability) rather than a public issue.
