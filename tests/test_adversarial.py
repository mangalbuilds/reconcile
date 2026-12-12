from __future__ import annotations

import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

HELPERS = Path(__file__).resolve().parent / "helpers"
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HELPERS))

from durable_payment import DurablePaymentAPI

from reconcile import ai
from reconcile.engine import ClaimBusy, ReconcileEngine
from reconcile.identity import IntentConflict
from reconcile.ledger import Ledger
from reconcile.models import (
    AttemptState,
    Intent,
    OperationState,
    TimeoutAfterExecution,
)
from reconcile.simulated import NotificationAPI, PaymentAPI


def refund_intent(amount: float = 25.0) -> Intent:
    return Intent("refund_payment", "cust-adv", "acct-adv", amount)


def notification_intent() -> Intent:
    return Intent("send_external_notification", "msg-adv", "chan-adv")


@pytest.fixture()
def ledger(tmp_path):
    db = Ledger(tmp_path / "adv.db")
    yield db
    db.close()


@pytest.fixture()
def engine(ledger):
    return ReconcileEngine(ledger)


# --------------------------------------------------------------- concurrency
def test_concurrent_duplicate_requests_single_effect(tmp_path):
    path = tmp_path / "concurrent.db"
    ledger_a = Ledger(path)
    ledger_b = Ledger(path)
    engine_a = ReconcileEngine(ledger_a, owner="worker-a")
    engine_b = ReconcileEngine(ledger_b, owner="worker-b")
    begun = engine_a.begin(refund_intent(), "concurrent-key")
    api = PaymentAPI()
    barrier = threading.Barrier(2)

    def run(engine: ReconcileEngine):
        barrier.wait()
        try:
            return engine.execute(begun.operation_id, api)
        except ClaimBusy:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in [pool.submit(run, engine_a), pool.submit(run, engine_b)]]

    assert len(api.records) == 1
    op = engine_a.ledger.get_operation(begun.operation_id)
    assert op["state"] == OperationState.CONFIRMED.value
    assert any(r is not None for r in results)
    ledger_a.close()
    ledger_b.close()


# --------------------------------------------------------------- token replay
def test_same_token_with_modified_payload_is_rejected(engine):
    engine.begin(refund_intent(25.0), "same-token")
    with pytest.raises(IntentConflict):
        engine.begin(refund_intent(26.0), "same-token")


def test_forged_token_signature_is_rejected(engine):
    begun = engine.begin(refund_intent(), "forged")
    tampered = begun.token[:-1] + ("0" if begun.token[-1] != "0" else "1")
    with pytest.raises(IntentConflict):
        engine.resolve_token(tampered)


# -------------------------------------------------------------- crash recovery
def test_crash_before_dispatch_recovers_aborted_and_retryable(engine):
    begun = engine.begin(refund_intent(), "crash-before")
    attempt_id = engine.ledger.create_attempt(begun.operation_id)
    engine.ledger.set_attempt_state(attempt_id, AttemptState.ATTEMPTING)

    recovered = engine.recover()
    assert recovered[0]["state"] == AttemptState.ABORTED.value
    decision = engine.prepare_retry(begun.operation_id, PaymentAPI())
    assert decision.allowed is True

    api = PaymentAPI()
    snap = engine.execute(begun.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1


def test_subprocess_sigkill_after_effect_then_restart_recovers(tmp_path):
    ledger_path = tmp_path / "killed.db"
    effects_path = tmp_path / "effects.db"
    worker = HELPERS / "crash_worker.py"
    proc = subprocess.run(
        [sys.executable, str(worker), str(ledger_path), str(effects_path)],
        check=False,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode != 0, f"worker should be killed; stderr={proc.stderr}"
    assert proc.returncode in (-signal.SIGKILL, 137), proc.returncode

    effects = DurablePaymentAPI(effects_path)
    assert effects.effect_count() == 1

    ledger = Ledger(ledger_path)
    engine = ReconcileEngine(ledger)
    recovered = engine.recover()
    assert len(recovered) == 1
    assert recovered[0]["state"] == AttemptState.UNKNOWN.value

    snap = engine.verify(recovered[0]["operation_id"], effects)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert effects.effect_count() == 1
    ledger.close()


def test_database_persistence_across_restart(tmp_path):
    path = tmp_path / "persist.db"
    first = Ledger(path)
    first_engine = ReconcileEngine(first)
    begun = first_engine.begin(refund_intent(), "persist-key")
    attempt = first.create_attempt(begun.operation_id)
    first.set_attempt_state(attempt, AttemptState.ATTEMPTING)
    first.record_verification(begun.operation_id, attempt, "manual", False, {"why": "test"})
    first.close()

    second = Ledger(path)
    op = second.get_operation(begun.operation_id)
    assert op is not None
    assert op["state"] == OperationState.OPEN.value
    attempts = second.list_attempts(begun.operation_id)
    assert attempts[0]["state"] == AttemptState.ATTEMPTING.value
    assert len(second.list_verifications(begun.operation_id)) == 1
    second.close()


# --------------------------------------------------------------- readback edge
class UnavailableReadback:
    name = "refund_payment"
    has_readback = True

    def execute(self, intent, idempotency_key):
        raise TimeoutAfterExecution("lost response")

    def readback(self, intent, idempotency_key):
        return None


class RaisingReadback(UnavailableReadback):
    def readback(self, intent, idempotency_key):
        raise RuntimeError("readback service down")


def test_failed_or_unavailable_readback_escalates(engine):
    begun = engine.begin(refund_intent(), "readback-adv")
    snap = engine.execute(begun.operation_id, UnavailableReadback())
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert engine.prepare_retry(begun.operation_id, UnavailableReadback()).allowed is False


def test_raising_readback_escalates(engine):
    begun = engine.begin(refund_intent(), "readback-raise")
    snap = engine.execute(begun.operation_id, RaisingReadback())
    assert snap["operation"]["state"] == OperationState.ESCALATED.value


# ------------------------------------------------------------- unsafe retries
def test_unsafe_retry_never_triggers_a_second_effect(engine):
    api = NotificationAPI(faults=["timeout_after"])
    begun = engine.begin(notification_intent(), "unsafe-retry")
    engine.execute(begun.operation_id, api)
    assert len(api.records) == 1

    snap = engine.execute(begun.operation_id, api)
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert len(api.records) == 1
    assert api.calls == 1
    assert engine.prepare_retry(begun.operation_id, api).allowed is False


# ------------------------------------------------------- invalid human actions
def test_resolution_of_non_escalated_operation_is_rejected(engine):
    begun = engine.begin(refund_intent(), "not-escalated")
    with pytest.raises(ValueError):
        engine.resolve_human(begun.operation_id, True, "too early")


def test_invalid_contract_approval_is_rejected(ledger):
    with pytest.raises(KeyError):
        ai.approve(ledger, "refund_payment", "operator")  # no draft yet
    ai.propose(ledger, "refund_payment")
    with pytest.raises(ValueError):
        ai.approve(ledger, "refund_payment", "   ")
    with pytest.raises(KeyError):
        ai.approve(ledger, "unknown_tool", "operator")


# ------------------------------------------------------ repeated / out-of-order
def test_repeated_and_out_of_order_requests_are_safe(engine):
    api = PaymentAPI()
    begun = engine.begin(refund_intent(), "repeat-safe")
    first = engine.execute(begun.operation_id, api)
    second = engine.execute(begun.operation_id, api)
    assert first["operation"]["state"] == OperationState.CONFIRMED.value
    assert second["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1

    again = engine.begin(refund_intent(), "repeat-safe")
    assert again.operation_id == begun.operation_id

    with pytest.raises(ValueError):
        engine.resolve_human(begun.operation_id, True, "late resolution")
    with pytest.raises(KeyError):
        engine.snapshot("op-doesnotexist")
    with pytest.raises(KeyError):
        engine.resolve_token("unknown-key:deadbeef")
