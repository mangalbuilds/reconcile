"""FastAPI dashboard for the Reconcile demo.

Run with: ``uvicorn reconcile.dashboard:app --reload``

Hardening notes:
- demo runs are per-session and POST-only;
- API calls are rate limited per client and bodies are size capped;
- cross-origin mutations are rejected;
- resolving a human review requires ``RECONCILE_ADMIN_TOKEN`` for non-local clients.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
from collections import OrderedDict, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from .demo import SCENARIOS, DemoRunner

STATIC_DIR = Path(__file__).resolve().parent / "static"
BENCHMARK_PATH = Path(__file__).resolve().parents[1] / "bench" / "results.json"

SESSION_COOKIE = "reconcile_session"
SESSION_TTL = int(os.environ.get("RECONCILE_SESSION_TTL", "3600"))
MAX_SESSIONS = int(os.environ.get("RECONCILE_MAX_SESSIONS", "64"))
SECURE_COOKIES = os.environ.get("RECONCILE_SECURE_COOKIES") == "1"
ADMIN_TOKEN = os.environ.get("RECONCILE_ADMIN_TOKEN")
RATE_LIMIT = int(os.environ.get("RECONCILE_RATE_LIMIT", "300"))
RATE_WINDOW = 60.0
MAX_BODY_BYTES = int(os.environ.get("RECONCILE_MAX_BODY_BYTES", "16384"))
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}

app = FastAPI(
    title="Reconcile — MCP Action Safety Kit",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

_sessions: OrderedDict[str, tuple[DemoRunner, float]] = OrderedDict()
_sessions_lock = threading.RLock()
_hits: dict[str, list[float]] = defaultdict(list)
_hits_lock = threading.Lock()


class ResolveRequest(BaseModel):
    operation_id: str
    confirmed: bool
    note: str


def _session(request: Request) -> DemoRunner:
    evicted: list[DemoRunner] = []
    with _sessions_lock:
        now = time.time()
        sid = request.cookies.get(SESSION_COOKIE)
        if sid:
            entry = _sessions.get(sid)
            if entry is not None and now - entry[1] < SESSION_TTL:
                _sessions.move_to_end(sid)
                return entry[0]
            stale = _sessions.pop(sid, None)
            if stale is not None:
                evicted.append(stale[0])

        sid = secrets.token_urlsafe(24)
        runner = DemoRunner()
        _sessions[sid] = (runner, now)
        request.state.new_session_id = sid
        while len(_sessions) > MAX_SESSIONS:
            _, (old_runner, _) = _sessions.popitem(last=False)
            evicted.append(old_runner)

    for old_runner in evicted:
        old_runner.close()
    return runner


def _rate_ok(key: str) -> bool:
    with _hits_lock:
        if len(_hits) > 4096:
            _hits.clear()
        now = time.monotonic()
        cutoff = now - RATE_WINDOW
        bucket = _hits[key]
        while bucket and bucket[0] < cutoff:
            bucket.pop(0)
        if len(bucket) >= RATE_LIMIT:
            return False
        bucket.append(now)
        return True


def _origin_ok(request: Request) -> bool:
    if request.headers.get("sec-fetch-site") == "cross-site":
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    parsed = urlparse(origin)
    host = request.headers.get("host", "")
    if parsed.netloc == host:
        return True
    allowed = {
        item.strip()
        for item in os.environ.get("RECONCILE_ALLOWED_ORIGINS", "").split(",")
        if item.strip()
    }
    return origin in allowed


def _require_admin(request: Request) -> None:
    if ADMIN_TOKEN:
        provided = request.headers.get("x-admin-token", "")
        if not hmac.compare_digest(provided, ADMIN_TOKEN):
            raise HTTPException(status_code=401, detail="invalid admin token")
        return
    host = request.client.host if request.client else ""
    if host not in LOCAL_HOSTS:
        raise HTTPException(
            status_code=403, detail="admin token required to resolve from a remote client"
        )


def _secure(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    )
    response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") or path == "/healthz":
        client = request.client.host if request.client else "unknown"
        if (
            path.startswith("/api/")
            and request.method in MUTATING
            and not _rate_ok(client)
        ):
            return _secure(
                JSONResponse(
                    status_code=429,
                    content={"error": "rate_limited"},
                    headers={"Retry-After": str(int(RATE_WINDOW))},
                )
            )
        if request.method in MUTATING and not _origin_ok(request):
            return _secure(
                JSONResponse(status_code=403, content={"error": "origin_rejected"})
            )
        length = request.headers.get("content-length")
        if length is not None:
            try:
                too_large = int(length) > MAX_BODY_BYTES
            except ValueError:
                too_large = True
            if too_large:
                return _secure(
                    JSONResponse(status_code=413, content={"error": "body_too_large"})
                )

    response = await call_next(request)
    sid = getattr(request.state, "new_session_id", None)
    if sid:
        response.set_cookie(
            SESSION_COOKIE,
            sid,
            max_age=SESSION_TTL,
            httponly=True,
            samesite="lax",
            secure=SECURE_COOKIES,
        )
    return _secure(response)


@app.get("/")
def index(request: Request) -> FileResponse:
    _session(request)
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "reconcile-dashboard"}


@app.get("/api/scenarios")
def scenarios() -> dict[str, list[str]]:
    return {"scenarios": SCENARIOS}


@app.get("/api/benchmark")
def benchmark() -> Any:
    try:
        return JSONResponse(content=json.loads(BENCHMARK_PATH.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return JSONResponse(
            status_code=503,
            content={"error": "benchmark_unavailable", "detail": "generated benchmark results not found"},
        )
    except (OSError, json.JSONDecodeError):
        return JSONResponse(
            status_code=503,
            content={"error": "benchmark_unavailable", "detail": "generated benchmark results are unreadable"},
        )


@app.post("/api/demo/{name}")
def run_demo(name: str, request: Request) -> Any:
    runner = _session(request)
    try:
        return runner.run(name)
    except Exception as exc:  # noqa: BLE001 - demo errors returned as JSON
        return JSONResponse(
            status_code=400,
            content={"error": type(exc).__name__, "detail": str(exc)},
        )


@app.get("/api/status")
def status(request: Request) -> dict[str, Any]:
    return _session(request).status()


@app.get("/api/operations")
def operations(request: Request) -> dict[str, Any]:
    return _session(request).operations()


@app.get("/api/queue")
def queue(request: Request) -> dict[str, Any]:
    return _session(request).human_queue()


@app.post("/api/resolve")
def resolve(payload: ResolveRequest, request: Request) -> Any:
    _require_admin(request)
    runner = _session(request)
    try:
        return runner.resolve_operation(payload.operation_id, payload.confirmed, payload.note)
    except Exception as exc:  # noqa: BLE001 - demo errors returned as JSON
        return JSONResponse(
            status_code=400,
            content={"error": type(exc).__name__, "detail": str(exc)},
        )
