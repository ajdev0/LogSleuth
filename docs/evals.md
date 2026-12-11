# Answer evals

Run: `cd backend && uv run --env-file .env python evals/answers.py` (needs Ollama).

| Date | Model | Retrieval | db_timeout | payment_provider | bad_config | Notes |
|---|---|---|---|---|---|---|
| 2026-12-12 | qwen3.5:4b (think off) | top 8 issues by count | PASS | PASS | PASS | Clean demo logs, 2–4 issues each; 25–50 s per answer on M1 8 GB |
