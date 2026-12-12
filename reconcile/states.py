"""Explicit operation and attempt state machines."""

from __future__ import annotations

from .models import AttemptState, OperationState

_OPERATION_TRANSITIONS: dict[OperationState, frozenset[OperationState]] = {
    OperationState.OPEN: frozenset(
        {OperationState.CONFIRMED, OperationState.FAILED, OperationState.ESCALATED}
    ),
    OperationState.CONFIRMED: frozenset(),
    OperationState.FAILED: frozenset(),
    # Only a human resolution may move an escalated operation to a terminal state.
    OperationState.ESCALATED: frozenset({OperationState.CONFIRMED, OperationState.FAILED}),
}

_ATTEMPT_TRANSITIONS: dict[AttemptState, frozenset[AttemptState]] = {
    AttemptState.CREATED: frozenset(
        {AttemptState.ATTEMPTING, AttemptState.ABORTED, AttemptState.FAILED}
    ),
    AttemptState.ATTEMPTING: frozenset(
        {AttemptState.DISPATCHED, AttemptState.ABORTED, AttemptState.FAILED}
    ),
    AttemptState.DISPATCHED: frozenset(
        {AttemptState.SUCCEEDED, AttemptState.FAILED, AttemptState.UNKNOWN}
    ),
    AttemptState.UNKNOWN: frozenset(
        {AttemptState.SUCCEEDED, AttemptState.FAILED, AttemptState.UNKNOWN}
    ),
    AttemptState.SUCCEEDED: frozenset(),
    AttemptState.FAILED: frozenset(),
    AttemptState.ABORTED: frozenset(),
}


class IllegalTransition(ValueError):
    pass


def check_operation_transition(current: OperationState, new: OperationState) -> None:
    if new not in _OPERATION_TRANSITIONS[current]:
        raise IllegalTransition(f"operation {current} -> {new} is not allowed")


def check_attempt_transition(current: AttemptState, new: AttemptState) -> None:
    if new not in _ATTEMPT_TRANSITIONS[current]:
        raise IllegalTransition(f"attempt {current} -> {new} is not allowed")
