"""Official MCP Python SDK (v2 ``MCPServer``) stdio server exposing Reconcile tools.

Run with: ``python -m reconcile.mcp_server``
The server is intentionally local-first; simulated services never touch real money
or real notification channels.
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer

from .runtime import ReconcileRuntime

runtime = ReconcileRuntime(os.environ.get("RECONCILE_DB", "reconcile.db"))

mcp = MCPServer(
    "Reconcile",
    instructions=(
        "Action-safety toolkit for AI agents. Persist intent before dispatch, "
        "prevent unsafe retries, verify with readback, and escalate ambiguity to a human."
    ),
)


def _call(fn, *args, **kwargs) -> dict[str, Any]:
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - surface structured tool output, not a crash
        return {"ok": False, "error": type(exc).__name__, "detail": str(exc)}


@mcp.tool()
def begin_refund(
    entity: str,
    target: str,
    amount: float,
    idempotency_key: str | None = None,
) -> dict:
    """Persist a refund intent before any dispatch. Returns an operation token."""
    return _call(runtime.begin_refund, entity, target, amount, idempotency_key)


@mcp.tool()
def begin_notification(
    entity: str,
    target: str,
    idempotency_key: str | None = None,
) -> dict:
    """Persist an irreversible notification intent. Returns an operation token."""
    return _call(runtime.begin_notification, entity, target, idempotency_key)


@mcp.tool()
def execute_action(operation_token: str) -> dict:
    """Dispatch the operation once. Lost responses become UNKNOWN, never blind FAILED."""
    return _call(runtime.execute, operation_token)


@mcp.tool()
def get_action(operation_token: str) -> dict:
    """Return the operation, its attempts and verification receipts."""
    return _call(runtime.get, operation_token)


@mcp.tool()
def verify_action(operation_token: str) -> dict:
    """Non-mutating readback verification (does not create side effects)."""
    return _call(runtime.verify, operation_token)


@mcp.tool()
def retry_action(operation_token: str) -> dict:
    """Ask whether a retry is safe. Never dispatches by itself."""
    return _call(runtime.retry, operation_token)


@mcp.tool()
def recover_actions() -> dict:
    """Reclassify in-flight attempts after a restart (ABORTED vs UNKNOWN)."""
    return _call(runtime.recover)


@mcp.tool()
def resolve_action(operation_token: str, confirmed: bool, note: str) -> dict:
    """Human resolution for an escalated operation."""
    return _call(runtime.resolve, operation_token, confirmed, note)


@mcp.tool()
def authorize_conflict_dispatch(operation_token: str, note: str) -> dict:
    """Human authorization to dispatch an operation flagged as a conflict candidate."""
    return _call(runtime.authorize_conflict_dispatch, operation_token, note)


@mcp.tool()
def schedule_fault(tool: str, mode: str, times: int = 1) -> dict:
    """Demo-only fault injection: ok | timeout_before | timeout_after | crash_after."""
    return _call(runtime.schedule_fault, tool, mode, times)


@mcp.tool()
def demo_status() -> dict:
    """Operation counts and simulated side-effect counts."""
    return _call(runtime.status)


@mcp.tool()
def human_queue() -> dict:
    """Operations waiting for human review."""
    return _call(runtime.human_queue)


@mcp.tool()
def propose_safety_contract(tool: str, use_ai: bool = False) -> dict:
    """Draft an advisory safety contract. Local Ollama only when explicitly enabled.

    The draft is never active until a human approves it.
    """
    return _call(runtime.propose_contract, tool, use_ai)


@mcp.tool()
def approve_safety_contract(tool: str, approved_by: str) -> dict:
    """Human approval gate for a drafted safety contract."""
    return _call(runtime.approve_contract, tool, approved_by)


@mcp.tool()
def safety_contract_status(tool: str) -> dict:
    """Show whether a tool contract is active (approved) or still a draft."""
    return _call(runtime.contract_status, tool)


@mcp.tool()
def list_safety_contracts() -> dict:
    """List all drafted/approved safety contracts."""
    return _call(runtime.contracts)


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
