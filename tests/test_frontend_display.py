"""Frontend evidence-display regression tests (Option A).

Runs the dashboard's real renderTimeline/flowNodes JS (extracted verbatim
from static/index.html) under Node against real DemoRunner snapshots, so
the lost-response display is proven to derive from backend evidence
(attempt failure_reason readback_confirmed + found verification, with no
crash-recovery classification), never from the scenario name.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from reconcile.dashboard import STATIC_DIR
from reconcile.demo import DemoRunner

NODE = shutil.which("node")
INDEX_HTML = STATIC_DIR / "index.html"

DRIVER = r"""
const fs = require("fs");
const elements = {};
global.$ = (id) => (elements[id] ||= { innerHTML: "", className: "", dataset: {} });
const data = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
renderTimeline(data);
process.stdout.write((elements.timeline?.innerHTML || "") + "\n---FLOW---\n" + (elements.flow?.innerHTML || ""));
"""


@pytest.fixture(scope="module")
def render(tmp_path_factory):
    if NODE is None:
        pytest.skip("node not available for frontend display tests")
    html = INDEX_HTML.read_text(encoding="utf-8")
    start = html.index("function esc(")
    end = html.index("function renderRun(")
    harness = tmp_path_factory.mktemp("frontend") / "harness.js"
    harness.write_text(html[start:end] + DRIVER, encoding="utf-8")
    runner = DemoRunner()
    try:
        snapshots = {name: runner.run(name) for name in (
            "payment_success", "payment_lost_response",
            "payment_crash_recovery", "notification_lost_response",
        )}
    finally:
        runner.close()
    workdir = harness.parent

    def _render(name):
        fixture = workdir / f"{name}.json"
        fixture.write_text(json.dumps(snapshots[name]), encoding="utf-8")
        out = subprocess.run(
            [NODE, str(harness), str(fixture)],
            capture_output=True, text=True, timeout=30, check=True,
        )
        timeline, _, flow = out.stdout.partition("\n---FLOW---\n")
        return timeline, flow

    return _render


def test_lost_response_shows_reconstructed_uncertainty_then_readback(render):
    timeline, flow = render("payment_lost_response")
    assert "Provider responded" not in timeline
    assert "Response lost — outcome uncertain" in timeline
    assert "Reconstructed from backend evidence" in timeline
    assert "not a transition history" in timeline
    lost = timeline.index("Response lost — outcome uncertain")
    readback = timeline.index("Readback verification")
    decision = timeline.index("Decision: CONFIRMED")
    assert lost < readback < decision
    assert ">Response lost<" in flow
    assert "Response received" not in flow


def test_direct_success_still_shows_response_received(render):
    timeline, flow = render("payment_success")
    assert "Provider responded" in timeline
    assert "Response received; semantic check applied." in timeline
    assert "Response lost" not in timeline
    assert "Readback verification" not in timeline
    assert ">Response received<" in flow


def test_crash_recovery_is_recovery_specific_without_duplicates(render):
    timeline, flow = render("payment_crash_recovery")
    assert "Provider responded" not in timeline
    assert "Response lost" not in timeline
    assert timeline.count("Crash recovery classified attempt") == 1
    assert "Recovered state: UNKNOWN" in timeline
    assert timeline.index("Crash recovery classified attempt") < timeline.index("Readback verification")
    assert "Decision: CONFIRMED" in timeline
    assert "Recovered — outcome uncertain" in flow
    assert "Response received" not in flow


def test_ambiguous_notification_stays_unverified_and_escalated(render):
    timeline, flow = render("notification_lost_response")
    assert "Response lost — outcome uncertain" in timeline
    assert "Provider responded" not in timeline
    assert "Readback verification" not in timeline
    assert "Decision: ESCALATED" in timeline
    assert "Retry gate decision" in timeline
    assert ">Response lost<" in flow
