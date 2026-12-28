Root cause: The `checkout-api` service hit a database timeout after 5000ms while inserting orders, caused by an exhausted connection pool (20/20) with 37 connections waiting [11][13][14][18].

Chain of events:
- Starting at 14:30:05, non-critical services began failing or degrading: notifications hit SMTP timeouts [1], metrics failed to flush batches [2], inventory reported sync lag and retries [9][10], cache hit ratios dropped [7][8].
- By 14:40:00, the checkout-api service started timing out on DB inserts due to pool exhaustion [11].
- The gateway returned HTTP 500 errors for failed POST /api/checkout requests immediately after these timeouts [12].

User-facing impact: Checkout API requests returned HTTP 500 status codes [12][15][19].

Suggested next step: Investigate why the database connection pool was exhausted; check for long-running queries or upstream service saturation during the incident window.