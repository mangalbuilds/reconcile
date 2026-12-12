"""Shared demo runtime used by the MCP server and dashboard."""

from __future__ import annotations

from typing import Any

from . import ai
from .engine import ReconcileEngine
from .ledger import Ledger
from .models import Intent, OperationState
from .simulated import FaultMode, NotificationAPI, PaymentAPI


class ReconcileRuntime:
    def __init__(self, db_path: str = "reconcile.db") -> None:
        self.ledger = Ledger(db_path)
        self.engine = ReconcileEngine(self.ledger)
        self.payment = PaymentAPI()
        self.notification = NotificationAPI()

    @property
    def adapters(self) -> dict[str, Any]:
        return {
            "refund_payment": self.payment,
            "send_external_notification": self.notification,
        }

    def begin_refund(
        self, entity: str, target: str, amount: float, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        intent = Intent(
            tool="refund_payment", entity=entity, target=target, amount=float(amount)
        )
        return self._begin(intent, idempotency_key)

    def begin_notification(
        self, entity: str, target: str, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        intent = Intent(tool="send_external_notification", entity=entity, target=target)
        return self._begin(intent, idempotency_key)

    def _begin(self, intent: Intent, idempotency_key: str | None) -> dict[str, Any]:
        result = self.engine.begin(intent, idempotency_key)
        return {
            "operation_id": result.operation_id,
            "operation_token": result.token,
            "state": result.state.value,
            "conflict_candidate": result.conflict_candidate,
            "matching_open_operations": result.matching_open_operations,
        }

    def _operation_id(self, token: str) -> str:
        row = self.engine.resolve_token(token)
        return row["operation_id"]

    def execute(self, token: str) -> dict[str, Any]:
        operation_id = self._operation_id(token)
        row = self.ledger.get_operation(operation_id)
        adapter = self.adapters[row["tool"]]
        return self.engine.execute(operation_id, adapter)

    def get(self, token: str) -> dict[str, Any]:
        return self.engine.snapshot(self._operation_id(token))

    def verify(self, token: str) -> dict[str, Any]:
        operation_id = self._operation_id(token)
        row = self.ledger.get_operation(operation_id)
        return self.engine.verify(operation_id, self.adapters[row["tool"]])

    def retry(self, token: str) -> dict[str, Any]:
        operation_id = self._operation_id(token)
        row = self.ledger.get_operation(operation_id)
        decision = self.engine.prepare_retry(operation_id, self.adapters[row["tool"]])
        return {
            "allowed": decision.allowed,
            "reason": decision.reason,
            "operation_state": decision.operation_state.value,
        }

    def recover(self) -> dict[str, Any]:
        return {"recovered": self.engine.recover()}

    def resolve(self, token: str, confirmed: bool, note: str) -> dict[str, Any]:
        return self.engine.resolve_human(self._operation_id(token), confirmed, note)

    def resolve_operation(
        self, operation_id: str, confirmed: bool, note: str
    ) -> dict[str, Any]:
        return self.engine.resolve_human(operation_id, confirmed, note)

    def authorize_conflict_dispatch(self, token: str, note: str) -> dict[str, Any]:
        return self.engine.authorize_conflict_dispatch(self._operation_id(token), note)

    def schedule_fault(self, tool: str, mode: str, times: int = 1) -> dict[str, Any]:
        fault = FaultMode(mode)
        if tool == "refund_payment":
            self.payment.faults.schedule(fault, times)
        elif tool == "send_external_notification":
            self.notification.faults.schedule(fault, times)
        else:
            raise ValueError(f"unknown tool {tool!r}")
        return {"scheduled": mode, "tool": tool, "times": times}

    def human_queue(self) -> dict[str, Any]:
        return {"queue": [dict(row) for row in self.ledger.list_queue()]}

    def operations(self) -> dict[str, Any]:
        return {"operations": [dict(row) for row in self.ledger.list_operations()]}

    # ------------------------------------------------------------ AI contracts
    def propose_contract(self, tool: str, use_ai: bool = False) -> dict[str, Any]:
        return ai.propose(self.ledger, tool, use_ai=use_ai)

    def approve_contract(self, tool: str, approved_by: str) -> dict[str, Any]:
        return ai.approve(self.ledger, tool, approved_by)

    def contract_status(self, tool: str) -> dict[str, Any]:
        return ai.status(self.ledger, tool)

    def contracts(self) -> dict[str, Any]:
        return ai.list_all(self.ledger)

    # ---------------------------------------------------------------- demo mgmt
    def reset_services(self) -> dict[str, Any]:
        self.payment = PaymentAPI()
        self.notification = NotificationAPI()
        return {"reset": True}

    def status(self) -> dict[str, Any]:
        ops = self.ledger.list_operations()
        counts = {state.value: 0 for state in OperationState}
        for row in ops:
            counts[row["state"]] = counts.get(row["state"], 0) + 1
        return {
            "operations": counts,
            "refund_effects": len(self.payment.records),
            "notification_effects": len(self.notification.records),
            "open_human_queue": len(self.ledger.list_queue()),
        }
