<p align="center">
  <img src="assets/reconcile-cover.png" alt="Reconcile — Verify before retrying" width="100%">
</p>

<h1 align="center">Reconcile — MCP Action Safety Kit</h1>

<p align="center">
  A safety layer between AI agents and their tools that reduces the risk of duplicate actions when responses are lost.
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-10b981?style=for-the-badge&logo=python&logoColor=white">
  <img alt="MCP SDK 2.3.0" src="https://img.shields.io/badge/MCP%20SDK-2.3.0-10b981?style=for-the-badge">
  <img alt="86 tests passing" src="https://img.shields.io/badge/tests-86%20passing-10b981?style=for-the-badge">
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-10b981?style=for-the-badge">
</p>

<p align="center">
  <strong><a href="https://reconcile.vancegrowth.pro">▸ Live demo</a></strong> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#benchmark">Benchmark</a> ·
  <a href="#mcp-integration">MCP integration</a> ·
  <a href="TEST_RESULTS.md">Test evidence</a> ·
  <a href="DEPLOYMENT.md">Deployment</a>
</p>

> **Simulated providers only.** No real payments and no real notifications are sent. The MCP server is a **local-only stdio** integration; the deployed site is the demo dashboard and its HTTP API.

Built for **Agent Stack 48** (LabLab), track **Tools & Toolkits for AI Agents**.

---

## The problem: one request, two refunds?

Imagine an AI agent asks a payment tool for one refund. The refund happens — but the response is lost on the way back.

Now the agent has two bad options:

- **Retry** → if the first refund actually landed, the customer is refunded **twice**.
- **Don't retry** → the action may stay **unresolved** forever.

A lost response means the outcome is **UNKNOWN** — not "failed". Reconcile makes that uncertainty explicit and safe: persist intent *before* dispatch, verify with evidence when available, never retry blindly, and escalate what cannot be verified to a human.

## What it does

| Requirement | Implementation |
|---|---|
| Persist intent before dispatch | SQLite ledger write in `engine.begin` before any adapter call |
| Stable identities / idempotency keys | HMAC-signed operation tokens bound to canonical intent |
| Durable action ledger | SQLite WAL: operations, attempts, claims, verifications, queue |
| Duplicate / conflicting payload detection | Same token + different payload is rejected; cross-operation conflicts flagged |
| Ambiguous failure handling | `TimeoutBeforeExecution` vs `TimeoutAfterExecution` → `FAILED` vs `UNKNOWN` |
| Readback verification | Non-mutating readback adapter; verification events stored separately |
| Human review | Escalation queue for irreversible/ambiguous/mismatched outcomes |
| Crash recovery | Attempts recovered as `ABORTED` (no send marker) or `UNKNOWN` (may have sent) |
| Working MCP tools | Official MCP Python SDK (`mcp` 2.3.0, `MCPServer`) over stdio |

## Live dashboard

| Lost payment response → **Confirmed** (1 effect, no second refund) | Ambiguous notification → **Human escalation** (no readback exists) |
|---|---|
| <img src="assets/dashboard-confirmed.png" alt="Dashboard: lost payment response confirmed by readback with one effect" width="100%"> | <img src="assets/dashboard-escalated.png" alt="Dashboard: ambiguous notification escalated to the human review queue" width="100%"> |

Try it yourself: **[reconcile.vancegrowth.pro](https://reconcile.vancegrowth.pro)**

## Architecture

```mermaid
flowchart LR
    subgraph Client["Unmodified MCP client"]
        C["MCP client<br/>(stdio, local-only)"]
    end
    subgraph Safe["Reconcile safety layer"]
        E["Safety engine<br/>tokens · conflict gate<br/>retry policy · state machines"]
        L[("SQLite WAL ledger<br/>operations · attempts<br/>verifications · queue")]
        E --- L
    end
    subgraph Prov["Simulated providers"]
        R["Refund API<br/>(authoritative readback)"]
        N["Notification API<br/>(no readback)"]
    end
    H["Human review queue<br/>(unverifiable outcomes)"]
    C --> E --> R
    E --> N
    E -. escalate .-> H
```

Operation states: `OPEN -> CONFIRMED | FAILED | ESCALATED` (human resolution may close `ESCALATED`). Attempt states: `CREATED -> ATTEMPTING -> DISPATCHED -> SUCCEEDED | FAILED | UNKNOWN | ABORTED`. A retry creates a new attempt; it does not reverse a terminal state.

## Benchmark

**300 simulated trials total — 100 per strategy** (5 scenarios × 20 trials). **A** = naive retry, **B** = native idempotency only (correctly implemented), **C** = Reconcile.

| Strategy | Duplicate trials | Confirmed | Unresolved |
|---|---:|---:|---:|
| A · Naive retry | **80 / 100** | 100%\* | 0% |
| B · Native idempotency only | 0 / 100 | 60%\* | **40%** |
| **C · Reconcile** | **0 / 100** | **80%** (ledger) | **20%** (all escalated) |

- Reconcile had **0/100 duplicate trials**, **80% ledger-confirmed**, **20% escalated** — a **50% relative reduction in unresolved outcomes vs B**.
- \* For A/B, "confirmed" means the provider reported success (which can co-occur with a duplicate). For C, CONFIRMED means *ledger-confirmed from evidence*. Escalated ⊆ unresolved.
- Effects are simulated; latency in the raw results is local harness wall-clock, not network latency.

Full per-scenario table: [`bench/RESULTS.md`](bench/RESULTS.md) · Raw data: `bench/results.json`

The "lost response without native replay" scenario is the honest C advantage: B has no provider replay to fall back on, so it ends unresolved; C confirms by readback.

## Quickstart

Requires [`uv`](https://docs.astral.sh/uv/) (Python 3.12 is pinned).

```bash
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

## MCP integration

The MCP server runs locally over stdio (`python -m reconcile.mcp_server`); it is not exposed by the deployed web dashboard, which serves only the demo UI and its HTTP API.

```json
{
  "mcpServers": {
    "reconcile": {
      "command": "/absolute/path/to/reconcile/.venv/bin/python",
      "args": ["-m", "reconcile.mcp_server"],
      "env": { "RECONCILE_DB": "/tmp/reconcile.db" }
    }
  }
}
```

### MCP tools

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

Reproducible end-to-end example (real stdio server, temp DB): `uv run python examples/mcp_demo.py`

## Testing & engineering evidence

- **86 passing tests** (`uv run pytest -q`), Ruff clean — see [`TEST_RESULTS.md`](TEST_RESULTS.md) for the AC-1…15 evidence matrix against the simulated P0 scope.
- **Adversarial suite:** concurrent duplicate workers, forged/tampered tokens, stale or missing readback, unsafe-retry blocks, conflict-gate bypass attempts, unauthorized admin resolution.
- **Real crash recovery:** a subprocess is `SIGKILL`ed *after* the durable external effect; on restart it recovers as `UNKNOWN`, verifies by readback, and the effect count stays at **1**.
- **Mutation testing:** 6 targeted mutations (unsafe-retry, semantic-bypass, freshness-bypass, conflict-gate, admin-bypass, provider-replay). Five were caught by unit tests. The sixth (disabled provider replay) initially survived unit tests, was caught by the benchmark (B duplicates jumped to 20), and was then closed with a direct regression test — all six are now detected.
- **MCP integration:** standalone stdio test drives the real server with the official SDK `ClientSession`.
- Deterministic core verified with the AI proposal disabled/unreachable (AC-10).

## Dashboard scenarios & hardening

Open the dashboard and run: payment success, lost response → readback, timeout before → safe retry, crash → recover → verify, notification ambiguous → escalate, duplicate request (check the run's effect counter), conflicting payload → rejected.

- Demo runs are **POST-only** and isolated per random server-side session cookie.
- Cross-origin mutations rejected; bodies capped; mutating calls rate limited.
- `/healthz` for probes; CSP, `X-Frame-Options: DENY`, `nosniff`, no-store.
- `/api/resolve` requires `X-Admin-Token` for remote clients when `RECONCILE_ADMIN_TOKEN` is set.
- Deployment: see [`DEPLOYMENT.md`](DEPLOYMENT.md) (Dockerfile + Coolify/Render).

## Minimal AI safety-contract proposal (P0-13)

- Default is a **deterministic template** — no model required, AI disabled.
- If `RECONCILE_AI_ENABLED=1` and a local Ollama endpoint is available, a draft may be generated via `RECONCILE_OLLAMA_URL` / `RECONCILE_OLLAMA_MODEL`.
- Drafts are schema-validated and stored with provenance. **Only a human can approve** a contract; the AI never activates, confirms, retries or escalates.
- Approved contracts are recorded but not consumed by the deterministic engine.

## Honest limitations & roadmap

**Limitations**

- Simulated external services; not a production payment/notification integration.
- Exactly-once execution is **not** guaranteed (and cannot be). Reconcile reduces duplicate risk for covered tools/scenarios and escalates the rest.
- Readback is not universal; tools without it are escalated on ambiguity.
- Benchmark latency is local harness time, not real network latency.
- The dashboard is a hardened demo, not a multi-tenant production service: sessions are in memory and rate limiting keys on the direct client address.
- No claim of "world's first" or competitor-free operation.

**Roadmap**

- Real provider adapters with authoritative readback.
- Durable multi-process/multi-host ledger backends.
- Pluggable per-tool safety policies and richer evidence sources.

## Repository layout

```
reconcile/          repository root
  reconcile/        engine, ledger, identity, states, simulated services,
                    runtime, MCP server, dashboard, AI contract proposal
  reconcile/static/ dashboard HTML/CSS/JS
  assets/           cover + dashboard screenshots used above
  examples/         reproducible MCP stdio demo
  tests/            core, adversarial (real SIGKILL), acceptance closure, MCP stdio, dashboard, AI (86 tests)
  bench/            A/B/C harness + actual results
  pyproject.toml    pinned via uv.lock
  Dockerfile        dashboard container
  DEPLOYMENT.md     deployment steps and env vars
  LICENSE           MIT
  TEST_RESULTS.md   commands and observed output
```

## Author

Built by **Mangal Soren** — [github.com/mangalbuilds](https://github.com/mangalbuilds) · Live demo: [reconcile.vancegrowth.pro](https://reconcile.vancegrowth.pro)

**Verify before retrying.**
