from __future__ import annotations

import pytest

from reconcile.engine import ReconcileEngine
from reconcile.identity import IntentConflict
from reconcile.ledger import Ledger
from reconcile.models import (
    AdapterResult,
    AttemptState,
    Intent,
    OperationState,
    ProcessInterrupted,
)
from reconcile.simulated import NotificationAPI, PaymentAPI
from reconcile.states import IllegalTransition


@pytest.fixture()
def ledger(tmp_path):
    db = Ledger(tmp_path / "reconcile.db")
    yield db
    db.close()


@pytest.fixture()
def engine(ledger):
    return ReconcileEngine(ledger)


def refund_intent(amount: float = 25.0) -> Intent:
    return Intent(tool="refund_payment", entity="cust-1", target="acct-9", amount=amount)


def notification_intent() -> Intent:
    return Intent(tool="send_external_notification", entity="msg-1", target="chan-1")


def test_normal_success(engine):
    api = PaymentAPI()
    started = engine.begin(refund_intent(), "key-normal")
    snap = engine.execute(started.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1
    assert snap["attempts"][0]["state"] == AttemptState.SUCCEEDED.value


def test_lost_response_readback_confirms_without_duplicate(engine):
    api = PaymentAPI(faults=["timeout_after"])
    started = engine.begin(refund_intent(), "key-lost")
    snap = engine.execute(started.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1
    assert snap["verifications"][-1]["found"] == 1


def test_timeout_before_execution_allows_safe_retry(engine):
    api = PaymentAPI(faults=["timeout_before"])
    started = engine.begin(refund_intent(), "key-before")
    snap = engine.execute(started.operation_id, api)
    assert snap["operation"]["state"] == OperationState.OPEN.value
    assert snap["attempts"][0]["state"] == AttemptState.FAILED.value
    assert len(api.records) == 0

    decision = engine.prepare_retry(started.operation_id, api)
    assert decision.allowed is True

    snap = engine.execute(started.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1


def test_irreversible_lost_response_escalates_and_never_blind_retries(engine):
    api = NotificationAPI(faults=["timeout_after"])
    started = engine.begin(notification_intent(), "key-notify")
    snap = engine.execute(started.operation_id, api)
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert len(api.records) == 1
    assert api.calls == 1

    decision = engine.prepare_retry(started.operation_id, api)
    assert decision.allowed is False
    assert api.calls == 1


def test_conflicting_token_reuse_rejected(engine):
    engine.begin(refund_intent(25.0), "stable-key")
    with pytest.raises(IntentConflict):
        engine.begin(refund_intent(99.0), "stable-key")
    queue = engine.ledger.list_queue()
    assert any(row["reason"] == "conflicting_token_reuse" for row in queue)


def test_legitimate_identical_repeats_are_not_blocked(engine):
    api = PaymentAPI()
    first = engine.begin(refund_intent(), "repeat-1")
    second = engine.begin(refund_intent(), "repeat-2")
    assert first.operation_id != second.operation_id
    engine.execute(first.operation_id, api)
    engine.execute(second.operation_id, api)
    assert len(api.records) == 2


def test_crash_after_commit_recovers_unknown_then_readback_confirms(engine):
    api = PaymentAPI(faults=["crash_after"])
    started = engine.begin(refund_intent(), "key-crash")
    with pytest.raises(ProcessInterrupted):
        engine.execute(started.operation_id, api)

    last = engine.ledger.latest_attempt(started.operation_id)
    assert last["state"] == AttemptState.DISPATCHED.value
    assert last["dispatch_marker"] == 1

    recovered = engine.recover()
    assert recovered[0]["state"] == AttemptState.UNKNOWN.value

    snap = engine.verify(started.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1


def test_restart_without_send_marker_recovers_aborted_and_retryable(tmp_path):
    db_path = tmp_path / "restart.db"
    first_ledger = Ledger(db_path)
    first_engine = ReconcileEngine(first_ledger)
    started = first_engine.begin(refund_intent(), "key-restart")
    attempt_id = first_ledger.create_attempt(started.operation_id)
    first_ledger.set_attempt_state(attempt_id, AttemptState.ATTEMPTING)
    first_ledger.close()

    second_ledger = Ledger(db_path)
    second_engine = ReconcileEngine(second_ledger)
    recovered = second_engine.recover()
    assert recovered[0]["state"] == AttemptState.ABORTED.value

    api = PaymentAPI()
    decision = second_engine.prepare_retry(started.operation_id, api)
    assert decision.allowed is True
    snap = second_engine.execute(started.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    second_ledger.close()


def test_operation_identity_is_stable_across_restart(tmp_path):
    db_path = tmp_path / "identity.db"
    ledger_one = Ledger(db_path)
    engine_one = ReconcileEngine(ledger_one)
    first = engine_one.begin(refund_intent(), "persistent-key")
    ledger_one.close()

    ledger_two = Ledger(db_path)
    engine_two = ReconcileEngine(ledger_two)
    again = engine_two.begin(refund_intent(), "persistent-key")
    assert again.operation_id == first.operation_id
    assert again.token == first.token
    ledger_two.close()


def test_readback_is_non_mutating(engine):
    api = PaymentAPI()
    started = engine.begin(refund_intent(), "key-readback")
    engine.execute(started.operation_id, api)
    assert len(api.records) == 1
    engine.verify(started.operation_id, api)
    engine.verify(started.operation_id, api)
    assert len(api.records) == 1


class MismatchAdapter:
    name = "refund_payment"
    has_readback = True

    def execute(self, intent, idempotency_key):
        return AdapterResult(
            success=True,
            effect_id="bad-1",
            data={"entity": intent.entity, "target": intent.target, "amount": 999.0},
        )

    def readback(self, intent, idempotency_key):
        return None


def test_semantic_mismatch_is_never_confirmed(engine):
    started = engine.begin(refund_intent(25.0), "key-mismatch")
    snap = engine.execute(started.operation_id, MismatchAdapter())
    assert snap["operation"]["state"] == OperationState.ESCALATED.value


def test_escalated_can_only_be_resolved_by_human(engine):
    api = NotificationAPI(faults=["timeout_after"])
    started = engine.begin(notification_intent(), "key-human")
    engine.execute(started.operation_id, api)
    with pytest.raises(IllegalTransition):
        engine.ledger.set_operation_state(started.operation_id, OperationState.OPEN)
    snap = engine.resolve_human(started.operation_id, confirmed=True, note="checked by operator")
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    resolved = engine.ledger.list_queue(resolved=True)
    assert any(
        row["operation_id"] == started.operation_id and row["resolved"] == 1
        for row in resolved
    )


def test_lost_response_without_native_idempotency_still_no_duplicate(engine):
    api = PaymentAPI(native_idempotency=False, faults=["timeout_after"])
    started = engine.begin(refund_intent(12.0), "key-no-native")
    snap = engine.execute(started.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1


class MismatchedReadbackAdapter:
    name = "refund_payment"
    has_readback = True

    def execute(self, intent, idempotency_key):
        from reconcile.models import TimeoutAfterExecution

        raise TimeoutAfterExecution("lost response")

    def readback(self, intent, idempotency_key):
        from reconcile.models import ReadbackResult

        return ReadbackResult(
            found=True,
            data={"entity": intent.entity, "target": intent.target, "amount": 1.0},
        )


def test_unknown_readback_mismatch_escalates_instead_of_confirming(engine):
    started = engine.begin(refund_intent(25.0), "key-bad-readback")
    snap = engine.execute(started.operation_id, MismatchedReadbackAdapter())
    assert snap["operation"]["state"] == OperationState.ESCALATED.value


class UnavailableReadbackAdapter:
    name = "refund_payment"
    has_readback = True

    def execute(self, intent, idempotency_key):
        from reconcile.models import TimeoutAfterExecution

        raise TimeoutAfterExecution("lost response")

    def readback(self, intent, idempotency_key):
        return None


class RaisingReadbackAdapter(UnavailableReadbackAdapter):
    def readback(self, intent, idempotency_key):
        raise RuntimeError("readback endpoint down")


def test_unavailable_readback_escalates_and_does_not_retry(engine):
    started = engine.begin(refund_intent(25.0), "key-unavailable")
    snap = engine.execute(started.operation_id, UnavailableReadbackAdapter())
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert snap["attempts"][0]["state"] == AttemptState.UNKNOWN.value
    decision = engine.prepare_retry(started.operation_id, UnavailableReadbackAdapter())
    assert decision.allowed is False


def test_raising_readback_is_treated_as_unavailable(engine):
    started = engine.begin(refund_intent(25.0), "key-readback-error")
    snap = engine.execute(started.operation_id, RaisingReadbackAdapter())
    assert snap["operation"]["state"] == OperationState.ESCALATED.value


def test_cross_operation_conflict_is_flagged_but_not_auto_classified(engine):
    first = engine.begin(refund_intent(25.0), "conflict-a")
    second = engine.begin(refund_intent(30.0), "conflict-b")
    assert first.operation_id != second.operation_id
    assert second.conflict_candidate is True
    assert first.operation_id in second.matching_open_operations
    queue = engine.ledger.list_queue()
    assert any(row["reason"] == "pre_dispatch_conflict_candidate" for row in queue)


def test_claims_are_exclusive_and_fenced(ledger):
    started = ReconcileEngine(ledger).begin(refund_intent(), "key-claim")
    fence = ledger.acquire_claim(started.operation_id, "worker-a")
    assert fence == 1
    assert ledger.acquire_claim(started.operation_id, "worker-b") is None
    ledger.release_claim(started.operation_id, "worker-a")
    assert ledger.acquire_claim(started.operation_id, "worker-b") == 2


def test_tampered_token_is_rejected(engine):
    started = engine.begin(refund_intent(), "key-tamper")
    tampered = started.token[:-1] + ("0" if started.token[-1] != "0" else "1")
    with pytest.raises(IntentConflict):
        engine.resolve_token(tampered)
