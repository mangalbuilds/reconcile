# Reconcile — MCP Action Safety Kit

Reconcile is a reusable MCP toolkit that helps AI agents avoid duplicate
external side effects in covered scenarios when an action's outcome is ambiguous
(timeout, dropped response, crash). It is built for the **Agent Stack 48**
hackathon, track **Tools & Toolkits for AI Agents**.

Simulated services only. No real payments and no real notifications are sent.

## The problem

When an agent calls a mutating tool and loses the response, it cannot know
whether the action happened. Retrying can duplicate the effect; not retrying can
leave the action incomplete. Reconcile makes that uncertainty explicit and safe:

- persist intent **before** dispatch;
- treat a lost response as `UNKNOWN`, never automatic `FAILED`;
- verify with authoritative readback when available;
- block unsafe retries of irreversible actions;
- escalate unverifiable outcomes to a human.

## What it does

| Requirement | Implementation |
|---|---|
| Persist intent before dispatch | SQLite ledger write in `engine.begin` before any adapter call |
| Stable identities / idempotency keys | HMAC-signed operation tokens bound to canonical intent |
| Durable action ledger | SQLite WAL: operations, attempts, claims, verifications, queue |
| Duplicate / conflicting payload detection | Same client key + different payload is rejected; cross-operation conflicts flagged |
| Ambiguous failure handling | `TimeoutBeforeExecution` vs `TimeoutAfterExecution` -> `FAILED` vs `UNKNOWN` |
| Readback verification | Non-mutating readback adapter; verification events stored separately |
| Human review | Escalation queue for irreversible/ambiguous/mismatched outcomes |
| Crash recovery | Attempts recovered as `ABORTED` (no send marker) or `UNKNOWN` (may have sent) |
| Working MCP tools | Official MCP Python SDK (`mcp` 2.x `MCPServer`) over stdio |

## Architecture

```
Unmodified MCP client
        │ stdio (MCP)
        ▼
Reconcile MCP server (MCPServer, official Python SDK)
        │
        ├── identity: HMAC intent-bound operation tokens
        ├── SQLite ledger: operations · attempts · claims · verifications · queue
        ├── conflict gate + retry policy + state machines
        ├── dispatcher ──► simulated refund API (readback)
        │                 simulated notification API (no readback)
        └── readback / verifier / human escalation
```

Operation states: `OPEN -> CONFIRMED | FAILED | ESCALATED` (human resolution may
close `ESCALATED`). Attempt states: `CREATED -> ATTEMPTING -> DISPATCHED ->
SUCCEEDED | FAILED | UNKNOWN | ABORTED`. A retry creates a new attempt; it does
not reverse a terminal state.

## Quickstart

Requires [`uv`](https://docs.astral.sh/uv/) (Python 3.12 is pinned).

```bash
cd product/reconcile   # omit this cd if this directory is the repository root
uv sync

# tests (86 passing)
uv run pytest -q

# fair A/B/C benchmark (writes bench/results.json + bench/RESULTS.md)
uv run python bench/benchmark.py

# dashboard
uv run python -m uvicorn reconcile.dashboard:app --port 8791
# open http://127.0.0.1:8791

# MCP server (stdio)
uv run python -m reconcile.mcp_server
```

## Use it from an MCP client

The MCP server runs locally over stdio (`python -m reconcile.mcp_server`); it is not exposed by the deployed web dashboard, which serves only the demo UI and its HTTP API.

```json
{
  "mcpServers": {
    "reconcile": {
      "command": "/absolute/path/product/reconcile/.venv/bin/python",
      "args": ["-m", "reconcile.mcp_server"],
      "env": { "RECONCILE_DB": "/tmp/reconcile.db" }
    }
  }
}
```

## MCP tools

| Tool | Purpose |
|---|---|
| `begin_refund(entity, target, amount, idempotency_key?)` | Persist a refund intent, return an operation token |
| `begin_notification(entity, target, idempotency_key?)` | Persist an irreversible notification intent |
| `execute_action(operation_token)` | Dispatch once; lost responses become `UNKNOWN` |
| `get_action(operation_token)` | Operation, attempts and verification receipts |
| `verify_action(operation_token)` | Non-mutating readback |
| `retry_action(operation_token)` | Ask whether a retry is safe (never dispatches) |
| `recover_actions()` | Reclassify in-flight attempts after a restart |
| `resolve_action(operation_token, confirmed, note)` | Human resolution for an escalated operation |
| `schedule_fault(tool, mode, times)` | Demo fault injection (`ok`, `timeout_before`, `timeout_after`, `crash_after`) |
| `demo_status()` / `human_queue()` | Demo counters and human queue |
| `propose_safety_contract(tool, use_ai?)` | Draft advisory safety contract (approval-gated) |
| `approve_safety_contract(tool, approved_by)` | Human approval gate |
| `safety_contract_status(tool)` / `list_safety_contracts()` | Contract status |

## Dashboard scenarios

Open the dashboard and run: payment success, lost response -> readback, timeout
before -> safe retry, crash -> recover -> verify, notification ambiguous ->
escalate, duplicate request (check the run's effect counter), conflicting payload -> rejected.

## Dashboard hardening

- Demo runs are **POST-only** and isolated per random server-side session cookie.
- Cross-origin mutations rejected; bodies capped; mutating calls rate limited.
- `/healthz` for probes; CSP, `X-Frame-Options: DENY`, `nosniff`, no-store.
- `/api/resolve` requires `X-Admin-Token` for remote clients when
  `RECONCILE_ADMIN_TOKEN` is set.
- Deployment: see [`DEPLOYMENT.md`](DEPLOYMENT.md) (Dockerfile + Coolify).

## Benchmark (actual results)

20 trials per approach per scenario. **A** = naive retry, **B** = native
idempotency-only (correctly implemented), **C** = Reconcile. Effects are
simulated; latency is harness wall-clock, not network latency.

| Scenario | A duplicates | B duplicates | C duplicates | C confirmed |
|---|---|---|---|---|
| Payment — lost response, then readback | 20/20 trials | 0/20 | 0/20 | 100% |
| Payment — timeout before dispatch | 0/20 | 0/20 | 0/20 | 100% |
| Payment — lost response without native replay | 20/20 | 0/20 | 0/20 | 100% (B unresolved 100%) |
| Notification — lost response, no readback | 20/20 | 0/20 | 0/20 | 0% (escalated 100%) |
| Payment — duplicate request | 20/20 | 0/20 | 0/20 | 100% |

Full table: [`bench/RESULTS.md`](bench/RESULTS.md). Raw data: `bench/results.json`.

The “lost response without native replay” row is the honest C advantage: B has no
provider replay to fall back on, so it ends unresolved; C confirms by readback.

## Minimal AI safety-contract proposal (P0-13)

- Default is a **deterministic template** — no model required, AI disabled.
- If `RECONCILE_AI_ENABLED=1` and a local Ollama endpoint is available, a draft
  may be generated via `RECONCILE_OLLAMA_URL` / `RECONCILE_OLLAMA_MODEL`.
- Drafts are schema-validated and stored with provenance. **Only a human can
  approve** a contract; the AI never activates, confirms, retries or escalates.
- The deterministic core test suite passes with AI disabled; see `TEST_RESULTS.md` for the AC-by-AC evidence matrix and remaining gaps.

## Honest limitations

- Simulated external services; not a production payment/notification integration.
- Exactly-once execution is not guaranteed (and cannot be). Reconcile reduces
  duplicate risk for covered tools/scenarios and escalates the rest.
- Readback is not universal; tools without it are escalated on ambiguity.
- Benchmark latency is local harness time, not real network latency.
- The dashboard is a hardened demo, not a multi-tenant production service:
  sessions are in memory and rate limiting keys on the direct client address.
- Docker deployment files are provided but the image was not built in this
  environment (Docker CLI unavailable). See `TEST_RESULTS.md`.
- No claim of "world's first" or competitor-free operation.

## Layout

```
product/reconcile/
  reconcile/        engine, ledger, identity, states, simulated services,
                    runtime, MCP server, dashboard, AI contract proposal
  reconcile/static/ dashboard HTML/CSS/JS
  tests/            core, adversarial (real SIGKILL), acceptance closure, MCP stdio, dashboard, AI (86 tests)
  bench/            A/B/C harness + actual results
  pyproject.toml    pinned via uv.lock
  Dockerfile        dashboard container
  DEPLOYMENT.md     Coolify/VPS steps and env vars
  LICENSE           MIT license (draft for approval)
  TEST_RESULTS.md   commands and observed output
```

## Status

P0 core, MCP integration, adversarial/real-crash tests, benchmark, hardened
dashboard, deployment files and the approval-gated AI proposal are implemented
and tested locally. Next: demo video, slides, public repo and submission.
