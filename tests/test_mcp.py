from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

REPO_ROOT = Path(__file__).resolve().parents[1]


def _payload(result) -> dict:
    structured = getattr(result, "structuredContent", None)
    if structured:
        # Some SDK versions wrap simple returns under a key.
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    text = ""
    for block in getattr(result, "content", []):
        text += getattr(block, "text", "")
    return json.loads(text) if text else {}


@pytest.mark.asyncio
async def test_mcp_stdio_end_to_end(tmp_path):
    env = {**os.environ, "RECONCILE_DB": str(tmp_path / "mcp.db")}
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "reconcile.mcp_server"],
        env=env,
        cwd=str(REPO_ROOT),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        tools = await session.list_tools()
        names = {tool.name for tool in tools.tools}
        assert "begin_refund" in names
        assert "execute_action" in names
        assert "verify_action" in names
        assert "retry_action" in names
        assert "propose_safety_contract" in names
        assert "approve_safety_contract" in names

        begun = _payload(
            await session.call_tool(
                "begin_refund",
                {
                    "entity": "cust-1",
                    "target": "acct-9",
                    "amount": 25.0,
                    "idempotency_key": "mcp-key-1",
                },
            )
        )
        assert begun["state"] == "OPEN"
        token = begun["operation_token"]

        executed = _payload(
            await session.call_tool("execute_action", {"operation_token": token})
        )
        assert executed["operation"]["state"] == "CONFIRMED"

        status = _payload(await session.call_tool("demo_status", {}))
        assert status["refund_effects"] == 1

        draft = _payload(
            await session.call_tool(
                "propose_safety_contract", {"tool": "refund_payment"}
            )
        )
        assert draft["draft"]["active"] is False
        assert draft["requires_human_approval"] is True

        approved = _payload(
            await session.call_tool(
                "approve_safety_contract",
                {"tool": "refund_payment", "approved_by": "operator-1"},
            )
        )
        assert approved["active"] is True
