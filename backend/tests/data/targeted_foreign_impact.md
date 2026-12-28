Root cause: SMTP server timeout.

Chain of events:
- Email notification failures began at 14:30:05 and continued intermittently through 14:43:52, with timeouts ranging from 6s to 9s [2][4][22].
- These failures occurred alongside other degraded components (auth rate limits, cache misses, slow push providers), but the logs do not show a direct causal link between those issues and SMTP timeouts. The email service itself is experiencing external dependency latency.

User-facing impact: HTTP 500 errors from /api/checkout [12][15][19]; users cannot complete checkout or receive order confirmations.

Next step: Investigate SMTP server health and network connectivity to the mail provider; verify if this is an isolated outage or part of a broader infrastructure issue.