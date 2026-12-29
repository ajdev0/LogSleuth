# Answer evals

Run: `cd backend && uv run --env-file .env python evals/answers.py` (needs Ollama).

| Date | Model | Retrieval | db_timeout | payment_provider | bad_config | Notes |
|---|---|---|---|---|---|---|
| 2026-12-12 | qwen3.5:4b (think off) | top 8 issues by count | PASS | PASS | PASS | Clean demo logs, 2–4 issues each; 25–50 s per answer on M1 8 GB |
| 2026-12-12 | qwen3.5:4b (think off) | top 8 issues by count | 3/3 runs | 2/3 runs | 3/3 runs | One correct answer failed only for missing "502": grader too strict |
| 2026-12-12 | qwen3.5:4b (think off) | top 8 + impact rule, split grader | 3/3 runs | 3/3 runs | 3/3 runs | Impact complete in 9/9 answers |
| 2026-12-12 | qwen3.5:4b (think off) | top 8 by count, noise 0.3 | PASS | PASS | FAIL | Rare FATAL cause dropped from evidence; AI blamed the payment provider |
| 2026-12-12 | qwen3.5:4b (think off) | severity + timing ranking, noise 0.3 | 3/3 runs | 3/3 runs | 3/3 runs | Rare FATAL now ranked first; fixed the wrong-provider answer |
| 2026-12-12 | qwen3.5:4b (think off) | severity + timing ranking, clean | PASS | PASS | PASS | No regression on clean logs |
| 2026-12-12 | qwen3.5:4b (think off) | severity + timing only, targeted questions | email PASS | TLS FAIL | cleanup FAIL | Background WARN issues never reach the model; model honestly says "not in logs" |
| 2026-12-12 | qwen3.5:4b + nomic-embed-text | hybrid: 5 suspects + 3 RAG, targeted | email PASS | TLS PASS | cleanup PASS | RAG: targeted 1/3 -> 3/3 |
| 2026-12-12 | qwen3.5:4b + nomic-embed-text | hybrid: 5 suspects + 3 RAG, noise 0.3 / clean | 3/3 | 3/3 | 3/3 | No regression on incident questions |
| 2026-12-20 | qwen3.5:4b + nomic-embed-text | overview question, two unrelated incidents, noise 0.3 | 3/3 runs (first grader) | | | False pass: reading a passing answer showed an invented cascade between the two incidents; grader then fixed and unit-tested |
| 2026-12-20 | qwen3.5:4b + nomic-embed-text | overview, fixed grader, noise 0.1 | 0/3 runs | | | Honest failure: all three answers invent causation ("compounded by", "cascading") |
| 2026-12-20 | qwen3.5:4b + nomic-embed-text | overview, dates + causation rule + overview format | 1/1 run (graded pass) | | | Links gone, but counts wrong (4 and 2 instead of 111 and 38): the model counted example lines; 143 s |
| 2026-12-20 | qwen3.5:4b + nomic-embed-text | overview, counts sorted in code, duplicates merged by request ID, 700-token cap | 2/3 runs | | | Counts right for top 2; one answer had no citations; smaller problems still showed line counts ("4 occurrences (19x total)"); 65–92 s |
| 2026-12-20 | qwen3.5:4b + nomic-embed-text | incident + targeted, same code | 3/3, 3/3 | 3/3 | 3/3 | No regression (noise 0.3 and clean); targeted 3/3 |
| 2026-12-20 | qwen3.5:4b + nomic-embed-text | overview, JSON schema reply, code writes counts and times | **3/3 runs** | | | All 11 checks, incl. each problem citing its own lines; 30–35 s per answer |
| 2026-12-21 | qwen3.5:4b + nomic-embed-text | baseline after the ask.py restructuring: incident + targeted, 1 run | 3/3, 3/3 | 3/3 | 3/3 | No regression. Known slips still there: db_timeout answer blames background cache noise; email answer lists checkout's 500s as its impact |
| 2026-12-21 | qwen3.5:4b + nomic-embed-text | overview, errors ranked before warnings | **1/1 run** | | | Top 5 now all ERROR (SMS, maps, SMTP, index refresh, metrics); 40 s |
| 2026-12-21 | qwen3.5:4b + nomic-embed-text | background labels + focused route, targeted questions, noise 0.3 | email 3/3 runs | TLS 3/3 runs | cleanup 3/3 runs | New checks: routed as expected, no off-topic issues. The email answer no longer lists checkout's 500s as its impact |
| 2026-12-21 | qwen3.5:4b + nomic-embed-text | same code, incident questions, clean | 3/3 runs | 3/3 runs | 3/3 runs | No regression |
| 2026-12-21 and 12-28 | qwen3.5:4b + nomic-embed-text | same code, incident questions, noise 0.3 | 4/4 runs | 3/3 runs | 3/3 runs | No background noise in the chain of events; 22–28 s on 12-28 |
| 2026-12-28 | qwen3.5:4b + nomic-embed-text | same code, overview question, noise 0.1 | **3/3 runs** | | | No regression; 17–26 s. M1 8 GB, 36% memory free at start, 16% at end |
| 2026-12-28 | qwen3.5:4b + nomic-embed-text | **end of Phase 1**, incident questions, clean / noise 0.3 | 3/3, 3/3 | 3/3, 3/3 | 3/3, 3/3 | No regression; 20–48 s. One noisy db_timeout answer guesses at "a sudden spike in load", which the logs don't show |
| 2026-12-28 | qwen3.5:4b + nomic-embed-text | end of Phase 1, targeted questions, noise 0.3 | email 3/3 runs | TLS 3/3 runs | cleanup 3/3 runs | 8–11 s. Known slip: answers describe the few example lines as if they were all, e.g. cleanup job "between 52 and 60 seconds" when the generator uses 40–90 s |
| 2026-12-28 | qwen3.5:4b + nomic-embed-text | end of Phase 1, overview, noise 0.1 | 3/3 runs | | | 26–31 s. M1 8 GB, plugged in, 69% memory free at start, 9% at end |
| 2026-12-29 | qwen3.5:4b + nomic-embed-text | **evidence check (#22)**, incident questions, clean / noise 0.3 | 3/3, 3/3 | 3/3, 3/3 | 3/3, 3/3 | Prompts identical to before. 26–71 s on battery. Slips: one db_timeout answer guesses "high load"; one payment_provider and one bad_config answer put the gateway before checkout-api in the chain |
| 2026-12-29 | qwen3.5:4b + nomic-embed-text | evidence check (#22), targeted questions, noise 0.3 | email 3/3 runs | TLS 3/3 runs | cleanup 3/3 runs | 10–18 s on battery. Cleanup job still "between 52 and 60 seconds" (real range 40–90 s) |
| 2026-12-29 | qwen3.5:4b + nomic-embed-text | evidence check (#22), overview, noise 0.1 | 3/3 runs | | | 34–42 s. M1 8 GB, on battery, Low Power Mode, 36% memory free at start, 12% at end |
| 2026-12-29 | qwen3.5:4b + nomic-embed-text | **#22's 30 saved answers, graded again** with three new checks (order of the chain, guessed causes, real ranges) | 2 wrong orders, 1 guess | | | 5 invented ranges (3 cleanup, 2 overview). 8 of 30 answers would fail |
| 2026-12-29 | qwen3.5:4b + nomic-embed-text | real ranges and order rule (#23), new checks, incident questions, clean / noise 0.3 | 3/3, 3/3 | 3/3, 3/3 | 3/3, 3/3 | 44–124 s, slower than usual: only 9% memory free, with other apps open. New slip: one db_timeout answer reads `waiting=37` as 37 seconds |
| 2026-12-29 | qwen3.5:4b + nomic-embed-text | same code, targeted questions, noise 0.3 | email 3/3 runs | TLS 3/3 runs | cleanup 3/3 runs | 17–23 s. Cleanup job now "between 40 and 90 seconds". An instruction alone wasn't enough: the model still copied the examples until they showed the range |
| 2026-12-29 | qwen3.5:4b + nomic-embed-text | same code, overview, noise 0.1 | 3/3 runs | | | 55–83 s. M1 8 GB, on battery, Low Power Mode, 9% memory free at start and end |

## Retrieval evals (`evals/retrieval.py`, bad_config + noise 0.3 + confusers, 22 issues)

| Date | Method | Exact-term questions | Vague question ("sending mail?") | Notes |
|---|---|---|---|---|
| 2026-12-20 | vector only | 5/5 at rank 1, ~0.11 cosine margin over confusers | rank 3, margin 0.03 | Top hit was the planted injection line ("email") |
| 2026-12-20 | vector + injection filter | 5/5 at rank 1 | rank 2 | Attacker text no longer wins related slots; BM25 not yet justified at this scale |
| 2026-12-28 | vector + injection filter, end of Phase 1 | 6/6 questions have the right issue in the top 3 | included in the 6 | No regression |
| 2026-12-29 | vector + injection filter, evidence check (#22) | 6/6 questions have the right issue in the top 3 | included in the 6 | No regression |
| 2026-12-29 | vector + injection filter, real ranges (#23) | 6/6 questions have the right issue in the top 3 | included in the 6 | No regression |
