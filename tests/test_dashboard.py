from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from reconcile import dashboard
from reconcile.dashboard import app
from reconcile.demo import SCENARIOS, DemoRunner

client = TestClient(app)


def test_index_serves_dashboard():
    response = client.get("/")
    assert response.status_code == 200
    assert "Reconcile" in response.text
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" in response.headers
    assert response.headers["cache-control"] == "no-store"


def test_healthz():
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_demo_is_post_only():
    response = client.get("/api/demo/payment_success")
    assert response.status_code == 405


def test_lost_response_scenario_confirms_once():
    response = client.post("/api/demo/payment_lost_response")
    assert response.status_code == 200
    data = response.json()
    assert data["status"]["operations"]["CONFIRMED"] == 1
    assert data["status"]["refund_effects"] == 1
    assert data["result"]["verifications"][-1]["found"] == 1


def test_notification_ambiguity_escalates_to_human():
    data = client.post("/api/demo/notification_lost_response").json()
    assert data["status"]["operations"]["ESCALATED"] == 1
    assert data["status"]["notification_effects"] == 1
    assert data["status"]["open_human_queue"] == 1


def test_human_can_resolve_escalated_operation():
    data = client.post("/api/demo/notification_lost_response").json()
    operation_id = data["result"]["operation"]["operation_id"]
    response = client.post(
        "/api/resolve",
        json={"operation_id": operation_id, "confirmed": True, "note": "operator checked"},
    )
    assert response.status_code == 200
    assert response.json()["operation"]["state"] == "CONFIRMED"


def test_conflicting_payload_is_rejected():
    data = client.post("/api/demo/conflicting_payload").json()
    assert "conflict_error" in data["extra"]


def test_crash_recovery_scenario():
    data = client.post("/api/demo/payment_crash_recovery").json()
    assert data["status"]["operations"]["CONFIRMED"] == 1
    assert data["status"]["refund_effects"] == 1
    assert data["extra"]["recovered"][0]["state"] == "UNKNOWN"


def test_sessions_are_isolated_between_clients():
    first = TestClient(app)
    second = TestClient(app)
    assert first.post("/api/demo/payment_success").status_code == 200
    assert len(first.get("/api/operations").json()["operations"]) == 1
    assert second.get("/api/operations").json()["operations"] == []


def test_cross_origin_mutation_is_rejected():
    response = client.post(
        "/api/demo/payment_success", headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403
    assert response.json()["error"] == "origin_rejected"


def test_oversized_body_is_rejected():
    response = client.post(
        "/api/resolve",
        content=b"x" * (dashboard.MAX_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_admin_token_required_when_configured(monkeypatch):
    data = client.post("/api/demo/notification_lost_response").json()
    operation_id = data["result"]["operation"]["operation_id"]
    payload = {"operation_id": operation_id, "confirmed": True, "note": "operator"}
    monkeypatch.setattr(dashboard, "ADMIN_TOKEN", "test-admin-token")
    denied = client.post("/api/resolve", json=payload)
    assert denied.status_code == 401
    allowed = client.post(
        "/api/resolve", json=payload, headers={"X-Admin-Token": "test-admin-token"}
    )
    assert allowed.status_code == 200


def test_rate_limit_blocks_excess_mutations(monkeypatch):
    monkeypatch.setattr(dashboard, "RATE_LIMIT", 2)
    dashboard._hits.clear()
    assert client.post("/api/demo/payment_success").status_code == 200
    assert client.post("/api/demo/payment_success").status_code == 200
    blocked = client.post("/api/demo/payment_success")
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "60"
    dashboard._hits.clear()


def test_reads_are_not_rate_limited(monkeypatch):
    monkeypatch.setattr(dashboard, "RATE_LIMIT", 1)
    dashboard._hits.clear()
    for _ in range(6):
        assert client.get("/api/scenarios").status_code == 200
    dashboard._hits.clear()


def test_demo_runner_serializes_concurrent_calls():
    runner = DemoRunner()
    errors = []

    def exercise(name):
        try:
            runner.run(name)
            runner.status()
            runner.operations()
            runner.human_queue()
        except Exception as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(exercise, SCENARIOS * 2))
        assert errors == []
    finally:
        runner.close()


def test_session_queue_survives_concurrent_requests():
    seed = TestClient(app)
    assert seed.post("/api/demo/notification_lost_response").status_code == 200
    sid = seed.cookies.get(dashboard.SESSION_COOKIE)
    assert sid

    def hit() -> int:
        worker = TestClient(app)
        worker.cookies.set(dashboard.SESSION_COOKIE, sid)
        return worker.get("/api/queue").status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda _: hit(), range(8)))
    assert codes == [200] * 8


def test_index_establishes_session_cookie():
    fresh = TestClient(app)
    response = fresh.get("/")
    assert response.status_code == 200
    assert dashboard.SESSION_COOKIE in response.cookies or dashboard.SESSION_COOKIE in fresh.cookies


def test_index_contains_judge_storytelling_sections():
    text = client.get("/").text
    assert "Verify before retrying." in text
    assert "AI Agent / MCP Client" in text
    assert "External Tool" in text
    assert "Simulated providers only" in text
    assert "not production-ready" in text
    assert 'id="scenarioSelect"' in text
    assert 'id="runBtn"' in text
    assert "Run scenario" in text
    assert "Human review queue" in text
    assert "Benchmark evidence" in text
    assert "Architecture" in text
    assert "Evidence timeline" in text
    assert "Operations ledger" in text
    assert "Raw result" in text


def test_benchmark_endpoint_matches_generated_results():
    response = client.get("/api/benchmark")
    assert response.status_code == 200
    expected = json.loads(dashboard.BENCHMARK_PATH.read_text(encoding="utf-8"))
    assert response.json() == expected
    assert response.headers["x-frame-options"] == "DENY"


def test_benchmark_endpoint_missing_file_returns_503(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "BENCHMARK_PATH", tmp_path / "missing.json")
    response = client.get("/api/benchmark")
    assert response.status_code == 503
    assert response.json()["error"] == "benchmark_unavailable"
