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
........................................................................ [ 83%]
..............                                                           [100%]
86 passed in 0.83s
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
| payment_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.012 |
| payment_lost_response | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.002 |
| payment_lost_response | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 0 | 0.12 |
| payment_timeout_before | A | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.005 |
| payment_timeout_before | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.002 |
| payment_timeout_before | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.149 |
| payment_no_native_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.006 |
| payment_no_native_lost_response | B | 20 | 0 | 0/20 | 0% | 100% | 0% | 0 | 0.002 |
| payment_no_native_lost_response | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 0 | 0.111 |
| notification_lost_response | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.004 |
| notification_lost_response | B | 20 | 0 | 0/20 | 0% | 100% | 0% | 0 | 0.0 |
| notification_lost_response | C | 20 | 0 | 0/20 | 0% | 100% | 100% | 0 | 0.092 |
| payment_duplicate_request | A | 40 | 20 | 20/20 | 100% | 0% | 0% | 1 | 0.006 |
| payment_duplicate_request | B | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.002 |
| payment_duplicate_request | C | 20 | 0 | 0/20 | 100% | 0% | 0% | 1 | 0.095 |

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
| AC-7 | PASS | Execute/readback semantic checks now require entity/target (+amount when applicable), safely parse amount, and check currency/idempotency-key when present; malformed/non-dict payloads mismatch instead of raising or confirming (`reconcile/engine.py` `_semantic_match`, execute/readback call sites). Direct mismatch, unknown-readback mismatch, and insufficient-payload regression tests assert ESCALATED, not CONFIRMED | Currency/identity are checked when the intent/provider supplies them; amount/target mismatch are the directly tested cases |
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

## Final production deployment verification (Coolify/Traefik, 2026-12-12)

Live target: `https://reconcile.vancegrowth.pro` (GitHub `main` @ `04d9f8e`).
Bounded, non-destructive checks only; no secrets were requested or printed.

| Area | Verdict | Observed evidence |
|---|---|---|
| HTTP → HTTPS redirect | PASS | `http://reconcile.vancegrowth.pro/` → `302` to the HTTPS URL |
| Certificate | PASS | Let’s Encrypt `YR1`, CN/SAN `reconcile.vancegrowth.pro`, valid 2026-12-12 → 2027-03-12 |
| Security headers | PASS | CSP, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, referrer/permissions policies, `Cache-Control: no-store` on `/` and `/healthz` |
| `/healthz` + public APIs | PASS | `/healthz` 200 `{"status":"ok"}`; `/api/scenarios` lists all 7; GET demo = `405`; `/docs`, `/openapi.json`, `/redoc` = `404` |
| Deployed commit match | PASS | Live homepage SHA-256 identical to GitHub `main` `reconcile/static/index.html`; live `/api/benchmark` exactly equals committed `bench/results.json` (trials=20) |
| Docker/container inspection | BLOCKED | No VPS/SSH access was provided for this verification; app health is proven indirectly via HTTPS/Traefik responses (`server: uvicorn`) |
| All 7 scenarios (API) | PASS | Bounded API script: 17/18 checks passed (only Secure-cookie flag failed, below). Success/lost-response/timeout-before/crash/duplicate = CONFIRMED with 1 simulated refund effect; notification = ESCALATED with 1 simulated notification + queue=1; conflicting payload = OPEN with `conflict_error` and queue=1; timeout-before retry gate allowed with 2 attempts; crash recovery recorded UNKNOWN |
| Duplicate prevention / safe retry | PASS | Lost-response and duplicate scenarios kept refund effect count at 1; timeout-before proved no effect then allowed exactly one retry to 1 total effect; unsafe/ambiguous paths blocked retry |
| Browser scenarios (desktop) | PASS | Headless Chrome via select+Run: all 7 settled with expected outcome/cards/flow; 0 JS exceptions/console errors |
| Rapid switching | FAIL (P2) | Under public latency, changing the select while **Run scenario** is disabled can leave the selector showing a later scenario while the settled result still shows the earlier one (diagnostic final: selected `conflicting_payload`, result `payment_success`). Sequential runs are correct; likely fix is to disable the select while busy or queue/auto-run the latest selection (not changed here) |
| Responsive layouts | PASS | Screenshots inspected at 1440/1280/768/390px; no horizontal overflow (`scrollWidth == innerWidth`); benchmark rendered 5 rows at each width |
| Session isolation | PASS | Independent cookie jars: owner jar queue=1/ops present, stranger jar queue=0/ops=[] |
| Unauthorized admin | PASS | `POST /api/resolve` without a token rejected (`403`) from both owner and stranger sessions; escalated operation remained queued (no state change) |
| Authenticated admin resolve | BLOCKED | No credentials were provided/requested. The deployed `403 admin token required…` branch also indicates `RECONCILE_ADMIN_TOKEN` is unset live, so remote UI resolve needs that env var set + redeploy, then retest with the token entered locally by the operator |
| Secure cookie | FAIL (P1 config) | Session cookie has `HttpOnly` + `SameSite=lax` but **no `Secure` flag** on HTTPS — set `RECONCILE_SECURE_COOKIES=1` in Coolify and redeploy |
| Origin validation | PASS | Single bounded cross-origin POST (`Origin: https://evil.example`) rejected `403 origin_rejected` |
| Rate limiting | BLOCKED (config-only evidence) | No load test was performed (per constraints). Code default is 300 mutating requests/min/IP; live threshold was not proven without disruptive traffic |
| AI disabled by default | PASS | `ai.py` requires both `use_ai=True` and `RECONCILE_AI_ENABLED=1`; the deployed dashboard exposes no AI/propose endpoint and `/api/status` has no AI keys. Live env value itself is not directly readable |
| “local demo” label | FAIL (P2 cosmetic) | The header text is hard-coded in the static JS (`setNotice("local demo")` on successful refresh), not an environment misconfiguration; deployed bytes match GitHub `main`. Recommend renaming to e.g. “live demo” in a future approved change |
| MCP vs web dashboard | PASS (distinct) | Local standalone MCP stdio test passes (1 passed) against `python -m reconcile.mcp_server`; the deployed web service is the FastAPI dashboard only — MCP stdio is not exposed publicly |
| Docs / license / benchmark evidence | PASS | GitHub README renders with simulated-provider disclosures and clear benchmark names; MIT license detected (`Copyright (c) 2026 Mangal Soren`); benchmark evidence equals committed results |

**Issues by severity**

- **P0:** none observed.
- **P1 (deployment config, fix before judging if possible):** set `RECONCILE_SECURE_COOKIES=1` and set a strong `RECONCILE_ADMIN_TOKEN` in Coolify, redeploy, then retest cookie `Secure` flag and an authenticated resolve entered by the operator (never in chat/git). Without the admin token, remote escalation resolve returns `403` for everyone.
- **P2:** rapid-switch selection/result mismatch under latency (disable select while busy or queue latest); hard-coded “local demo” label on the public site.
- **BLOCKED evidence:** container/Docker internals (no VPS access), authenticated admin success (no credentials by design), live rate-limit threshold (no load test), full Docker image build log from origin (local Docker CLI unavailable).

**GO / NO-GO:** **Conditional GO for hackathon submission** — the public demo, scenarios, benchmark, and safety behavior work on the deployed commit. Prefer fixing the two P1 env vars + redeploy first (minutes) so Secure cookies and UI resolve work; do not claim production readiness — simulated providers only.

## Post-env-fix re-verification + P2 closure (2026-12-12)

- Live after Coolify env changes: HTTPS redirect/cert still PASS; session cookie now includes `Secure` (plus HttpOnly/SameSite=Lax); unauthorized resolve now returns `401` (admin token configured) with no state change. Bounded API acceptance: **18/18 pass**.
- P2 static fixes: header/refresh label now reads **Live demo**, and the scenario select is disabled while a run is in progress (`scenarioSelect.disabled = busy`), preventing selector/result mismatch during rapid switching.
- Regression: Ruff clean; pytest **79 passed**; standalone MCP **1 passed**; benchmark regenerated (exit 0) with local endpoint equality.
- Browser (local fixed UI): all 7 scenarios settled correctly; disabled-aware rapid sampler 77 samples/0 mismatches/0 JS exceptions; responsive widths clean. Live site needs a Coolify redeploy to pick up these P2 fixes; authenticated admin resolve remains a manual operator step (token entered only in the user's browser).

## Final adversarial audit (2026-12-12)

Baseline at `bc76dcd`: Ruff clean, pytest 79 passed, standalone MCP 1 passed,
benchmark non-latency fields identical on rerun in a disposable copy.

**Defect found and fixed (P1):** direct provider *success* payloads were
confirmed with insufficient evidence — empty `{}`, `None`, and partial
(missing-amount) payloads returned CONFIRMED; wrong `currency` or wrong
`idempotency_key` were ignored; a malformed amount (`"abc"`) raised `ValueError`
out of `execute`. Reproduced first with 6 failing regression cases, then fixed
minimally in `_semantic_match` (required entity/target/+amount, safe amount
parse, currency/idempotency-key checks when present, non-dict payload rejected;
readback freshness still evaluated first so missing-field reasons stay precise).
After the fix all six cases escalate with exactly one provider call; full suite
is now **86 passed** (79 baseline + 6 semantic + 1 provider-replay).

**Other probes (no defect):** repeated crash→recover is idempotent
(UNKNOWN, second recover empty, then readback CONFIRMED, 1 effect); concurrent
contradictory resolves produce exactly one terminal winner with no extra
provider calls; duplicate resolve and invalid ledger transitions are rejected.

**Mutation testing (disposable copy only, restored after each):**

| Mutation | Relevant tests | Result |
|---|---|---|
| M1 skip unverifiable-escalation in `_verify_unknown` | core irreversible + adversarial unsafe-retry | Detected (core test failed; adversarial second gate in `_prepare_unknown` still blocked) |
| M2 `_semantic_match` always True | semantic mismatch + insufficient-payload cases | Detected (7 failures) |
| M3 `_evidence_freshness` always True | acceptance-closure freshness suite | Detected (9 failures) |
| M4 conflict gate disabled | acceptance-closure AC-14 tests | Detected (3 failures) |
| M5 `_require_admin` no-op | dashboard admin-token test | Detected |
| M6 provider replay disabled (`_find_by_key`→None) | unit tests initially survived (engine readback/state still safe); benchmark B duplicates jumped to 20 | Survivor closed by new direct replay test `test_payment_native_replay_returns_same_effect` (now fails under M6, passes clean) |

**Benchmark fairness:** same scenario/intent/fault definitions and fresh
adapters/ledgers per trial for A/B/C; effects counted consistently as
`len(records)` on a fresh simulated provider per trial; duplicates =
`effects-1` (one intended effect); confirmed/unresolved/escalated are reported
separately (A/B “confirmed” means a provider response was received, even when
duplicates also occurred — both columns must be read together). B is a fair
strong baseline within a trial (stable key generated before dispatch, replay
where native, no retry on ambiguity without native idempotency, breaks on
crash); its key is in-process per trial, not persisted across a process crash.
C always runs with provider native idempotency off, isolating the engine.
No cherry-picking: all 20 trials aggregated, raw JSON retained; rerun
non-latency fields identical (latency varies and is harness-only).

**MCP demonstration:** `examples/mcp_demo.py` (new, temp DB, simulated
providers, AI env unset) drives the real stdio server through the official SDK:
lost-response refund CONFIRMED via readback (1 effect), timeout-before retry
allowed then CONFIRMED (2 attempts), ambiguous notification ESCALATED →
retry blocked → human resolve CONFIRMED (attempt history remains UNKNOWN).
Local MCP stdio is distinct from the deployed FastAPI web dashboard.

## Final production verification (Coolify/Traefik, 2026-12-12)

Live target `https://reconcile.vancegrowth.pro` at GitHub `main` @ `0542de0`.
Bounded, non-destructive checks only; no token was requested or printed.

| Area | Verdict | Evidence |
|---|---|---|
| HTTPS redirect + certificate | PASS (VERIFIED) | HTTP→HTTPS `302`; Let’s Encrypt cert for the host, valid 2026-12-12 → 2027-03-12, SAN matches |
| `/healthz` + security headers | PASS (VERIFIED) | `/healthz` 200 ok; CSP/nosniff/frame/referrer/permissions/no-store present |
| Secure session cookie | PASS (VERIFIED) | `Set-Cookie` now includes `HttpOnly; SameSite=lax; Secure` (value redacted in logs) |
| Public APIs | PASS (VERIFIED) | Scenarios list correct; POST-only demo (`GET` → `405`); docs/openapi `404` |
| Deployed-commit match | PASS (VERIFIED) | Live homepage SHA-256 identical to GitHub `main` static file (includes “Live demo”); live `/api/benchmark` exactly equals committed `bench/results.json` |
| Docker/container internals | BLOCKED | No VPS/SSH access in this session; runtime health is proven indirectly via HTTPS/Traefik responses (`server: uvicorn`). Local Docker CLI remains unavailable, so no local image-build claim is made |
| All 7 scenarios (API) | PASS (VERIFIED) | Bounded script 18/18: success/lost/timeout/crash/duplicate CONFIRMED with exactly 1 refund effect each (timeout-before: retry allowed, 2 attempts); notification ESCALATED, 1 notification, queue=1; conflicting OPEN with `conflict_error`, queue=1 |
| Duplicate prevention / safe retry | PASS (VERIFIED) | Lost-response readback found=1 with 1 effect; timeout-before proved no effect then exactly 1 retry effect |
| Browser scenarios + rapid switching | PASS (VERIFIED) | CDP select+Run: all 7 settled correctly; disabled-aware rapid sampler 77 samples, 0 mismatches, 0 JS exceptions/console errors; screenshots inspected at 1440/1280/768/390px with no horizontal overflow |
| Session isolation | PASS (VERIFIED) | Independent jars: owner queue=1, stranger queue=0/ops=[] |
| Unauthorized admin | PASS (VERIFIED) | Resolve without token rejected `401` from owner and stranger sessions; no state change |
| Authenticated admin resolve | BLOCKED | Manual operator step only (token entered in the user’s browser; never requested/exposed/logged here) |
| Origin validation | PASS (VERIFIED) | Single cross-origin POST rejected `403 origin_rejected` |
| Rate limiting | BLOCKED (threshold) | Code default 300 mutating req/min; live threshold not proven (no load test, per constraints) |
| AI disabled by default | PASS (VERIFIED surface) | Dashboard exposes no AI/propose endpoint and status has no AI keys; `ai.py` requires both `use_ai` and `RECONCILE_AI_ENABLED=1`. Live env value itself is not directly readable (**INFERRED** from behavior/code) |
| “local demo” label | PASS after fix (VERIFIED) | Live homepage now shows “Live demo” (hash matches `main`); it was hard-coded frontend text, not an env misconfiguration |
| MCP vs web | PASS (VERIFIED, distinct) | Local standalone MCP stdio test passes (1 passed) via `python -m reconcile.mcp_server`; deployed web service is FastAPI dashboard only — MCP stdio is not exposed publicly |
| Docs / license / benchmark | PASS (VERIFIED) | README simulated/benchmark/MCP-local disclosures present; MIT license detected on GitHub; benchmark UI/API equals committed results |

**Benchmark display proposal (not implemented — awaiting approval):** the
generated JSON already contains `confirmed_rate`, `unresolved_rate`, and
`escalated_rate` for **all three** strategies, but the UI only surfaces C’s
outcome columns. Actual data (trials with duplicates / confirmed / unresolved /
escalated): lost-response A 20/20·100%·0%·0%, B 0/20·100%·0%·0%, C 0/20·100%·0%·0%;
timeout-before all 0/20·100%·0%·0%; no-native A 20/20·100%·0%·0%, B 0/20·0%·100%·0%,
C 0/20·100%·0%·0%; notification A 20/20·100%·0%·0%, B 0/20·0%·100%·0%,
C 0/20·0%·100%·100% escalated; duplicate A 20/20·100%·0%·0%, B/C 0/20·100%·0%·0%.
Minimal fairer display: keep the 5-row table, enrich each A/B/C duplicate cell
with its outcome (e.g. “20/20 trials · 100% confirmed”, “0/20 · 100% unresolved”,
C adds “· 100% escalated” for notification), and footnote that A/B “confirmed”
means a provider success response while C “confirmed” means ledger CONFIRMED.
No new metrics, methodology unchanged, ~10-line `renderBenchmark` change.
Worthwhile: **yes (P2 presentation)** — it prevents the misleading impression
that A/B never confirm and makes B’s no-replay unresolved cases explicit.

**GO / NO-GO:** **Conditional GO upgraded to GO for hackathon submission**
(simulated demo scope) — P1 env issues are fixed live (Secure cookie + admin
token configured, unauthorized `401`), all scenarios/benchmark/browser checks
pass, and the deployed bytes match `main`. Remaining non-blocking items:
manual authenticated-resolve confirmation by the operator, Docker/container
inspection (no access), benchmark A/B outcome display (proposal above, needs
approval + redeploy), demo video/slides, and organizer unknowns. Do not claim
production readiness — simulated providers only.

### Benchmark presentation improvement (2026-12-12, implemented)

The dashboard table previously showed duplicates for A/B/C but
confirmed/unresolved/escalated only for C, even though the generated JSON
already contains all three rates for every strategy. The presentation now
shows confirmed/unresolved under **each** strategy’s duplicate cell plus a
compact aggregate strip derived programmatically from the trial counts
(A: 80/100 duplicate trials · 100% confirmed · 0% unresolved; B: 0/100 · 60%
confirmed · 40% unresolved; C: 0/100 · 80% confirmed · 20% unresolved ·
20% escalated). Footnote clarifies that A/B “confirmed” means a provider
success response, C “confirmed” means ledger CONFIRMED, and escalated is a
subset of unresolved. No benchmark methodology or metrics were changed;
local browser verification confirmed 5 rendered rows, the aggregate strip,
and clear scenario names with no console errors. Live adoption requires the
next Coolify redeploy of this commit.

### Benchmark presentation refinement (implemented locally, redeploy pending)

Presentation-only change in `reconcile/static/index.html` (`renderBenchmark`):
computed headline metrics (**0/100** duplicate trials with Reconcile, **80%**
ledger-confirmed, **50%** fewer unresolved vs B — all derived in JS from the
generated JSON totals), a clean aggregate A/B/C comparison table
(duplicate trials / confirmed / unresolved rows), minimal B-vs-C unresolved
bars (40% vs 20%), and the previous scenario-level table preserved inside an
expandable “Detailed scenario results” section. Footnote retains the
provider-response (A/B) vs ledger-CONFIRMED (C) distinction and the
escalated ⊆ unresolved disclosure. No methodology, metrics, engine, or API
changes. Live adoption requires committing/pushing this change and a Coolify
redeploy; until then the deployed table still shows the previous layout.

## Not yet verified (PENDING)

- Docker image build/run locally (Docker CLI is not installed in this environment).
  The Coolify build is evidenced indirectly by the live HTTPS application and
  commit-matched static/benchmark bytes; container internals were not inspected
  (no VPS access in the verification session).
- Real network/API latency and real provider idempotency/readback freshness behavior.
- Production multi-tenant security and reverse-proxy rate-limit behaviour.
- Public submission readiness: the product git repository has no commits or
  remotes yet and the root `submission/` directory was empty during inspection.
  An MIT LICENSE draft is present for approval (holder/terms not yet approved).
- GitHub publication: blocked on installing/authenticating GitHub CLI and
  setting a proper git commit email (34 audited files are staged; no commit or
  push has been performed in this pass).
