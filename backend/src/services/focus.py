import hashlib
import json

from src.database import pool
from src.domain import focus_plan
from src.enums import RunState, Verdict
from src.errors import Problem
from src.models import audit, datasets, focus_events, reviews, runs


def _approved_run(conn, run_id, lock=False):
    """Return the run plus its observation rows, enforcing approval first."""
    run = runs.retrieve(conn, run_id, lock=lock)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Focus planning requires reviewer approval.")
    if run["state"] != RunState.SUCCEEDED or not run.get("report"):
        raise Problem(409, "run_not_complete", "Focus planning requires a successful run.")
    dataset = datasets.retrieve(conn, run["dataset_id"])
    if dataset is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    return run, dataset


def _plan_inputs(run, dataset):
    report = run["report"]
    if "error_basis" not in report:
        raise Problem(409, "plan_not_supported", "This run predates per-filter error basis output.")
    return dataset["rows"], report["artifact"]["records"], report["error_basis"]


def _star_known(rows, records, star_id):
    return any(row["id"] == star_id for row in rows) or any(record["id"] == star_id for record in records)


def _is_pending(rows, star_id):
    return any(row["id"] == star_id and not row["observed"] for row in rows)


def _payload(row):
    payload = row["payload"]
    return payload.obj if hasattr(payload, "obj") else payload


def _ledger(conn, run_id):
    """Read the stored ledger back into the planner's event shape."""
    return [
        {
            "seq": row["seq"],
            "kind": row["kind"],
            "id": row["star_id"],
            **{key: value for key, value in _payload(row).items() if key != "note"},
            "receipt_id": row["receipt_id"],
        }
        for row in focus_events.ledger(conn, run_id)
    ]


def _entry_id(row):
    created = row["created_at"]
    return {"seq": row["seq"], "kind": row["kind"], "star_id": row["star_id"],
            "receipt_id": row["receipt_id"],
            "created_at": created.isoformat() if hasattr(created, "isoformat") else created}


def _payload_matches(stored, incoming):
    if hasattr(stored, "obj"):
        stored = stored.obj
    try:
        return float(stored["measured_steps"]) == float(incoming["measured_steps"])
    except (KeyError, TypeError, ValueError):
        return dict(stored) == dict(incoming)

def assemble(run, dataset, events):
    """Build the published plan view from already-loaded inputs."""
    rows, records, basis = _plan_inputs(run, dataset)
    plan = focus_plan.derive(rows, records, basis, events)
    return {
        "run_id": run["id"],
        "dataset_id": run["dataset_id"],
        "dataset_sha256": run["report"]["dataset_sha256"],
        "plan_sha256": hashlib.sha256(
            json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest(),
        **plan,
    }


def plan(run_id):
    with pool.connection() as conn:
        run, dataset = _approved_run(conn, run_id)
        events = _ledger(conn, run_id)
    return assemble(run, dataset, events)


def _append(run_id, kind, star_id, payload, actor_id, receipt_id=None, action=None):
    with pool.connection() as conn:
        # Lock the run so concurrent ledger appends serialise their sequence.
        run, dataset = _approved_run(conn, run_id, lock=True)
        rows, records, _ = _plan_inputs(run, dataset)
        if not _star_known(rows, records, star_id):
            raise Problem(404, "star_missing", "No announced star has that ID for this run.")
        if kind == "late_report" and not _is_pending(rows, star_id):
            raise Problem(422, "star_not_pending", "Late reports apply to preset stars that are not yet measured.")
        row, created = focus_events.append(conn, run_id, kind, star_id, payload, actor_id, receipt_id)
        if not created:
            same = (row["kind"] == kind and row["star_id"] == star_id
                    and _payload_matches(row["payload"], payload))
            if not same:
                raise Problem(409, "receipt_conflict", "That idempotency key already records another scan.")
        if created and action is not None:
            audit.record(conn, actor_id, action, run_id, _entry_id(row))
        return {**assemble(run, dataset, _ledger(conn, run_id)), "applied": created}


def record_confirmation(run_id, data, actor_id):
    return _append(run_id, "confirmation", data.star_id, {"preset_steps": data.preset_steps},
                   actor_id, action="focus.confirmed")


def record_late_report(run_id, data, actor_id):
    return _append(run_id, "late_report", data.star_id, {"note": data.note},
                   actor_id, action="focus.late_report")


def record_scan_receipt(run_id, data, actor_id, receipt_id):
    return _append(run_id, "scan_receipt", data.star_id, {"measured_steps": data.measured_steps},
                   actor_id, receipt_id=receipt_id, action="focus.scan_receipt")
