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

## Retrieval evals (`evals/retrieval.py`, bad_config + noise 0.3 + confusers, 22 issues)

| Date | Method | Exact-term questions | Vague question ("sending mail?") | Notes |
|---|---|---|---|---|
| 2026-12-20 | vector only | 5/5 at rank 1, ~0.11 cosine margin over confusers | rank 3, margin 0.03 | Top hit was the planted injection line ("email") |
| 2026-12-20 | vector + injection filter | 5/5 at rank 1 | rank 2 | Attacker text no longer wins related slots; BM25 not yet justified at this scale |
