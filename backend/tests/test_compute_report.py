import json

from src.domain import algorithm, decision
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows
from src.services import compute


class _RecordingConnection:
    def __init__(self):
        self.report = None
        self.state = None

    def execute(self, statement, params=()):
        return None


def _job():
    return {"id": "run-1", "dataset_id": "ds-1", "parameters": {"neighbors": 5},
            "claim_token": "token", "attempts": 1, "created_by": "analyst"}


def test_compute_report_includes_error_basis(monkeypatch):
    rows = sample_rows()
    dataset = {"checksum": "a" * 64, "row_count": len(rows), "rows": rows}
    captured = {}

    class FakeRuns:
        @staticmethod
        def claim(conn):
            return _job()

        @staticmethod
        def finish(conn, run_id, token, report, failure):
            captured["report"] = report
            captured["failure"] = failure
            return "run-1"

    class FakeAudit:
        @staticmethod
        def record(*args, **kwargs):
            return None

    class FakeDatasets:
        @staticmethod
        def retrieve(conn, dataset_id):
            return dataset

    class Pool:
        class _Ctx:
            def __enter__(self_inner):
                return _RecordingConnection()

            def __exit__(self_inner, *args):
                return False

        def connection(self):
            return self._Ctx()

    monkeypatch.setattr(compute, "runs", FakeRuns)
    monkeypatch.setattr(compute, "audit", FakeAudit)
    monkeypatch.setattr(compute, "datasets", FakeDatasets)
    monkeypatch.setattr(compute, "pool", Pool())

    assert compute.process_one() is True
    report = captured["report"]
    assert captured["failure"] is None
    assert set(report["error_basis"]) == {"0", "1", "2"}
    assert report["error_basis"]["0"]["quantile"] == 0.9
    # The basis is report metadata, not an artifact column.
    assert "error_basis" not in report["artifact"]["columns"]
    json.dumps(report, allow_nan=False)


def test_compute_report_matches_direct_evaluation(monkeypatch):
    rows = sample_rows()
    expected = algorithm.evaluate(rows, Parameters())
    captured = {}

    class FakeRuns:
        @staticmethod
        def claim(conn):
            return _job()

        @staticmethod
        def finish(conn, run_id, token, report, failure):
            captured["report"] = report
            return "run-1"

    class FakeAudit:
        @staticmethod
        def record(*args, **kwargs):
            return None

    class FakeDatasets:
        @staticmethod
        def retrieve(conn, dataset_id):
            return {"checksum": "a" * 64, "row_count": len(rows), "rows": rows}

    class Pool:
        class _Ctx:
            def __enter__(self_inner):
                return _RecordingConnection()

            def __exit__(self_inner, *args):
                return False

        def connection(self):
            return self._Ctx()

    monkeypatch.setattr(compute, "runs", FakeRuns)
    monkeypatch.setattr(compute, "audit", FakeAudit)
    monkeypatch.setattr(compute, "datasets", FakeDatasets)
    monkeypatch.setattr(compute, "pool", Pool())

    compute.process_one()
    assert captured["report"]["error_basis"] == expected["error_basis"]
    assert captured["report"]["handoff"]["metric"] == decision.RULE["metric"]
