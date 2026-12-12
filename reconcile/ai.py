"""Minimal, advisory safety-contract proposal (P0-13).

The deterministic template is the default and works with no model. A local
Ollama endpoint can be used only when explicitly enabled. The model never
activates a contract or authorizes a retry: a human must approve it.
"""

from __future__ import annotations

import json
import os
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from .ledger import Ledger


class SafetyContract(BaseModel):
    tool: str
    capability_class: Literal["C1", "C2", "C3"]
    idempotency: Literal["native", "none"]
    readback: bool
    semantic_fields: list[str]
    retry_policy: Literal[
        "verify_before_retry", "never_on_ambiguity", "retry_after_definitive_failure"
    ]
    escalation_policy: Literal["on_mismatch_or_unreadable", "always_on_ambiguity", "never"]
    confidence: float = Field(ge=0.0, le=1.0)
    provenance: str = "template"
    rationale: str = ""


TEMPLATES: dict[str, SafetyContract] = {
    "refund_payment": SafetyContract(
        tool="refund_payment",
        capability_class="C2",
        idempotency="native",
        readback=True,
        semantic_fields=["entity", "target", "amount"],
        retry_policy="verify_before_retry",
        escalation_policy="on_mismatch_or_unreadable",
        confidence=0.9,
        provenance="template",
        rationale="Mutating payment with authoritative readback; verify ambiguity before retry.",
    ),
    "send_external_notification": SafetyContract(
        tool="send_external_notification",
        capability_class="C3",
        idempotency="none",
        readback=False,
        semantic_fields=["entity", "target"],
        retry_policy="never_on_ambiguity",
        escalation_policy="always_on_ambiguity",
        confidence=0.9,
        provenance="template",
        rationale="Irreversible with no readback; ambiguous outcomes require a human.",
    ),
}


def _template(tool: str) -> SafetyContract:
    if tool not in TEMPLATES:
        raise ValueError(f"no template for tool {tool!r}")
    return TEMPLATES[tool].model_copy(deep=True)


def _ollama_propose(tool: str, url: str, model: str) -> SafetyContract | None:
    prompt = (
        "Return ONLY JSON for a safety contract for the tool "
        f"'{tool}'. Fields: tool, capability_class (C1|C2|C3), idempotency "
        "(native|none), readback (bool), semantic_fields (list), retry_policy "
        "(verify_before_retry|never_on_ambiguity|retry_after_definitive_failure), "
        "escalation_policy (on_mismatch_or_unreadable|always_on_ambiguity|never), "
        "confidence (0..1), rationale (short)."
    )
    try:
        response = httpx.post(
            f"{url.rstrip('/')}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False, "format": "json"},
            timeout=20.0,
        )
        response.raise_for_status()
        payload = json.loads(response.json()["response"])
        payload["tool"] = tool
        payload["provenance"] = f"ollama:{model}"
        return SafetyContract.model_validate(payload)
    except (httpx.HTTPError, KeyError, ValueError, ValidationError):
        return None


def propose(
    ledger: Ledger,
    tool: str,
    use_ai: bool = False,
    url: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    template = _template(tool)
    provenance = "template"
    contract = template

    ai_enabled = os.environ.get("RECONCILE_AI_ENABLED") == "1"
    if use_ai and ai_enabled:
        url = url or os.environ.get("RECONCILE_OLLAMA_URL", "http://localhost:11434")
        model = model or os.environ.get("RECONCILE_OLLAMA_MODEL", "qwen2.5:7b")
        proposed = _ollama_propose(tool, url, model)
        if proposed is not None:
            contract = proposed
            provenance = f"ollama:{model}"
        else:
            provenance = "template_fallback"
    elif use_ai:
        provenance = "template_ai_disabled"

    draft = contract.model_dump()
    draft["provenance"] = provenance
    draft["active"] = False
    ledger.save_contract_draft(tool, draft, provenance)
    return {
        "draft": draft,
        "provenance": provenance,
        "requires_human_approval": True,
        "note": "Draft only. The deterministic core remains authoritative; a human must approve.",
    }


def approve(ledger: Ledger, tool: str, approved_by: str) -> dict[str, Any]:
    if not approved_by.strip():
        raise ValueError("approved_by is required")
    row = ledger.get_contract(tool)
    if row is None:
        raise KeyError(f"no draft contract for {tool!r}; propose one first")
    row = ledger.approve_contract(tool, approved_by.strip())
    contract = json.loads(row["draft_json"])
    contract["active"] = True
    return {
        "tool": tool,
        "active": True,
        "approved_by": row["approved_by"],
        "approved_at": row["approved_at"],
        "contract": contract,
    }


def status(ledger: Ledger, tool: str) -> dict[str, Any]:
    row = ledger.get_contract(tool)
    if row is None:
        return {"tool": tool, "active": False, "reason": "no contract drafted"}
    contract = json.loads(row["draft_json"])
    if not row["approved"]:
        return {
            "tool": tool,
            "active": False,
            "reason": "awaiting human approval",
            "draft": contract,
        }
    contract["active"] = True
    return {
        "tool": tool,
        "active": True,
        "approved_by": row["approved_by"],
        "approved_at": row["approved_at"],
        "contract": contract,
    }


def list_all(ledger: Ledger) -> dict[str, Any]:
    contracts = []
    for row in ledger.list_contracts():
        contract = json.loads(row["draft_json"])
        contract["active"] = bool(row["approved"])
        contracts.append(
            {
                "tool": row["tool"],
                "provenance": row["provenance"],
                "approved": bool(row["approved"]),
                "approved_by": row["approved_by"],
                "contract": contract,
            }
        )
    return {"contracts": contracts}
