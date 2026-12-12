# TEST_RESULTS.md — observed output (initial run 2026-12-11; M7B/M7C/M8 reruns 2026-12-12)

Environment: macOS arm64, Python 3.12.14 (uv-pinned), mcp 2.3.0,
fastapi 0.167.0, uvicorn 0.56.0, pytest 9.2.0, ruff 0.17.7.

All results below are actual local command output. No real payments or
notifications were executed; external services are simulated.

## Setup

```bash
uv python pin 3.12
uv sync
```

Installed key packages: `mcp==2.3.0`, `fastapi==0.167.0`, `uvicorn==0.56.0`,
`httpx==0.29.0`, `pydantic==2.14.4`, `pytest==9.2.0`, `ruff==0.17.7`.

## Unit + integration tests

```bash
.venv/bin/python -m pytest -q
```

Observed:

```
........................................................................ [ 91%]
.......                                                                  [100%]
79 passed in 0.90s
```

Coverage includes: normal success, lost response -> readback, timeout before ->
safe retry, irreversible ambiguity -> escalation, conflicting token reuse,
legitimate repeats, crash -> recover -> verify, restart without send marker,
stable identity across restart, non-mutating readback, semantic mismatch,
readback freshness/version validation, idempotency-key expiry boundaries,
backend conflict-dispatch gating and bypasses, unavailable/raising readback ->
escalation, human resolution, exclusive/fenced claims, tampered token, MCP stdio
client->server, judge-friendly dashboard sections and benchmark endpoint,
dashboard endpoints and hardening, and AI contract approval gating.

## Adversarial suite (12 tests)

`tests/test_adversarial.py` adds:

- two concurrent workers on the same operation -> exactly one effect;
- same token with a modified payload -> rejected (`IntentConflict`);
- forged token signature -> rejected;
- crash before dispatch -> `ABORTED`, retry allowed, retry succeeds once;
- **real subprocess `SIGKILL` after the durable external effect**, then reopen
  the ledger -> recovered `UNKNOWN` -> non-mutating readback -> `CONFIRMED`,
  external effect count still 1;
- ledger state persists across close/reopen (operation, attempt, verification);
- readback returning `None` or raising -> `ESCALATED`, retry blocked;
- unsafe retry of an irreversible action -> no second effect;
- resolving a non-escalated operation -> rejected;
- invalid contract approval (missing draft, blank approver, unknown tool) ->
  rejected;
- repeated and out-of-order requests -> no extra effect, late resolution
  rejected, unknown operation/token -> `KeyError`.

## MCP stdio end-to-end

```bash
.venv/bin/python -m pytest tests/test_mcp.py -q
```

Observed:

```
.                                                                        [100%]
1 passed in 0.45s
```

The test starts the official MCP server (`python -m reconcile.mcp_server`) as a
subprocess and drives it with the official `ClientSession` over stdio:
`list_tools` -> `begin_refund` -> `execute_action` -> `demo_status` (one effect).

## Lint

```bash
.venv/bin/ruff check .
```

Observed:

```
All checks passed!
```

## Benchmark (20 trials per approach per scenario)

```bash
.venv/bin/python bench/benchmark.py
```

Observed summary (full table in `bench/RESULTS.md`, raw in `bench/results.json`):

| Scenario | Approach | Effects | Duplicates | Dup trials | Confirmed | Unresolved | Escalated | Avg retries | Avg ms |
|---|---|---|---|---|---|---|---|---|---|
| payment_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.015 |
| payment_lost_response | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.003 |
| payment_lost_response | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 0 | 0.151 |
| payment_timeout_before | A | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.006 |
| payment_timeout_before | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.002 |
| payment_timeout_before | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.168 |
| payment_no_native_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.007 |
| payment_no_native_lost_response | B | 20 | 0 | 0/20 | 0% | 100% | 0% | 0 | 0.002 |
| payment_no_native_lost_response | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 0 | 0.127 |
| notification_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.004 |
| notification_lost_response | B | 20 | 0 | 0/20 | 0% | 100% | 0% | 0 | 0.0 |
| notification_lost_response | C | 20 | 0 | 0/20 | 0% | 100% | 100% | 0 | 0.092 |
| payment_duplicate_request | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.006 |
| payment_duplicate_request | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.002 |
| payment_duplicate_request | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.104 |

Notes: A = naive retry, B = native idempotency-only (fairly implemented, with a
persisted key and provider replay where available), C = Reconcile. The
`payment_no_native_lost_response` scenario shows the honest C advantage: B
cannot replay without native idempotency and ends unresolved, while C confirms by
non-mutating readback. Latency is harness wall-clock against in-process simulated
services; it is not network latency and must not be presented as such.

## Dashboard smoke test (hardened)

```bash
.venv/bin/python -m uvicorn reconcile.dashboard:app --port 8791
curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8791/healthz
curl -s -X POST http://127.0.0.1:8791/api/demo/payment_lost_response
curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8791/api/demo/payment_success
curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Origin: https://evil.example' http://127.0.0.1:8791/api/demo/payment_success
```

Observed: `/healthz` `200`; POST lost-response scenario returned
`CONFIRMED: 1`, `refund_effects: 1`, `open_human_queue: 0`; GET demo `405`;
cross-origin POST `403`; responses carried `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff`, CSP and `Cache-Control: no-store`; the session
cookie was `HttpOnly; SameSite=lax`. Headless Chrome rendered the dashboard and
the scenario buttons.

### Rapid scenario switching regression (fixed)

Reproduced with headless Chrome + CDP: clicking scenarios quickly made
`/api/queue` return `500` (`sqlite3.InterfaceError: bad parameter or other API
misuse`) because one session's SQLite connection was used by concurrent
requests; the failed `refresh()` then left stale cards/queue next to the new
result (the visible "clutter"). Fixes:

- per-session `RLock` in `DemoRunner`; every demo/status/operations/queue/resolve
  call is serialized; old in-memory ledgers are closed on reset;
- global session-store lock; `GET /` establishes the session cookie before the
  first API fan-out;
- client aborts superseded demo requests, ignores stale responses, renders each
  panel independently, and retries a failed refresh (bounded).

Re-ran the CDP rapid-switch sequence on a fresh profile: no JS exceptions, and
after settling the highlighted button, cards, ledger and queue all matched the
last scenario (`conflicting_payload`).

A second failure surfaced during the same check: rapid switching exhausted the
120/min limit on **reads**, so `/api/scenarios` returned `429` and `boot()`
aborted before rendering buttons/cards (blank page). Fixed by limiting only
mutating calls (default 300/min) and making boot render local buttons plus a
zero state before fetching, with a caught/retryable failure. Re-verified on a
fresh profile: buttons and cards render, no JS exceptions; 54 tests pass.

A third pass sampled the UI every 25 ms while clicking scenarios rapidly for
three rounds. Result: 78 samples, 0 mismatches between the highlighted scenario
and settled cards/queue, 0 JS exceptions. During a run the data panels are
intentionally dimmed (`.busy`); the demo POST response is rendered immediately
and the authoritative refresh completes before undimming. The result panel now
has a fixed height so it no longer jumps between scenarios.

M7B rerun (2026-12-12): the same CDP sampler completed with exit 0 — 77 samples,
73 settled samples, `problems [] count 0`, `exceptions []`.

M7C rerun (2026-12-12, after backend AC changes and local dashboard restart):
same sampler exit 0 — 77 samples, 72 settled samples, `problems [] count 0`,
`exceptions []`; POST lost-response scenario confirmed once.

### M8 judge-friendly dashboard verification (2026-12-12)

Presentation-only redesign (safety core untouched): compact hero
(“Verify before retrying.”), AI Agent / MCP Client → Reconcile → External Tool
flow with simulated-provider labels, explained scenario cards, stat cards, a
backend-event timeline/outcome, visible human queue, generated benchmark
comparison, and expandable ledger/raw JSON.

Observed in headless Chrome (CDP, exit 0):

- All seven scenarios settled consistently: payment success/lost-response/
  timeout-before/crash/duplicate = Confirmed; notification = Human escalation
  required with queue row; conflicting payload = Conflict rejected (OPEN).
- Rapid switching: 77 samples, 72 settled, 0 mismatches, 0 JS exceptions/console errors.
- Benchmark: `/api/benchmark` returned JSON exactly equal to generated
  `bench/results.json` (verified programmatically); UI rendered 5 scenario rows.
- Mobile (390px): hero/flow/scenario layout stacked without horizontal overflow
  (`scrollWidth == innerWidth == 390`).
- Screenshots captured locally during verification: desktop initial,
  lost-response, notification, after-rapid, and mobile (local `/tmp` artifacts,
  not committed).

### M9 monochrome playground verification (2026-12-12)

Complete presentation redesign only (safety core untouched): neutral near-black
monochrome palette, slim nav, short hero, compact playground as the focal point
(native scenario select + description + Run scenario), inline metrics strip,
horizontal backend-driven execution flow, prominent outcome, visible human queue,
expandable evidence/ledger/raw JSON, and benchmark + architecture below.

Observed in headless Chrome (CDP, exit 0) after restarting the local dashboard:

- All seven scenarios settled consistently via select + Run: payment success,
  lost-response, timeout-before, crash-recovery, and duplicate = Confirmed;
  notification = Human escalation required (queue row present); conflicting
  payload = Conflict rejected (OPEN, queue row present).
- Horizontal flow rendered 5 nodes for every run (Intent recorded → Dispatched →
  Provider outcome → Readback → Decision) from actual backend attempt/verification data.
- Rapid switching: 77 samples, 72 settled, 0 mismatches, 0 JS exceptions/console errors.
- Responsive screenshots inspected at 1440px, 1280px, 768px, and 390px: no
  horizontal overflow at any width (`scrollWidth == innerWidth`), hero/playground
  hierarchy remained clear, and simulated/not-production-ready disclosures stayed visible.
- Benchmark: UI rendered 5 generated rows; `/api/benchmark` JSON exactly equals
  regenerated `bench/results.json` (verified programmatically; trials = 20).
- Screenshots captured locally: `m9-1440-initial.png`, `m9-1440-lost-response.png`,
  `m9-1440-notification.png`, `m9-1280.png`, `m9-768.png`, `m9-390.png` under
  `/tmp/reconcile_logs/` (not committed).

### Final pre-release pass (2026-12-12)

Minor fixes only (design frozen): subtle “MCP Action Safety Kit” label above the
hero; scenario selector and Run button aligned on one row; duplicate-prevention
copy scoped to run-specific backend evidence; benchmark rows use explicit clear
names for all five generated scenarios.

Observed final rerun:

- Ruff clean; full pytest **79 passed**; standalone MCP **1 passed**; benchmark
  regenerated (exit 0) and `/api/benchmark` exactly equals regenerated
  `bench/results.json` (trials = 20).
- Browser (CDP, exit 0): all seven scenarios via select + Run settled with the
  expected backend outcomes; rapid sampler 77 samples/72 settled/0 mismatches;
  0 JS exceptions/console errors. DOM checks confirmed labelled controls
  (`Scenario`, admin token), polite live regions for outcome/timeline, native
  `<details>` evidence sections, and reduced-motion CSS.
- Responsive screenshots inspected at 1440px, 1280px, 768px, and 390px with no
  horizontal overflow. A tall 1440px capture (`final-1440-tall.png`, local only)
  confirmed aligned controls and clear benchmark names.
- Repository audit: `git ls-files --others --exclude-standard` lists only product
  source/docs/tests/bench/Docker files (plus the new MIT LICENSE draft); no
  internal handoff files, databases, env files, caches, or `.venv` would be
  committed. Secret/local-path scans found no credentials or `/Users/...` paths
  (only the `type=password` control, env-var names, localhost examples, and a
  renamed test-fixture token). Fixed `.dockerignore` excluding `bench/` (which
  would have broken `COPY bench/results.json`) and widened `.gitignore` env coverage.
- MIT LICENSE draft added for approval (`Copyright (c) 2026 Reconcile contributors`); not committed.

## Optional local Ollama contract path

```bash
RECONCILE_AI_ENABLED=1 RECONCILE_OLLAMA_MODEL=qwen2.5:7b \
  .venv/bin/python -c "..."  # ai.propose(..., use_ai=True)
```

Observed: provenance `ollama:qwen2.5:7b`; draft returned
`capability_class=C2`, `idempotency=native`, `readback=True`,
`retry_policy=verify_before_retry`,
`escalation_policy=on_mismatch_or_unreadable`, `confidence=0.9`. This is an
advisory draft only; it was not auto-activated and still requires a human
approval gate. Template mode remains the default.

## AC-1..AC-15 audit (M7C closure + final pre-release rerun, 2026-12-12)

Verdicts are based on current code inspection plus the rerun test suite, MCP
test, CDP dashboard run, and regenerated benchmark above. M9/final pass changed
only the presentation layer (plus the earlier read-only benchmark endpoint), so
the AC verdicts carry over from the M7C closure rerun and were rechecked by the
full suite. `PARTIAL` means the main mechanism exists but a specified behavior or
direct evidence is missing; it should not be quoted as a full pass.

| ID | Verdict | Evidence | Gap / limit |
|---|---|---|---|
| AC-1 | PASS | `engine.begin` persists the operation before dispatch (`reconcile/engine.py:60-93`); `execute` creates the attempt and dispatch marker before calling the adapter (`reconcile/engine.py:131-138`); `test_normal_success` asserts CONFIRMED, one effect, attempt SUCCEEDED | Test asserts outcome/effect; ordering is established by code path |
| AC-2 | PASS | Simulated timeout-after records the effect then loses the response (`reconcile/simulated.py:96-106`); engine marks UNKNOWN and verifies by readback (`reconcile/engine.py:143-147`, `274-286`); lost-response test and benchmark C row show 0 duplicates/100% confirmed | Simulated provider only |
| AC-3 | PASS | Timeout-before raises before recording an effect (`reconcile/simulated.py:73-74`); engine records FAILED and treats it as definitive no-effect for retry (`reconcile/engine.py:139-142`, `217-225`); test asserts 0 effects, retry allowed, then exactly 1 effect | Provider must honor the timeout-before contract |
| AC-4 | PASS | Crash-after leaves DISPATCHED (`reconcile/engine.py:148-150`); recovery maps marker/no-marker to UNKNOWN/ABORTED (`reconcile/ledger.py:399-423`); core crash test and real subprocess SIGKILL adversarial test recover and confirm with effect count still 1 | Local simulated/durable test services, not a real provider crash |
| AC-5 | PASS | Atomic `BEGIN IMMEDIATE` claim with lease/fence (`reconcile/ledger.py:278-310`); engine raises `ClaimBusy` when another owner holds the claim (`reconcile/engine.py:124-126`); claim and concurrent-worker tests show one effect | Cross-process behavior depends on the shared SQLite WAL database |
| AC-6 | PASS | Engine validates readback timestamp/version before confirming or permitting retry (`reconcile/engine.py:312-383`, `385-449`): missing/invalid/conflicting timestamps, stale age over the 30s default max-age, future timestamps beyond skew, missing semantic fields, and missing/invalid/conflicting versions escalate. Adversarial closure tests cover the exact max-age boundary (fresh at 30s, stale at 31s), stale not-found (retry blocked), and fresh not-found (safe retry allowed) | Freshness is based on provider-observed timestamps with an injectable engine clock; simulated providers only |
| AC-7 | PASS | Execute/readback semantic checks compare entity/target/amount and escalate on mismatch (`reconcile/engine.py:218-231`, `412-420`); direct execute-mismatch and unknown-readback-mismatch tests assert ESCALATED, not CONFIRMED | Checks only fields that are present; target mismatch is code-covered but amount mismatch is the directly tested case |
| AC-8 | PASS | Generic adapter errors after dispatch become UNKNOWN and are verified or escalated (`reconcile/engine.py:151-157`, `202-215`); `None`/raising readback escalates and blocks retry (`reconcile/engine.py:246-272`); unavailable/raising/unsafe-retry tests pass | “Destination unavailable” is modeled by simulated faults/errors, not a real network/provider outage |
| AC-9 | PASS | Identical legitimate repeats with distinct client keys create distinct operations and both execute (`tests/test_core.py:94-101`); benchmark duplicate-request C row has 0 duplicates because it reuses the same operation, a different case | Repeat intent is represented by a distinct key, not an explicit `repeat=true` flag |
| AC-10 | PASS | Deterministic core/acceptance tests pass with AI unset (46), explicitly disabled with unreachable Ollama (46), and with AI enabled but Ollama unreachable (41 core/closure tests); engine has no model dependency and AC-6 now passes | Simulated providers/models only; no real provider outage tested |
| AC-11 | PASS | Pydantic schema restricts contract fields (`reconcile/ai.py:20-32`); drafts save `active=False` and require approval (`reconcile/ai.py:117-126`); approval requires a named human and an existing draft (`reconcile/ai.py:129-135`); redraft resets approval in the ledger (`reconcile/ledger.py:370-380`); five AI tests plus MCP draft/approval pass | Approved contracts are recorded but not consumed by the deterministic engine |
| AC-12 | PASS | PaymentAPI models replay-key TTL with injectable clock: valid at 59s, expired at exactly 60s (`reconcile/simulated.py:83-110`); `expire_idempotency_key` faults replay while readback still finds the record. Engine confirms by fresh readback after expiry (including TTL=0) without redispatch, or escalates when readback is unavailable; boundary and zero-TTL tests pass | Expiry is simulated locally; real provider replay/readback separation is not tested |
| AC-13 | PASS | Same client key with a different intent hash queues `conflicting_token_reuse` and raises `IntentConflict` before dispatch (`reconcile/engine.py:68-75`); HMAC verification rejects forged/tampered tokens (`reconcile/identity.py:47-54`); core/adversarial tests pass | Token has no issued-at/expiry payload, despite the fuller planning token design |
| AC-14 | PASS | Begin flags/queues candidates (`reconcile/engine.py:85-127`); backend gate blocks `execute` and `prepare_retry` while another unresolved different-intent operation remains (`reconcile/engine.py:149-166`, execute gate, `reconcile/ledger.py:203-230`). Direct engine and runtime-token bypass attempts make zero provider calls; blank authorization is rejected; human authorization or resolution of the conflicting operation lifts the gate. Tests cover all three paths | Gate uses the unresolved scope at dispatch time and the recorded candidate flag; direct ledger tampering is outside the product API boundary |
| AC-15 | PASS | `verify` calls only `adapter.readback` and records separate verification events (`reconcile/engine.py:227-244`, `reconcile/ledger.py:317-332`); targeted test asserts repeated verify causes no additional effects | Verify can update attempt/operation state from evidence, but it never calls `adapter.execute` |

Summary (M7C closure rerun): **15 PASS, 0 PARTIAL, 0 FAIL against AC-1..AC-15 as written for the simulated P0 scope** — with the explicit limits in the table (simulated providers, local clocks/TTL/readback, and backend API boundary). AC-6, AC-10, AC-12, and AC-14 were closed in M7C; see the focused tests in `tests/test_acceptance_closure.py`.

## Final release regression + Render preparation (2026-12-12)

- Ruff clean; full pytest **79 passed**; standalone MCP **1 passed**; benchmark
  regenerated (exit 0) and `/api/benchmark` exactly equals regenerated
  `bench/results.json` (trials = 20).
- Dockerfile is Render-ready: uvicorn binds `0.0.0.0:${PORT:-8080}` via
  `exec`, healthcheck honors `$PORT`, and `/healthz` returns ok. The image was
  **not built here** (Docker CLI unavailable), so no Docker/Render deployment
  is claimed. Render Free notes (ephemeral filesystem, in-memory dashboard
  sessions, spin-down/cold starts) are documented in `DEPLOYMENT.md`.
- Repository audit: 34 committable files staged for review (product source,
  docs, tests, bench, Dockerfile, LICENSE draft); no DBs, env files, caches,
  `.venv`, internal handoff files, credentials, or `/Users/...` paths found.
  Publication stopped before commit/push because GitHub CLI is not installed
  and no proper git commit email is configured — exact manual steps are in
  HANDOFF.md. No fabricated identity was used.

## Not yet verified (PENDING)

- Docker image build/run (Docker CLI is not installed in this environment;
  `Dockerfile` and `DEPLOYMENT.md` are written but the image was not built here).
- Real network/API latency and real provider idempotency/readback freshness behavior.
- Production multi-tenant security and reverse-proxy rate-limit behaviour.
- Public submission readiness: the product git repository has no commits or
  remotes yet and the root `submission/` directory was empty during inspection.
  An MIT LICENSE draft is present for approval (holder/terms not yet approved).
- GitHub publication: blocked on installing/authenticating GitHub CLI and
  setting a proper git commit email (34 audited files are staged; no commit or
  push has been performed in this pass).
