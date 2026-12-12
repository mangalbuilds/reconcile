from __future__ import annotations

import pytest

from reconcile import ai
from reconcile.ledger import Ledger


@pytest.fixture()
def ledger(tmp_path):
    db = Ledger(tmp_path / "ai.db")
    yield db
    db.close()


def test_template_draft_requires_human_approval(ledger):
    result = ai.propose(ledger, "refund_payment")
    assert result["provenance"] == "template"
    assert result["draft"]["active"] is False
    assert result["draft"]["capability_class"] == "C2"

    pending = ai.status(ledger, "refund_payment")
    assert pending["active"] is False
    assert pending["reason"] == "awaiting human approval"

    approved = ai.approve(ledger, "refund_payment", "operator-1")
    assert approved["active"] is True
    assert ai.status(ledger, "refund_payment")["active"] is True


def test_ai_is_off_by_default_and_labelled(ledger, monkeypatch):
    monkeypatch.delenv("RECONCILE_AI_ENABLED", raising=False)
    result = ai.propose(ledger, "send_external_notification", use_ai=True)
    assert result["provenance"] == "template_ai_disabled"
    assert result["draft"]["active"] is False
    assert result["draft"]["capability_class"] == "C3"


def test_approval_requires_existing_draft(ledger):
    with pytest.raises(KeyError):
        ai.approve(ledger, "unknown_tool", "operator-1")


def test_approval_requires_a_named_human(ledger):
    ai.propose(ledger, "refund_payment")
    with pytest.raises(ValueError):
        ai.approve(ledger, "refund_payment", "   ")


def test_redraft_resets_approval(ledger):
    ai.propose(ledger, "refund_payment")
    ai.approve(ledger, "refund_payment", "operator-1")
    assert ai.status(ledger, "refund_payment")["active"] is True
    ai.propose(ledger, "refund_payment")
    assert ai.status(ledger, "refund_payment")["active"] is False
