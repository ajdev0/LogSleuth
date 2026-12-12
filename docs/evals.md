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
