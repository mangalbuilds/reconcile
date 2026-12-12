# Reconcile Benchmark Results

- Trials per approach per scenario: 20
- Effects are simulated; no real payments or notifications.
- Latency is harness wall-clock (simulated services, so micro-scale).
- B is granted a persisted stable key and provider replay where available; it is not a straw man.
- C's advantage is visible where native idempotency is unavailable and readback exists,
  plus semantic verification and human escalation (tested separately).

| Scenario | Approach | Effects | Duplicates | Dup trials | Confirmed | Unresolved | Escalated | Avg retries | Avg ms |
|---|---|---|---|---|---|---|---|---|---|
| payment_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.012 |
| payment_lost_response | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.002 |
| payment_lost_response | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 0 | 0.123 |
| payment_timeout_before | A | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.005 |
| payment_timeout_before | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.002 |
| payment_timeout_before | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.148 |
| payment_no_native_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.006 |
| payment_no_native_lost_response | B | 20 | 0 | 0/20 | 0% | 100% | 0% | 0 | 0.002 |
| payment_no_native_lost_response | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 0 | 0.118 |
| notification_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.004 |
| notification_lost_response | B | 20 | 0 | 0/20 | 0% | 100% | 0% | 0 | 0.0 |
| notification_lost_response | C | 20 | 0 | 0/20 | 0% | 100% | 100% | 0 | 0.092 |
| payment_duplicate_request | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.006 |
| payment_duplicate_request | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.002 |
| payment_duplicate_request | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.094 |
