"""Reproducible MCP demonstration against the stdio server.

Uses the official MCP Python SDK client with a temporary SQLite database and
simulated providers only. Run from the repository root:

    .venv/bin/python examples/mcp_demo.py
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

REPO = Path(__file__).resolve().parents[1]
DB = Path(tempfile.gettempdir()) / "reconcile_mcp_demo.db"


def _payload(result) -> dict:
    structured = getattr(result, "structuredContent", None)
    if structured:
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    text = ""
    for block in getattr(result, "content", []):
        text += getattr(block, "text", "")
    return json.loads(text) if text else {}


def _summary(data):
    if not isinstance(data, dict):
        return data
    out = {}
    if "operation" in data:
        op = data["operation"]
        out["operation"] = {
            "operation_id": op.get("operation_id"),
            "tool": op.get("tool"),
            "state": op.get("state"),
        }
    if "attempts" in data:
        out["attempts"] = [
            {"state": a.get("state"), "failure_reason": a.get("failure_reason")}
            for a in data["attempts"]
        ]
    if "verifications" in data:
        out["verifications"] = [
            {"source": v.get("source"), "found": v.get("found")}
            for v in data["verifications"]
        ]
    for key in (
        "operations",
        "refund_effects",
        "notification_effects",
        "open_human_queue",
        "allowed",
        "reason",
        "operation_state",
        "scheduled",
        "tool",
        "times",
    ):
        if key in data:
            out[key] = data[key]
    if "queue" in data:
        out["queue"] = [
            {"operation_id": q.get("operation_id"), "reason": q.get("reason")}
            for q in data["queue"]
        ]
    return out or data


async def main() -> None:
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(DB) + suffix)
        if candidate.exists():
            candidate.unlink()
    env = {**os.environ, "RECONCILE_DB": str(DB)}
    env.pop("RECONCILE_AI_ENABLED", None)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "reconcile.mcp_server"],
        env=env,
        cwd=str(REPO),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = await session.list_tools()
        print("TOOLS", json.dumps(sorted(t.name for t in tools.tools)))

        async def call(name, args=None):
            result = _payload(await session.call_tool(name, args or {}))
            print(f"CALL {name} args={json.dumps(args or {})}")
            print(f"RESP {name} -> {json.dumps(_summary(result), default=str)}")
            return result

        print("\n=== Lost response after a successful refund ===")
        await call("schedule_fault", {"tool": "refund_payment", "mode": "timeout_after", "times": 1})
        begun = await call(
            "begin_refund",
            {"entity": "cust-demo", "target": "acct-demo", "amount": 25.0, "idempotency_key": "mcp-lost-1"},
        )
        await call("execute_action", {"operation_token": begun["operation_token"]})
        await call("demo_status", {})

        print("\n=== Safe retry after timeout before execution ===")
        await call("schedule_fault", {"tool": "refund_payment", "mode": "timeout_before", "times": 1})
        begun = await call(
            "begin_refund",
            {"entity": "cust-demo2", "target": "acct-demo2", "amount": 40.0, "idempotency_key": "mcp-before-1"},
        )
        await call("execute_action", {"operation_token": begun["operation_token"]})
        await call("retry_action", {"operation_token": begun["operation_token"]})
        await call("execute_action", {"operation_token": begun["operation_token"]})
        await call("demo_status", {})

        print("\n=== Ambiguous notification -> human escalation ===")
        await call("schedule_fault", {"tool": "send_external_notification", "mode": "timeout_after", "times": 1})
        begun = await call(
            "begin_notification",
            {"entity": "msg-demo", "target": "chan-demo", "idempotency_key": "mcp-notif-1"},
        )
        await call("execute_action", {"operation_token": begun["operation_token"]})
        await call("retry_action", {"operation_token": begun["operation_token"]})
        await call("human_queue", {})
        await call(
            "resolve_action",
            {
                "operation_token": begun["operation_token"],
                "confirmed": True,
                "note": "operator verified via simulated provider log",
            },
        )
        await call("demo_status", {})
        print(f"\nTemp DB: {DB}")


if __name__ == "__main__":
    asyncio.run(main())
