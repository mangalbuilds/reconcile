"""Fair A/B/C benchmark for Reconcile.

A — naive retry (no identity, no readback)
B — native idempotency-only, implemented correctly (stable key persisted before
    dispatch; no readback; irreversible tools are not retried on ambiguity)
C — Reconcile safety layer (intent ledger + readback + escalation)

All effects are simulated. Latency is harness wall-clock and labelled as such.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconcile.engine import ReconcileEngine
from reconcile.ledger import Ledger
from reconcile.models import (
    Intent,
    OperationState,
    ProcessInterrupted,
    TimeoutAfterExecution,
    TimeoutBeforeExecution,
)
from reconcile.simulated import NotificationAPI, PaymentAPI

TRIALS = 20
MAX_ATTEMPTS = 3

SCENARIOS = {
    "payment_lost_response": {
        "tool": "refund_payment",
        "intent": Intent("refund_payment", "cust-1", "acct-9", 25.0),
        "fault": "timeout_after",
    },
    "payment_timeout_before": {
        "tool": "refund_payment",
        "intent": Intent("refund_payment", "cust-2", "acct-8", 40.0),
        "fault": "timeout_before",
    },
    "payment_no_native_lost_response": {
        "tool": "refund_payment",
        "intent": Intent("refund_payment", "cust-6", "acct-4", 30.0),
        "fault": "timeout_after",
        "native_idempotency": False,
    },
    "notification_lost_response": {
        "tool": "send_external_notification",
        "intent": Intent("send_external_notification", "msg-1", "chan-1"),
        "fault": "timeout_after",
    },
    "payment_duplicate_request": {
        "tool": "refund_payment",
        "intent": Intent("refund_payment", "cust-3", "acct-7", 10.0),
        "fault": None,
    },
}


def _make_adapter(tool: str, faults: list[str] | None, native: bool):
    if tool == "refund_payment":
        return PaymentAPI(native_idempotency=native, faults=faults)
    return NotificationAPI(faults=faults)


def _summarise(effects: int, state: str, attempts: int, latency_ms: float) -> dict[str, Any]:
    return {
        "effects": effects,
        "duplicates": max(0, effects - 1),
        "confirmed": state == OperationState.CONFIRMED.value,
        "unresolved": state != OperationState.CONFIRMED.value,
        "escalated": state == OperationState.ESCALATED.value,
        "attempts": attempts,
        "retries": max(0, attempts - 1),
        "latency_ms": latency_ms,
    }


# ------------------------------------------------------------------------ A
def run_a(scenario: dict[str, Any], duplicate_call: bool = False) -> dict[str, Any]:
    tool = scenario["tool"]
    fault = scenario["fault"]
    faults = [fault] if fault else []
    adapter = _make_adapter(tool, faults, native=False)
    intent = scenario["intent"]
    start = time.perf_counter()
    confirmed = False
    attempts = 0
    calls = 2 if duplicate_call else 1
    for _ in range(calls):
        for _attempt in range(MAX_ATTEMPTS):
            attempts += 1
            try:
                adapter.execute(intent, uuid.uuid4().hex)
            except (TimeoutAfterExecution, TimeoutBeforeExecution, ProcessInterrupted):
                continue
            else:
                confirmed = True
                break
        if not confirmed:
            break
    latency_ms = (time.perf_counter() - start) * 1000
    state = OperationState.CONFIRMED.value if confirmed else OperationState.OPEN.value
    return _summarise(len(adapter.records), state, attempts, latency_ms)


# ------------------------------------------------------------------------ B
def run_b(scenario: dict[str, Any], duplicate_call: bool = False) -> dict[str, Any]:
    tool = scenario["tool"]
    fault = scenario["fault"]
    faults = [fault] if fault else []
    native = scenario.get("native_idempotency", True) if tool == "refund_payment" else False
    adapter = _make_adapter(tool, faults, native=native)
    intent = scenario["intent"]
    stable_key = f"bench-b-{uuid.uuid4().hex}"
    start = time.perf_counter()
    confirmed = False
    attempts = 0
    calls = 2 if duplicate_call else 1
    for _ in range(calls):
        for _attempt in range(MAX_ATTEMPTS):
            attempts += 1
            try:
                adapter.execute(intent, stable_key)
            except TimeoutBeforeExecution:
                continue
            except TimeoutAfterExecution:
                if not native:
                    break  # irreversible + no idempotency: never retry on ambiguity
                continue
            except ProcessInterrupted:
                break
            else:
                confirmed = True
                break
        if not confirmed:
            break
    latency_ms = (time.perf_counter() - start) * 1000
    state = OperationState.CONFIRMED.value if confirmed else OperationState.OPEN.value
    return _summarise(len(adapter.records), state, attempts, latency_ms)


# ------------------------------------------------------------------------ C
def run_c(scenario: dict[str, Any], duplicate_call: bool = False) -> dict[str, Any]:
    tool = scenario["tool"]
    fault = scenario["fault"]
    faults = [fault] if fault else []
    adapter = _make_adapter(tool, faults, native=False)
    intent = scenario["intent"]
    db = Ledger(":memory:")
    engine = ReconcileEngine(db)
    stable_key = f"bench-c-{uuid.uuid4().hex}"
    started = engine.begin(intent, stable_key)
    start = time.perf_counter()
    attempts = 0
    calls = 2 if duplicate_call else 1
    snapshot: dict[str, Any] = {}
    for _ in range(calls):
        for _attempt in range(MAX_ATTEMPTS):
            attempts += 1
            try:
                snapshot = engine.execute(started.operation_id, adapter)
            except ProcessInterrupted:
                engine.recover()
                snapshot = engine.verify(started.operation_id, adapter)
            state = snapshot["operation"]["state"]
            if state != OperationState.OPEN.value:
                break
            decision = engine.prepare_retry(started.operation_id, adapter)
            if not decision.allowed:
                break
        if not duplicate_call:
            state = snapshot["operation"]["state"]
            if state != OperationState.OPEN.value:
                break
    latency_ms = (time.perf_counter() - start) * 1000
    state = snapshot["operation"]["state"]
    db.close()
    return _summarise(len(adapter.records), state, attempts, latency_ms)


RUNNERS = {"A": run_a, "B": run_b, "C": run_c}


def _aggregate(trials: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "trials": len(trials),
        "total_effects": sum(t["effects"] for t in trials),
        "total_duplicates": sum(t["duplicates"] for t in trials),
        "trials_with_duplicate": sum(1 for t in trials if t["duplicates"] > 0),
        "confirmed_rate": round(sum(1 for t in trials if t["confirmed"]) / len(trials), 3),
        "unresolved_rate": round(sum(1 for t in trials if t["unresolved"]) / len(trials), 3),
        "escalated_rate": round(sum(1 for t in trials if t["escalated"]) / len(trials), 3),
        "avg_retries": round(statistics.mean(t["retries"] for t in trials), 2),
        "avg_latency_ms": round(statistics.mean(t["latency_ms"] for t in trials), 3),
    }


def main() -> None:
    results: dict[str, Any] = {"trials": TRIALS, "scenarios": {}}
    for name, scenario in SCENARIOS.items():
        duplicate_call = name == "payment_duplicate_request"
        per_approach: dict[str, Any] = {}
        for approach, runner in RUNNERS.items():
            trials = [runner(scenario, duplicate_call) for _ in range(TRIALS)]
            per_approach[approach] = _aggregate(trials)
        results["scenarios"][name] = per_approach

    out = Path(__file__).resolve().parent
    (out / "results.json").write_text(json.dumps(results, indent=2))

    lines = [
        "# Reconcile Benchmark Results",
        "",
        f"- Trials per approach per scenario: {TRIALS}",
        "- Effects are simulated; no real payments or notifications.",
        "- Latency is harness wall-clock (simulated services, so micro-scale).",
        "- B is granted a persisted stable key and provider replay where available; it is not a straw man.",
        "- C's advantage is visible where native idempotency is unavailable and readback exists,",
        "  plus semantic verification and human escalation (tested separately).",
        "",
        "| Scenario | Approach | Effects | Duplicates | Dup trials | Confirmed | Unresolved | Escalated | Avg retries | Avg ms |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, per_approach in results["scenarios"].items():
        for approach, agg in per_approach.items():
            lines.append(
                f"| {name} | {approach} | {agg['total_effects']} | {agg['total_duplicates']} | "
                f"{agg['trials_with_duplicate']}/{agg['trials']} | {agg['confirmed_rate']:.0%} | "
                f"{agg['unresolved_rate']:.0%} | {agg['escalated_rate']:.0%} | "
                f"{agg['avg_retries']} | {agg['avg_latency_ms']} |"
            )
    (out / "RESULTS.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
