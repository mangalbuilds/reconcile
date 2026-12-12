"""Subprocess worker: perform the simulated external effect, then SIGKILL itself.

This reproduces a real crash after the external commit but before the agent can
confirm the outcome. The parent test restarts, recovers and verifies.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from durable_payment import DurablePaymentAPI

from reconcile.engine import ReconcileEngine
from reconcile.ledger import Ledger
from reconcile.models import Intent


def main() -> None:
    ledger_path, effects_path = sys.argv[1], sys.argv[2]
    ledger = Ledger(ledger_path)
    engine = ReconcileEngine(ledger)
    intent = Intent("refund_payment", "cust-sigkill", "acct-sigkill", 55.0)
    begun = engine.begin(intent, "sigkill-key")
    api = DurablePaymentAPI(effects_path, kill_after_effect=True)
    engine.execute(begun.operation_id, api)


if __name__ == "__main__":
    main()
