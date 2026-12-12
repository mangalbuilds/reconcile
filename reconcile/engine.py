"""Deterministic safety engine: intent persistence, dispatch policy, readback,
escalation and crash recovery. Works with the AI layer disabled.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from .identity import IntentConflict, make_token, parse_token, verify_token
from .ledger import Ledger
from .models import (
    AdapterResult,
    AttemptState,
    BeginResult,
    Intent,
    OperationState,
    ProcessInterrupted,
    ReadbackResult,
    RetryDecision,
    TimeoutAfterExecution,
    TimeoutBeforeExecution,
)


@runtime_checkable
class Adapter(Protocol):
    name: str
    has_readback: bool

    def execute(self, intent: Intent, idempotency_key: str) -> AdapterResult: ...

    def readback(self, intent: Intent, idempotency_key: str) -> ReadbackResult | None: ...


class ClaimBusy(RuntimeError):
    """Another worker holds the operation claim."""


def _parse_timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        parsed = datetime.fromisoformat(value.strip())
    else:
        raise ValueError("missing_timestamp")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _row_to_intent(row: Any) -> Intent:
    data = json.loads(row["canonical_intent"])
    return Intent(
        tool=data["tool"],
        entity=data["entity"],
        target=data["target"],
        amount=data.get("amount"),
        args=data.get("args", {}),
    )


class ReconcileEngine:
    def __init__(
        self,
        ledger: Ledger,
        owner: str | None = None,
        *,
        readback_max_age_seconds: float = 30.0,
        readback_future_skew_seconds: float = 5.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.ledger = ledger
        self.secret = ledger.get_or_create_secret()
        self.owner = owner or f"engine-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.readback_max_age_seconds = float(readback_max_age_seconds)
        self.readback_future_skew_seconds = float(readback_future_skew_seconds)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

    # ------------------------------------------------------------------ begin
    def begin(self, intent: Intent, client_key: str | None = None) -> BeginResult:
        """Persist intent before any dispatch. Idempotent per stable client key."""
        intent.validate()
        canonical = intent.canonical_json()
        if client_key is None:
            client_key = uuid.uuid4().hex
        token = make_token(self.secret, client_key, canonical)

        existing = self.ledger.get_operation_by_client_key(client_key)
        if existing is not None:
            if existing["intent_hash"] != intent.intent_hash():
                self.ledger.add_queue(existing["operation_id"], "conflicting_token_reuse")
                raise IntentConflict(
                    "this client key was already used with a different payload"
                )
            verify_token(self.secret, existing["token"], canonical)
            return BeginResult(
                operation_id=existing["operation_id"],
                token=existing["token"],
                state=OperationState(existing["state"]),
            )

        open_ops = self.ledger.list_open_in_scope(intent.tool, intent.entity, intent.target)
        conflicting = [row for row in open_ops if row["intent_hash"] != intent.intent_hash()]

        operation_id = f"op-{uuid.uuid4().hex[:12]}"
        self.ledger.create_operation(
            operation_id=operation_id,
            client_key=client_key,
            token=token,
            intent=intent,
            conflict_candidate=bool(conflicting),
            note="pre_dispatch_conflict_candidate" if conflicting else None,
        )
        if conflicting:
            self.ledger.add_queue(operation_id, "pre_dispatch_conflict_candidate")
        return BeginResult(
            operation_id=operation_id,
            token=token,
            state=OperationState.OPEN,
            conflict_candidate=bool(conflicting),
            matching_open_operations=[row["operation_id"] for row in conflicting],
        )

    def resolve_token(self, token: str) -> Any:
        """Resolve a signed operation token to a ledger row, rejecting tampering."""
        client_key, _ = parse_token(token)
        row = self.ledger.get_operation_by_client_key(client_key)
        if row is None:
            raise KeyError("unknown operation token")
        verify_token(self.secret, token, row["canonical_intent"])
        if row["token"] != token:
            raise IntentConflict("operation token does not match the stored operation")
        return row

    def _unresolved_conflicts(self, op: Any) -> list[Any]:
        rows = self.ledger.list_unresolved_in_scope(op["tool"], op["entity"], op["target"])
        return [
            row
            for row in rows
            if row["operation_id"] != op["operation_id"]
            and row["intent_hash"] != op["intent_hash"]
        ]

    def _conflict_gate_blocks(self, op: Any) -> bool:
        if not int(op["conflict_candidate"]):
            return False
        return bool(self._unresolved_conflicts(op))

    def authorize_conflict_dispatch(self, operation_id: str, note: str) -> dict[str, Any]:
        """Human authorization to dispatch despite an unresolved conflict candidate."""
        if not note or not note.strip():
            raise ValueError("authorization note is required")
        op = self._get(operation_id)
        if not int(op["conflict_candidate"]):
            raise ValueError("operation has no conflict candidate to authorize")
        if OperationState(op["state"]) is not OperationState.OPEN:
            raise ValueError("only open conflict candidates can be authorized")
        self.ledger.clear_conflict_candidate(operation_id, note.strip())
        return self.snapshot(operation_id)

    # ---------------------------------------------------------------- execute
    def execute(self, operation_id: str, adapter: Adapter) -> dict[str, Any]:
        op = self._get(operation_id)
        if OperationState(op["state"]) is not OperationState.OPEN:
            return self.snapshot(operation_id)

        if self._conflict_gate_blocks(op):
            return self.snapshot(operation_id)
        if int(op["conflict_candidate"]):
            self.ledger.clear_conflict_candidate(
                operation_id, "conflicting operations resolved"
            )
            op = self._get(operation_id)

        if not self._prior_attempt_allows_dispatch(operation_id, adapter):
            return self.snapshot(operation_id)

        fence = self.ledger.acquire_claim(operation_id, self.owner)
        if fence is None:
            raise ClaimBusy(f"operation {operation_id} is claimed by another worker")

        try:
            op = self._get(operation_id)
            intent = _row_to_intent(op)
            attempt_id = self.ledger.create_attempt(operation_id)
            self.ledger.set_attempt_state(attempt_id, AttemptState.ATTEMPTING)
            # Persist the send marker before the network call: a crash from here
            # on means "may have been sent" and must be verified, never blindly retried.
            self.ledger.mark_dispatched(attempt_id)

            try:
                result = adapter.execute(intent, op["token"])
            except TimeoutBeforeExecution:
                self.ledger.set_attempt_state(
                    attempt_id, AttemptState.FAILED, reason="timeout_before_execution"
                )
            except TimeoutAfterExecution:
                self.ledger.set_attempt_state(
                    attempt_id, AttemptState.UNKNOWN, reason="lost_response"
                )
                self._verify_unknown(operation_id, attempt_id, adapter)
            except ProcessInterrupted:
                # Leave the attempt DISPATCHED; recover() must classify it.
                raise
            except Exception as exc:  # noqa: BLE001 - unknown adapter error is ambiguous
                self.ledger.set_attempt_state(
                    attempt_id,
                    AttemptState.UNKNOWN,
                    reason=f"adapter_error:{type(exc).__name__}",
                )
                self._verify_unknown(operation_id, attempt_id, adapter)
            else:
                matched, reason = self._semantic_match(intent, result.data, op["token"])
                self.ledger.set_attempt_state(
                    attempt_id,
                    AttemptState.SUCCEEDED,
                    reason=None if matched else f"semantic_mismatch:{reason}",
                    result=result.data,
                )
                if matched:
                    self.ledger.set_operation_state(
                        operation_id, OperationState.CONFIRMED, note="dispatch_success"
                    )
                else:
                    self.escalate(operation_id, f"semantic_mismatch:{reason}")
        finally:
            self.ledger.release_claim(operation_id, self.owner)

        return self.snapshot(operation_id)

    def _prior_attempt_allows_dispatch(self, operation_id: str, adapter: Adapter) -> bool:
        last = self.ledger.latest_attempt(operation_id)
        if last is None:
            return True
        state = AttemptState(last["state"])

        if state in (AttemptState.ATTEMPTING, AttemptState.DISPATCHED):
            # A stale in-flight attempt (e.g. after restart) must be classified first.
            self.ledger.recover_stale()
            last = self.ledger.latest_attempt(operation_id)
            if last is None:
                return True
            state = AttemptState(last["state"])

        if state is AttemptState.SUCCEEDED:
            return False
        if state is AttemptState.UNKNOWN:
            return self._prepare_unknown(operation_id, adapter)
        if state is AttemptState.FAILED:
            if self._definitive_no_effect(last):
                return True
            self.escalate(operation_id, "unsafe_prior_failure")
            return False
        return state is AttemptState.ABORTED

    def _prepare_unknown(self, operation_id: str, adapter: Adapter) -> bool:
        if not adapter.has_readback:
            self.escalate(operation_id, "unverifiable_ambiguous_outcome")
            return False
        self.verify(operation_id, adapter)
        op = self._get(operation_id)
        if OperationState(op["state"]) is not OperationState.OPEN:
            return False
        last = self.ledger.latest_attempt(operation_id)
        return bool(
            last is not None
            and AttemptState(last["state"]) is AttemptState.FAILED
            and last["failure_reason"] == "readback_not_found"
        )

    def _definitive_no_effect(self, attempt_row: Any) -> bool:
        if AttemptState(attempt_row["state"]) is AttemptState.ABORTED:
            return True
        if attempt_row["dispatch_marker"] == 0:
            return True
        return attempt_row["failure_reason"] in (
            "timeout_before_execution",
            "readback_not_found",
        )

    # ----------------------------------------------------------- verification
    def verify(self, operation_id: str, adapter: Adapter) -> dict[str, Any]:
        """Non-mutating readback. Never triggers an external mutation."""
        op = self._get(operation_id)
        if not adapter.has_readback:
            self.escalate(operation_id, "readback_unsupported")
            return self.snapshot(operation_id)

        last = self.ledger.latest_attempt(operation_id)
        if last is not None and AttemptState(last["state"]) in (
            AttemptState.ATTEMPTING,
            AttemptState.DISPATCHED,
        ):
            self.ledger.recover_stale()
            last = self.ledger.latest_attempt(operation_id)

        self._apply_readback(operation_id, op, last, adapter)
        return self.snapshot(operation_id)

    @staticmethod
    def _safe_readback(adapter: Adapter, intent: Intent, token: str) -> Any:
        try:
            return adapter.readback(intent, token)
        except Exception:  # noqa: BLE001 - a failed readback means "unavailable"
            return None

    def _evidence_freshness(
        self, result: Any, intent: Intent
    ) -> tuple[bool, str]:
        data = result.data if isinstance(result.data, dict) else {}

        timestamp_values: list[Any] = []
        for value in (
            getattr(result, "observed_at", None),
            data.get("observed_at"),
            data.get("fetched_at"),
        ):
            if value is not None and value != "":
                timestamp_values.append(value)
        if not timestamp_values:
            return False, "readback_unverifiable:missing_observed_at"

        try:
            observed_values = [_parse_timestamp(value) for value in timestamp_values]
        except (TypeError, ValueError):
            return False, "readback_unverifiable:invalid_observed_at"
        if len(set(observed_values)) > 1:
            return False, "readback_conflicting:timestamp"
        observed_at = observed_values[0]

        try:
            now = _parse_timestamp(self._now_fn())
        except (TypeError, ValueError):
            return False, "readback_unverifiable:invalid_engine_clock"
        age_seconds = (now - observed_at).total_seconds()
        if age_seconds < -self.readback_future_skew_seconds:
            return False, "readback_unverifiable:future_observed_at"
        if age_seconds > self.readback_max_age_seconds:
            return False, "readback_stale"

        if result.found:
            required = ["entity", "target"]
            if intent.amount is not None:
                required.append("amount")
            if any(field_name not in data or data[field_name] is None for field_name in required):
                return False, "readback_unverifiable:missing_semantic_fields"

            version_values: list[Any] = []
            for value in (
                getattr(result, "version", None),
                data.get("version"),
                data.get("evidence_version"),
            ):
                if value is not None:
                    version_values.append(value)
            if not version_values:
                return False, "readback_unverifiable:missing_version"
            try:
                versions = {self._coerce_version(value) for value in version_values}
            except (TypeError, ValueError):
                return False, "readback_unverifiable:invalid_version"
            if len(versions) > 1:
                return False, "readback_conflicting:version"
            if next(iter(versions)) < 1:
                return False, "readback_unverifiable:invalid_version"
        return True, "fresh"

    @staticmethod
    def _coerce_version(value: Any) -> int:
        if isinstance(value, bool):
            raise TypeError("bool is not a version")
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            return int(value.strip())
        raise ValueError("invalid version")

    def _apply_readback(
        self, operation_id: str, op: Any, attempt_row: Any, adapter: Adapter
    ) -> None:
        intent = _row_to_intent(op)
        result = self._safe_readback(adapter, intent, op["token"])
        found = bool(result is not None and result.found)
        evidence = dict(result.data) if result is not None and isinstance(result.data, dict) else {}
        if result is not None:
            if getattr(result, "observed_at", None) is not None:
                evidence.setdefault("observed_at", result.observed_at)
            if getattr(result, "version", None) is not None:
                evidence.setdefault("version", result.version)
        self.ledger.record_verification(
            operation_id,
            attempt_row["attempt_id"] if attempt_row is not None else None,
            adapter.name,
            found,
            evidence,
        )
        attempt_state = AttemptState(attempt_row["state"]) if attempt_row is not None else None

        if result is None:
            # No authoritative answer: never treat this as "did not happen".
            self.escalate(operation_id, "readback_unavailable")
            return

        if found:
            fresh, fresh_reason = self._evidence_freshness(result, intent)
            if not fresh:
                self.escalate(operation_id, fresh_reason)
                return
            matched, reason = self._semantic_match(intent, evidence, op["token"])
            if not matched:
                self.escalate(operation_id, f"readback_semantic_mismatch:{reason}")
                return
            if attempt_state is AttemptState.UNKNOWN:
                self.ledger.set_attempt_state(
                    attempt_row["attempt_id"],
                    AttemptState.SUCCEEDED,
                    reason="readback_confirmed",
                )
            if OperationState(op["state"]) is OperationState.OPEN:
                self.ledger.set_operation_state(
                    operation_id, OperationState.CONFIRMED, note="readback_confirmed"
                )
            return

        fresh, fresh_reason = self._evidence_freshness(result, intent)
        if not fresh:
            self.escalate(operation_id, fresh_reason)
            return
        if attempt_state is AttemptState.UNKNOWN:
            # Fresh authoritative readback says the effect is absent -> safe to retry.
            self.ledger.set_attempt_state(
                attempt_row["attempt_id"], AttemptState.FAILED, reason="readback_not_found"
            )

    def _verify_unknown(self, operation_id: str, attempt_id: str, adapter: Adapter) -> None:
        if not adapter.has_readback:
            self.escalate(operation_id, "unverifiable_ambiguous_outcome")
            return
        op = self._get(operation_id)
        attempt_row = self.ledger.get_attempt(attempt_id)
        self._apply_readback(operation_id, op, attempt_row, adapter)

    # ------------------------------------------------------------- retry gate
    def prepare_retry(self, operation_id: str, adapter: Adapter) -> RetryDecision:
        op = self._get(operation_id)
        state = OperationState(op["state"])
        if state is not OperationState.OPEN:
            return RetryDecision(False, "operation is terminal", state)
        if self._conflict_gate_blocks(op):
            return RetryDecision(False, "conflict_candidate_unresolved", state)
        last = self.ledger.latest_attempt(operation_id)
        if last is None:
            return RetryDecision(True, "never executed", state)
        attempt_state = AttemptState(last["state"])
        if attempt_state is AttemptState.ABORTED:
            return RetryDecision(True, "no_send_marker", state)
        if attempt_state is AttemptState.FAILED:
            if self._definitive_no_effect(last):
                return RetryDecision(
                    True, last["failure_reason"] or "definitive_no_effect", state
                )
            return RetryDecision(False, "unsafe_prior_failure", state)
        if attempt_state is AttemptState.UNKNOWN:
            if not adapter.has_readback:
                self.escalate(operation_id, "unverifiable_ambiguous_outcome")
                return RetryDecision(
                    False, "unverifiable_ambiguous_outcome", OperationState.ESCALATED
                )
            self.verify(operation_id, adapter)
            op = self._get(operation_id)
            state = OperationState(op["state"])
            last = self.ledger.latest_attempt(operation_id)
            if state is not OperationState.OPEN:
                return RetryDecision(False, f"resolved:{state.value}", state)
            if last is not None and AttemptState(last["state"]) is AttemptState.FAILED:
                return RetryDecision(True, "readback_not_found", state)
            return RetryDecision(False, "outcome_still_unknown", state)
        if attempt_state is AttemptState.SUCCEEDED:
            return RetryDecision(False, "already_succeeded", state)
        return RetryDecision(False, "in_flight", state)

    # --------------------------------------------------------------- recovery
    def recover(self) -> list[dict[str, str]]:
        return self.ledger.recover_stale()

    # ---------------------------------------------------------- human review
    def escalate(self, operation_id: str, reason: str) -> None:
        op = self._get(operation_id)
        state = OperationState(op["state"])
        if state is OperationState.OPEN:
            self.ledger.set_operation_state(
                operation_id, OperationState.ESCALATED, note=reason
            )
        self.ledger.add_queue(operation_id, reason)

    def resolve_human(self, operation_id: str, confirmed: bool, note: str) -> dict[str, Any]:
        op = self._get(operation_id)
        if OperationState(op["state"]) is not OperationState.ESCALATED:
            raise ValueError("only escalated operations can be resolved by a human")
        target = OperationState.CONFIRMED if confirmed else OperationState.FAILED
        self.ledger.set_operation_state(operation_id, target, note=note)
        self.ledger.resolve_queue(operation_id, note)
        return self.snapshot(operation_id)

    # --------------------------------------------------------------- helpers
    def _get(self, operation_id: str) -> Any:
        op = self.ledger.get_operation(operation_id)
        if op is None:
            raise KeyError(f"unknown operation {operation_id}")
        return op

    @staticmethod
    def _semantic_match(
        intent: Intent, data: Any, idempotency_key: str | None = None
    ) -> tuple[bool, str]:
        if not isinstance(data, dict):
            return False, "invalid_payload"
        required = ["entity", "target"]
        if intent.amount is not None:
            required.append("amount")
        for field_name in required:
            if field_name not in data or data[field_name] is None:
                return False, f"missing_{field_name}"
        if data["entity"] != intent.entity:
            return False, "entity mismatch"
        if data["target"] != intent.target:
            return False, "target mismatch"
        if intent.amount is None:
            if data.get("amount") is not None:
                return False, "unexpected amount"
        else:
            try:
                amount_ok = abs(float(data["amount"]) - float(intent.amount)) <= 1e-9
            except (TypeError, ValueError):
                return False, "amount mismatch"
            if not amount_ok:
                return False, "amount mismatch"
        expected_currency = intent.args.get("currency") if isinstance(intent.args, dict) else None
        if expected_currency is not None and "currency" in data and data["currency"] != expected_currency:
            return False, "currency mismatch"
        if idempotency_key is not None and "idempotency_key" in data and data["idempotency_key"] != idempotency_key:
            return False, "idempotency_key mismatch"
        return True, "ok"

    def snapshot(self, operation_id: str) -> dict[str, Any]:
        op = self._get(operation_id)
        return {
            "operation": dict(op),
            "attempts": [dict(row) for row in self.ledger.list_attempts(operation_id)],
            "verifications": [
                dict(row) for row in self.ledger.list_verifications(operation_id)
            ],
        }
