from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from reconcile.engine import ReconcileEngine
from reconcile.ledger import Ledger
from reconcile.models import (
    AdapterResult,
    Intent,
    OperationState,
    ReadbackResult,
    TimeoutAfterExecution,
)
from reconcile.simulated import PaymentAPI


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def ago(self, seconds: float) -> str:
        return (self.now - timedelta(seconds=seconds)).isoformat()

    def ahead(self, seconds: float) -> str:
        return (self.now + timedelta(seconds=seconds)).isoformat()


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def make_engine(tmp_path, clock):
    def _make(name: str = "closure.db") -> tuple[Ledger, ReconcileEngine]:
        ledger = Ledger(tmp_path / name)
        engine = ReconcileEngine(
            ledger,
            readback_max_age_seconds=30.0,
            readback_future_skew_seconds=5.0,
            now_fn=clock,
        )
        return ledger, engine

    return _make


def refund_intent(amount: float = 25.0) -> Intent:
    return Intent("refund_payment", "cust-ac6", "acct-ac6", amount)


class ScriptedReadbackAdapter:
    name = "refund_payment"
    has_readback = True

    def __init__(self, result: ReadbackResult) -> None:
        self.result = result
        self.execute_calls = 0
        self.effects = 0

    def execute(self, intent, idempotency_key):
        self.execute_calls += 1
        self.effects += 1
        raise TimeoutAfterExecution("response lost after effect")

    def readback(self, intent, idempotency_key):
        return self.result


def fresh_found_result(clock: FakeClock, **overrides) -> ReadbackResult:
    observed_at = overrides.pop("observed_at", clock.ago(0))
    version = overrides.pop("version", 1)
    data = {
        "entity": "cust-ac6",
        "target": "acct-ac6",
        "amount": 25.0,
        "observed_at": observed_at,
        "version": version,
    }
    data.update(overrides.pop("data", {}))
    return ReadbackResult(
        found=True,
        data=data,
        observed_at=observed_at,
        version=version,
    )


def queue_reasons(ledger: Ledger) -> list[str]:
    return [row["reason"] for row in ledger.list_queue()]


def test_fresh_readback_at_max_age_boundary_confirms(make_engine, clock):
    ledger, engine = make_engine()
    adapter = ScriptedReadbackAdapter(fresh_found_result(clock, observed_at=clock.ago(30)))
    begun = engine.begin(refund_intent(), "ac6-boundary-fresh")
    snap = engine.execute(begun.operation_id, adapter)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert adapter.execute_calls == 1
    assert adapter.effects == 1
    ledger.close()


def test_stale_readback_escalates_instead_of_confirming(make_engine, clock):
    ledger, engine = make_engine()
    adapter = ScriptedReadbackAdapter(fresh_found_result(clock, observed_at=clock.ago(31)))
    begun = engine.begin(refund_intent(), "ac6-stale")
    snap = engine.execute(begun.operation_id, adapter)
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert adapter.execute_calls == 1
    assert any("readback_stale" in reason for reason in queue_reasons(ledger))
    assert engine.prepare_retry(begun.operation_id, adapter).allowed is False
    ledger.close()


@pytest.mark.parametrize(
    ("result_factory", "expected_reason"),
    [
        (
            lambda clock: fresh_found_result(clock, observed_at=None, data={"observed_at": None}),
            "missing_observed_at",
        ),
        (
            lambda clock: fresh_found_result(clock, observed_at="not-a-time"),
            "invalid_observed_at",
        ),
        (
            lambda clock: fresh_found_result(clock, observed_at=clock.ahead(6)),
            "future_observed_at",
        ),
        (
            lambda clock: fresh_found_result(clock, version=None, data={"version": None}),
            "missing_version",
        ),
        (
            lambda clock: fresh_found_result(clock, version=0, data={"version": 0}),
            "invalid_version",
        ),
        (
            lambda clock: fresh_found_result(clock, version=2, data={"version": 1}),
            "readback_conflicting:version",
        ),
        (
            lambda clock: fresh_found_result(
                clock,
                data={"amount": None, "version": 1},
            ),
            "missing_semantic_fields",
        ),
    ],
)
def test_unverifiable_readback_escalates(make_engine, clock, result_factory, expected_reason):
    ledger, engine = make_engine(f"ac6-{expected_reason.replace(':', '-')}.db")
    result = result_factory(clock)
    # None pollution from parametrize means an explicitly missing field.
    if result.observed_at is None:
        result.data.pop("observed_at", None)
    if result.version is None and "version" in result.data and result.data["version"] is None:
        result.data.pop("version", None)
    adapter = ScriptedReadbackAdapter(result)
    begun = engine.begin(refund_intent(), f"ac6-{expected_reason.replace(':', '-')}")
    snap = engine.execute(begun.operation_id, adapter)
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert adapter.execute_calls == 1
    assert any(expected_reason in reason for reason in queue_reasons(ledger))
    ledger.close()


def test_stale_not_found_readback_does_not_permit_retry(make_engine, clock):
    ledger, engine = make_engine()
    observed_at = clock.ago(31)
    adapter = ScriptedReadbackAdapter(
        ReadbackResult(found=False, data={"observed_at": observed_at}, observed_at=observed_at)
    )
    begun = engine.begin(refund_intent(), "ac6-stale-not-found")
    snap = engine.execute(begun.operation_id, adapter)
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert snap["attempts"][0]["state"] == "UNKNOWN"
    assert engine.prepare_retry(begun.operation_id, adapter).allowed is False
    assert adapter.execute_calls == 1
    ledger.close()


class NotFoundThenSuccessAdapter:
    name = "refund_payment"
    has_readback = True

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.execute_calls = 0
        self.effects = 0

    def execute(self, intent, idempotency_key):
        self.execute_calls += 1
        if self.execute_calls == 1:
            raise TimeoutAfterExecution("lost before effect in this scripted case")
        self.effects += 1
        return AdapterResult(
            success=True,
            effect_id="ok-1",
            data={"entity": intent.entity, "target": intent.target, "amount": intent.amount},
        )

    def readback(self, intent, idempotency_key):
        observed_at = self.clock.ago(0)
        return ReadbackResult(
            found=False,
            data={"observed_at": observed_at},
            observed_at=observed_at,
        )


def test_fresh_not_found_readback_allows_safe_retry(make_engine, clock):
    ledger, engine = make_engine()
    adapter = NotFoundThenSuccessAdapter(clock)
    begun = engine.begin(refund_intent(), "ac6-fresh-not-found")
    snap = engine.execute(begun.operation_id, adapter)
    assert snap["operation"]["state"] == OperationState.OPEN.value
    assert snap["attempts"][0]["state"] == "FAILED"
    assert engine.prepare_retry(begun.operation_id, adapter).allowed is True
    snap = engine.execute(begun.operation_id, adapter)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert adapter.effects == 1
    assert adapter.execute_calls == 2
    ledger.close()


def test_payment_native_replay_returns_same_effect(clock):
    api = PaymentAPI(now_fn=clock)
    intent = refund_intent()
    first = api.execute(intent, "replay-key")
    replay = api.execute(intent, "replay-key")
    assert replay.effect_id == first.effect_id
    assert len(api.records) == 1
    other = api.execute(intent, "different-key")
    assert other.effect_id != first.effect_id
    assert len(api.records) == 2


def test_provider_idempotency_replay_expires_at_ttl_boundary(clock):
    api = PaymentAPI(idempotency_ttl_seconds=60.0, now_fn=clock)
    intent = refund_intent()
    first = api.execute(intent, "provider-key")
    clock.now += timedelta(seconds=59)
    replay = api.execute(intent, "provider-key")
    assert replay.effect_id == first.effect_id
    assert len(api.records) == 1

    clock.now += timedelta(seconds=1)  # exactly at expiry: replay is no longer valid
    second = api.execute(intent, "provider-key")
    assert second.effect_id != first.effect_id
    assert len(api.records) == 2


def test_expire_idempotency_key_fault_preserves_authoritative_readback(clock):
    api = PaymentAPI(faults=["timeout_after"], now_fn=clock)
    intent = refund_intent()
    with pytest.raises(TimeoutAfterExecution):
        api.execute(intent, "fault-key")
    assert api.expire_idempotency_key("fault-key") is True
    result = api.readback(intent, "fault-key")
    assert result is not None
    assert result.found is True
    assert result.version == 1


class ExpiringReadbackPaymentAPI(PaymentAPI):
    def __init__(self, clock: FakeClock, advance_seconds: float, **kwargs) -> None:
        super().__init__(now_fn=clock, **kwargs)
        self.clock = clock
        self.advance_seconds = advance_seconds

    def readback(self, intent, idempotency_key):
        self.clock.now += timedelta(seconds=self.advance_seconds)
        return super().readback(intent, idempotency_key)


def test_engine_confirms_by_readback_after_idempotency_key_expiry(make_engine, clock):
    ledger, engine = make_engine("ac12-confirms.db")
    api = ExpiringReadbackPaymentAPI(
        clock,
        advance_seconds=61,
        native_idempotency=True,
        idempotency_ttl_seconds=60.0,
        faults=["timeout_after"],
    )
    begun = engine.begin(refund_intent(), "ac12-confirms")
    snap = engine.execute(begun.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1
    assert api.calls == 1
    # A second engine.execute is a no-op for a confirmed operation: the expired
    # provider replay key is never used for a blind redispatch.
    snap = engine.execute(begun.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1
    assert api.calls == 1
    ledger.close()


class ExpiringUnavailableReadbackPaymentAPI(ExpiringReadbackPaymentAPI):
    def readback(self, intent, idempotency_key):
        self.clock.now += timedelta(seconds=self.advance_seconds)


def test_engine_escalates_when_readback_unavailable_after_key_expiry(make_engine, clock):
    ledger, engine = make_engine("ac12-escalates.db")
    api = ExpiringUnavailableReadbackPaymentAPI(
        clock,
        advance_seconds=61,
        native_idempotency=True,
        idempotency_ttl_seconds=60.0,
        faults=["timeout_after"],
    )
    begun = engine.begin(refund_intent(), "ac12-escalates")
    snap = engine.execute(begun.operation_id, api)
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert len(api.records) == 1
    assert api.calls == 1
    assert engine.prepare_retry(begun.operation_id, api).allowed is False
    assert api.calls == 1
    ledger.close()


def test_zero_ttl_key_still_confirms_via_readback_without_redispatch(make_engine, clock):
    ledger, engine = make_engine("ac12-zero-ttl.db")
    api = PaymentAPI(
        native_idempotency=True,
        idempotency_ttl_seconds=0.0,
        faults=["timeout_after"],
        now_fn=clock,
    )
    begun = engine.begin(refund_intent(), "ac12-zero-ttl")
    snap = engine.execute(begun.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1
    assert api.calls == 1
    ledger.close()


def test_conflict_candidate_cannot_dispatch_or_retry(make_engine, clock):
    ledger, engine = make_engine("ac14-blocked.db")
    engine.begin(refund_intent(25.0), "ac14-first")
    second = engine.begin(refund_intent(30.0), "ac14-second")
    assert second.conflict_candidate is True

    api = PaymentAPI(now_fn=clock)
    snap = engine.execute(second.operation_id, api)
    assert snap["operation"]["state"] == OperationState.OPEN.value
    assert snap["attempts"] == []
    assert api.calls == 0
    assert len(api.records) == 0

    decision = engine.prepare_retry(second.operation_id, api)
    assert decision.allowed is False
    assert decision.reason == "conflict_candidate_unresolved"
    assert api.calls == 0
    ledger.close()


def test_conflict_gate_blocks_runtime_execute_bypass(tmp_path):
    from reconcile.runtime import ReconcileRuntime

    runtime = ReconcileRuntime(tmp_path / "ac14-runtime.db")
    runtime.begin_refund("cust-ac6", "acct-ac6", 25.0, "ac14-runtime-first")
    second = runtime.begin_refund("cust-ac6", "acct-ac6", 30.0, "ac14-runtime-second")
    assert second["conflict_candidate"] is True

    snap = runtime.execute(second["operation_token"])
    assert snap["operation"]["state"] == OperationState.OPEN.value
    assert snap["attempts"] == []
    assert runtime.payment.calls == 0
    assert len(runtime.payment.records) == 0
    runtime.ledger.close()


def test_blank_conflict_authorization_rejected_and_dispatch_still_blocked(make_engine, clock):
    ledger, engine = make_engine("ac14-blank.db")
    engine.begin(refund_intent(25.0), "ac14-blank-first")
    second = engine.begin(refund_intent(30.0), "ac14-blank-second")
    api = PaymentAPI(now_fn=clock)

    with pytest.raises(ValueError):
        engine.authorize_conflict_dispatch(second.operation_id, "   ")
    snap = engine.execute(second.operation_id, api)
    assert snap["operation"]["state"] == OperationState.OPEN.value
    assert api.calls == 0
    ledger.close()


def test_human_authorization_allows_conflict_dispatch(make_engine, clock):
    ledger, engine = make_engine("ac14-authorize.db")
    engine.begin(refund_intent(25.0), "ac14-auth-first")
    second = engine.begin(refund_intent(30.0), "ac14-auth-second")
    api = PaymentAPI(now_fn=clock)

    authorized = engine.authorize_conflict_dispatch(
        second.operation_id, "operator verified this is a distinct refund"
    )
    assert authorized["operation"]["conflict_candidate"] == 0
    snap = engine.execute(second.operation_id, api)
    assert snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert len(api.records) == 1
    assert api.calls == 1
    ledger.close()


def test_conflict_gate_lifts_when_other_operation_resolves(make_engine, clock):
    ledger, engine = make_engine("ac14-lifts.db")
    first = engine.begin(refund_intent(25.0), "ac14-lift-first")
    second = engine.begin(refund_intent(30.0), "ac14-lift-second")
    api = PaymentAPI(now_fn=clock)

    first_snap = engine.execute(first.operation_id, api)
    assert first_snap["operation"]["state"] == OperationState.CONFIRMED.value

    second_snap = engine.execute(second.operation_id, api)
    assert second_snap["operation"]["state"] == OperationState.CONFIRMED.value
    assert second_snap["operation"]["conflict_candidate"] == 0
    assert len(api.records) == 2
    ledger.close()


def test_authorize_non_candidate_is_rejected(make_engine):
    ledger, engine = make_engine("ac14-non-candidate.db")
    begun = engine.begin(refund_intent(), "ac14-non-candidate")
    with pytest.raises(ValueError):
        engine.authorize_conflict_dispatch(begun.operation_id, "not needed")
    ledger.close()


class StaticSuccessAdapter:
    name = "refund_payment"
    has_readback = True

    def __init__(self, data) -> None:
        self.data = data
        self.calls = 0

    def execute(self, intent, idempotency_key):
        self.calls += 1
        return AdapterResult(success=True, effect_id="fx-1", data=self.data)

    def readback(self, intent, idempotency_key):
        return None


@pytest.mark.parametrize(
    ("label", "data", "args"),
    [
        ("empty", {}, None),
        ("none-data", None, None),
        ("missing-amount", {"entity": "cust-ac6", "target": "acct-ac6"}, None),
        (
            "wrong-currency",
            {"entity": "cust-ac6", "target": "acct-ac6", "amount": 25.0, "currency": "EUR"},
            {"currency": "USD"},
        ),
        (
            "wrong-idempotency-key",
            {"entity": "cust-ac6", "target": "acct-ac6", "amount": 25.0, "idempotency_key": "WRONG"},
            None,
        ),
        (
            "malformed-amount",
            {"entity": "cust-ac6", "target": "acct-ac6", "amount": "abc"},
            None,
        ),
    ],
)
def test_insufficient_success_payload_never_confirms(make_engine, label, data, args):
    ledger, engine = make_engine(f"semantic-{label}.db")
    adapter = StaticSuccessAdapter(data)
    intent = Intent("refund_payment", "cust-ac6", "acct-ac6", 25.0, args or {})
    begun = engine.begin(intent, f"semantic-{label}")
    snap = engine.execute(begun.operation_id, adapter)
    assert snap["operation"]["state"] == OperationState.ESCALATED.value
    assert adapter.calls == 1
    ledger.close()
