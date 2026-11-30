"""HTTP-level flow for the focus plan against an in-memory ledger.

The real deployment uses PostgreSQL and Redis.  This fake mirrors the
behaviour the service relies on: per-run monotonic sequence assignment and
receipt-idempotent inserts.
"""
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from src.domain import algorithm
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows


RUN_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
DATASET_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
ANALYST = uuid.UUID("33333333-3333-4333-8333-333333333333")


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConnection:
    def __init__(self, state):
        self.state = state

    def execute(self, statement, params=()):
        text = " ".join(statement.split())
        if "FROM runs" in text:
            return FakeCursor([self.state["run"]] if self.state["run"] else [])
        if "FROM reviews" in text:
            return FakeCursor([self.state["review"]] if self.state["review"] else [])
        if "FROM datasets" in text:
            return FakeCursor([self.state["dataset"]] if self.state["dataset"] else [])
        if "FROM focus_events WHERE run_id=%s AND receipt_id=%s" in text:
            run_id, receipt_id = params
            found = [r for r in self.state["events"]
                     if r["run_id"] == run_id and r["receipt_id"] == receipt_id]
            return FakeCursor(found)
        if "INSERT INTO focus_events" in text:
            kind, star_id, payload, receipt_id, actor = params[2:7]
            if hasattr(payload, "obj"):
                payload = payload.obj
            seq = max([r["seq"] for r in self.state["events"]], default=0) + 1
            row = {"run_id": params[0], "seq": seq, "kind": kind, "star_id": star_id,
                   "payload": dict(payload), "receipt_id": receipt_id,
                   "created_by": actor, "created_at": datetime.now(timezone.utc)}
            self.state["events"].append(row)
            return FakeCursor([row])
        if "FROM focus_events WHERE run_id=%s ORDER BY seq" in text:
            return FakeCursor(sorted([r for r in self.state["events"] if r["run_id"] == params[0]],
                                      key=lambda r: r["seq"]))
        if "INSERT INTO audit_events" in text:
            return FakeCursor([{"id": 1}])
        raise AssertionError(f"unexpected statement: {text[:120]}")


class FakePool:
    def __init__(self, state):
        self.state = state

    @contextmanager
    def connection(self):
        yield FakeConnection(self.state)


def approved_review():
    return {"verdict": "approve", "note": "approved for handoff", "reviewer": "reviewer",
            "created_at": datetime.now(timezone.utc), "run_id": RUN_ID}


@pytest.fixture
def scenario(monkeypatch):
    rows = sample_rows()
    result = algorithm.evaluate(rows, Parameters())
    state = {
        "run": {"id": RUN_ID, "dataset_id": DATASET_ID, "state": "succeeded",
                "parameters": {"neighbors": 5}, "attempts": 1,
                "created_at": datetime.now(timezone.utc), "finished_at": datetime.now(timezone.utc),
                "failure": None,
                "report": {"dataset_sha256": "a" * 64, "observations": len(rows),
                           "metrics": result["metrics"], "diagnostics": result["diagnostics"],
                           "handoff": {"action": "preset_field_scope_focus"},
                           "error_basis": result["error_basis"],
                           "artifact": {"columns": list(result["records"][0]),
                                        "records": result["records"]}}},
        "review": approved_review(),
        "dataset": {"id": DATASET_ID, "rows": rows, "checksum": "a" * 64, "row_count": len(rows)},
        "events": [],
    }
    fake = FakePool(state)

    import src.models.datasets as datasets_model
    import src.models.reviews as reviews_model
    import src.models.runs as runs_model
    import src.services.focus as focus_service

    monkeypatch.setattr(focus_service, "pool", fake)
    monkeypatch.setattr(datasets_model, "pool", fake, raising=False)
    monkeypatch.setattr(runs_model, "pool", fake, raising=False)
    monkeypatch.setattr(reviews_model, "pool", fake, raising=False)

    from src.app import app
    from src.principal import current_user, require
    from src.enums import Role
    from contextlib import asynccontextmanager

    analyst = {"id": ANALYST, "username": "analyst", "role": "analyst"}
    app.dependency_overrides[current_user] = lambda: analyst
    app.dependency_overrides[require(Role.ANALYST)] = lambda: analyst
    monkeypatch.setattr("src.routes.focus.write_allowed", lambda *args, **kwargs: True)

    @asynccontextmanager
    async def no_lifespan(_app):
        yield

    monkeypatch.setattr(app.router, "lifespan_context", no_lifespan)

    with TestClient(app) as client:
        client.state = state
        yield client
    app.dependency_overrides.clear()


def pending_rows(client):
    return [row for row in client.state["dataset"]["rows"] if not row["observed"]]


def test_read_plan_exposes_scale_and_error_basis(scenario):
    body = scenario.get(f"/api/runs/{RUN_ID}/focus-plan").json()
    assert body["threshold_steps"] == 24
    assert set(body["tolerances"]) == {"0", "1", "2"}
    assert body["error_basis"]["0"]["quantile"] == 0.9
    assert body["next_action"]["action"] in {"preset", "scan"}
    # The demo announces a star needing a scan first, so it has no measured anchor yet.
    if body["next_action"]["action"] == "scan":
        assert body["anchor_steps"] is None
    assert body["summary"]["pending"] == len(pending_rows(scenario))


def test_confirmation_then_receipt_advances_plan(scenario):
    first = scenario.get(f"/api/runs/{RUN_ID}/focus-plan").json()["next_action"]
    star = first["id"]
    if first["action"] == "preset":
        response = scenario.post(f"/api/runs/{RUN_ID}/focus-plan/confirmations",
                                 json={"star_id": star, "preset_steps": first["preset_steps"]})
    else:
        response = scenario.post(f"/api/runs/{RUN_ID}/focus-plan/scan-receipts",
                                 json={"star_id": star, "measured_steps": first["estimate"]},
                                 headers={"Idempotency-Key": "k1"})
    assert response.status_code == 201
    body = response.json()
    assert body["applied"] is True
    assert body["next_action"] != first
    assert any(item["id"] == star and item["status"] == "executed" for item in body["schedule"])


def test_receipt_retry_does_not_advance_twice(scenario):
    first = scenario.get(f"/api/runs/{RUN_ID}/focus-plan").json()["next_action"]
    if first["action"] != "scan":
        pytest.skip("demo plan starts with a preset")
    payload = {"star_id": first["id"], "measured_steps": first["estimate"]}
    once = scenario.post(f"/api/runs/{RUN_ID}/focus-plan/scan-receipts", json=payload,
                         headers={"Idempotency-Key": "same"}).json()
    twice = scenario.post(f"/api/runs/{RUN_ID}/focus-plan/scan-receipts", json=payload,
                          headers={"Idempotency-Key": "same"}).json()
    assert twice["applied"] is False
    assert twice["plan_sha256"] == once["plan_sha256"]
    assert scenario.state["events"].__len__() == 1


def test_late_report_keeps_confirmation_for_review(scenario):
    plan = scenario.get(f"/api/runs/{RUN_ID}/focus-plan").json()
    star = plan["next_action"]["id"]
    scenario.post(f"/api/runs/{RUN_ID}/focus-plan/confirmations",
                  json={"star_id": star, "preset_steps": 100.0})
    response = scenario.post(f"/api/runs/{RUN_ID}/focus-plan/late-reports",
                             json={"star_id": star, "note": "preset was not in place at showtime"})
    body = response.json()
    assert body["next_action"]["action"] == "scan"
    assert body["next_action"]["id"] == star
    assert body["next_action"]["reason"] == "late_report"
    assert body["confirmations"][0]["status"] == "missed"


def test_receipt_key_reused_for_different_scan_is_rejected(scenario):
    first = scenario.get(f"/api/runs/{RUN_ID}/focus-plan").json()["next_action"]
    if first["action"] != "scan":
        pytest.skip("demo plan starts with a preset")
    headers = {"Idempotency-Key": "reused"}
    scenario.post(f"/api/runs/{RUN_ID}/focus-plan/scan-receipts",
                  json={"star_id": first["id"], "measured_steps": first["estimate"]}, headers=headers)
    other = pending_rows(scenario)[1]["id"]
    response = scenario.post(f"/api/runs/{RUN_ID}/focus-plan/scan-receipts",
                             json={"star_id": other, "measured_steps": first["estimate"]}, headers=headers)
    assert response.status_code == 409
    assert response.json()["code"] == "receipt_conflict"


def test_unknown_star_is_rejected(scenario):
    response = scenario.post(f"/api/runs/{RUN_ID}/focus-plan/confirmations",
                             json={"star_id": "nope", "preset_steps": 1.0})
    assert response.status_code == 404
    assert response.json()["code"] == "star_missing"


def test_late_report_on_observed_star_is_rejected(scenario):
    observed = next(row["id"] for row in scenario.state["dataset"]["rows"] if row["observed"])
    response = scenario.post(f"/api/runs/{RUN_ID}/focus-plan/late-reports",
                             json={"star_id": observed, "note": "was already measured here"})
    assert response.status_code == 422
    assert response.json()["code"] == "star_not_pending"
