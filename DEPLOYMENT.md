# Deploying Reconcile on a VPS with Coolify

This document covers the **dashboard** container. The MCP server is a **stdio**
process and should be run by the agent host (or locally), not exposed on a public
port.

Everything is simulated: no real payments and no real notifications are sent.

## What runs where

| Process | Transport | Public? | Command |
|---|---|---|---|
| Dashboard | HTTP | yes (behind Coolify/Traefik) | `python -m uvicorn reconcile.dashboard:app` |
| MCP server | stdio | no | `python -m reconcile.mcp_server` |

The dashboard keeps per-session state **in memory**. It is intentionally
ephemeral: restarting the container resets demo sessions. The MCP server persists
its ledger at `RECONCILE_DB`.

## Build and run locally

```bash
cd product/reconcile   # omit this cd if this directory is the repository root
docker build -t reconcile-dashboard .
docker run --rm -p 8080:8080 \
  -e RECONCILE_ADMIN_TOKEN="$(openssl rand -hex 24)" \
  -e RECONCILE_SECURE_COOKIES=0 \
  reconcile-dashboard
# open http://127.0.0.1:8080
```

Verify:

```bash
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS -X POST http://127.0.0.1:8080/api/demo/payment_lost_response | head -c 200
```

## Render (free Docker web service)

Use this when deploying the public demo from GitHub. This is configuration
guidance only — it does not claim a live deployment was verified.

1. Push this repository to GitHub (public repo: `mangalbuilds/reconcile`).
2. In Render, create a **Web Service** from that repository.
3. Runtime: **Docker**. Dockerfile path: `./Dockerfile` (if the repo root is this
   directory; adjust if the repo root is the parent workspace).
4. Instance type: **Free**. Region: choose the closest available region.
5. Port: do not hardcode one. The Dockerfile starts uvicorn with
   `exec python -m uvicorn reconcile.dashboard:app --host 0.0.0.0 --port ${PORT:-8080}`,
   so Render’s injected `$PORT` is honored. Health check path: `/healthz`.
6. Environment variables (set in Render, never in git):

   | Name | Value |
   |---|---|
   | `RECONCILE_ADMIN_TOKEN` | Required. Long random secret (`openssl rand -hex 24`). Enter the same value in the dashboard admin-token field to resolve escalations. |
   | `RECONCILE_SECURE_COOKIES` | `1` (HTTPS on Render) |
   | `RECONCILE_AI_ENABLED` | `0` (explicit; AI is disabled by default) |
   | `RECONCILE_ALLOWED_ORIGINS` | Optional, e.g. `https://<your-service>.onrender.com` or your custom domain |
   | `RECONCILE_RATE_LIMIT` | Optional, default `300` mutating requests/min |

7. After deploy, verify:
   - `GET /healthz` returns `{"status":"ok",...}`.
   - The homepage loads with “Simulated providers only” visible.
   - `GET /api/demo/payment_success` returns `405` (POST-only).
   - Run each scenario; simulated effects only.

Render Free limitations for this demo:

- The filesystem is **ephemeral**: restarts/redeploys wipe local files. The
  dashboard does not persist sessions in SQLite — per-session demo state is
  in memory and resets on restart, redeploy, spin-down, or eviction. The
  SQLite ledger at `RECONCILE_DB` is used only by the stdio MCP server, which
  is not deployed as the web service.
- Free services **spin down after inactivity** and cold-start on the next
  request (first load may be slow or briefly fail while waking).
- No persistent disk, custom domains can be added but TLS is provided by Render.
- Keep `RECONCILE_AI_ENABLED=0`; no model/provider keys are needed or stored.

## Coolify steps

1. Push the repo and create a new Coolify resource from the repository.
2. Build pack: **Dockerfile**; Dockerfile location: `product/reconcile/Dockerfile`
   (set the base/build directory to `product/reconcile` if Coolify asks). If you
   publish only the contents of `product/reconcile/` as the repository root, use
   `/Dockerfile` with the repository root as build context instead.
3. Port: `8080`. Health check path: `/healthz`.
4. Attach a domain and enable HTTPS in Coolify.
5. Add environment variables (table below), then deploy.
6. Open the domain, run every scenario, and confirm:
   - the human queue shows the notification escalation;
   - the **admin token** field resolves it;
   - `GET /api/demo/<name>` returns `405` (mutations are POST-only);
   - responses include `X-Frame-Options: DENY` and a CSP.

No volume is required for the demo. The dashboard does not read `RECONCILE_DB`;
that variable is used only by the stdio MCP server. Persisting dashboard
sessions would require a code change.

## Environment variables

| Name | Default | Required in production | Notes |
|---|---|---|---|
| `RECONCILE_ADMIN_TOKEN` | unset | **yes** | Required for `/api/resolve` from non-local clients. Enter the same value in the dashboard's admin-token field. |
| `RECONCILE_SECURE_COOKIES` | `0` | **yes** (HTTPS) | Set to `1` so the session cookie is `Secure`. |
| `RECONCILE_ALLOWED_ORIGINS` | unset | recommended | Comma-separated extra origins allowed to POST, e.g. `https://reconcile.example.com`. |
| `RECONCILE_RATE_LIMIT` | `300` | optional | Mutating requests (demo POST, resolve) per client per 60 s; reads are not limited. |
| `RECONCILE_MAX_BODY_BYTES` | `16384` | optional | Reject larger request bodies with `413`. |
| `RECONCILE_SESSION_TTL` | `3600` | optional | Session lifetime in seconds. |
| `RECONCILE_MAX_SESSIONS` | `64` | optional | In-memory session cap (oldest evicted). |
| `RECONCILE_DB` | `reconcile.db` | MCP only | Ledger path for the stdio MCP server. |

Never commit tokens. Set them in Coolify's encrypted environment UI.

## Security posture

- Demo runs are **POST-only** and scoped to a random server-side session cookie.
- Cross-origin mutations are rejected (`Origin` / `Sec-Fetch-Site`).
- Request bodies over the limit are rejected before parsing.
- Mutating API calls are rate limited per client; reads are not limited.
- Security headers: CSP, `X-Frame-Options: DENY`, `nosniff`, no-referrer,
  permissions policy, `Cache-Control: no-store`.
- Human resolution requires `X-Admin-Token` for remote clients when
  `RECONCILE_ADMIN_TOKEN` is set.
- FastAPI docs/OpenAPI endpoints are disabled.

Known limits:

- Rate limiting keys on the direct client address. If the reverse proxy does not
  forward the real client IP, all users share one bucket. Keep Coolify/Traefik
  in front and tune the limit.
- Session state is in memory and disappears on restart or eviction.
- This is a hackathon demo, not a multi-tenant production service.

## Rollback

In Coolify, redeploy the previous image/commit. Because dashboard state is
ephemeral, no migration or cleanup is needed.
