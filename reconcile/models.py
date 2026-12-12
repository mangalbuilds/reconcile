"""Domain models: intents, adapter results, enums."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class OperationState(str, Enum):
    OPEN = "OPEN"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    ESCALATED = "ESCALATED"


class AttemptState(str, Enum):
    CREATED = "CREATED"
    ATTEMPTING = "ATTEMPTING"
    DISPATCHED = "DISPATCHED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    ABORTED = "ABORTED"


TERMINAL_OPERATION_STATES = frozenset(
    {OperationState.CONFIRMED, OperationState.FAILED, OperationState.ESCALATED}
)


@dataclass(frozen=True)
class Intent:
    """A logical action the agent wants to perform.

    ``entity`` is the business object being acted on (e.g. customer/account),
    ``target`` the destination (e.g. destination account/channel) and ``amount``
    the money value where relevant. ``args`` holds tool-specific extras.
    """

    tool: str
    entity: str
    target: str
    amount: float | None = None
    args: dict[str, Any] = field(default_factory=dict)

    def canonical(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "entity": self.entity,
            "target": self.target,
            "amount": self.amount,
            "args": self.args,
        }

    def canonical_json(self) -> str:
        return json.dumps(
            self.canonical(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )

    def intent_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    def validate(self) -> None:
        if not self.tool or not self.entity or not self.target:
            raise ValueError("tool, entity and target are required")
        if self.amount is not None and self.amount < 0:
            raise ValueError("amount must be non-negative")


@dataclass
class AdapterResult:
    success: bool
    effect_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReadbackResult:
    found: bool
    data: dict[str, Any] = field(default_factory=dict)
    observed_at: str | None = None
    version: int | None = None


@dataclass
class BeginResult:
    operation_id: str
    token: str
    state: OperationState
    conflict_candidate: bool = False
    matching_open_operations: list[str] = field(default_factory=list)
    note: str | None = None


@dataclass
class RetryDecision:
    allowed: bool
    reason: str
    operation_state: OperationState


class AdapterError(Exception):
    """Base adapter failure."""


class TimeoutBeforeExecution(AdapterError):
    """Transport failed before the request could reach the external service."""


class TimeoutAfterExecution(AdapterError):
    """The request executed but the response was lost."""


class ProcessInterrupted(AdapterError):
    """Simulated crash after dispatch (state must be recovered)."""


class AdapterUnavailable(AdapterError):
    """External service cannot serve the request."""
