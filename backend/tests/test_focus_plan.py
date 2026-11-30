"""Announcement-order planning rules for the focus handoff."""
import math

import pytest

from src.domain import focus_plan


def row(star_id, observed, filter_index=0, best_focus_steps=0.0):
    return {
        "id": star_id, "tube_c": 0.0, "elevation_deg": 30.0,
        "filter_index": filter_index, "best_focus_steps": best_focus_steps,
        "observed": observed,
    }


def record(star_id, estimate, review=False):
    return {"id": star_id, "focus_steps": estimate, "review": review}


def basis(**tolerance):
    return {str(key): {"count": 10, "quantile": 0.9, "q90_abs_error": 24 - value,
                       "tolerance_steps": value}
            for key, value in tolerance.items()}


def test_tolerance_uses_quantile_and_floors_at_zero():
    plan = focus_plan.derive([], [], {"0": {"count": 9, "tolerance_steps": 5.0},
                                     "1": {"count": 0, "tolerance_steps": 9.0},
                                     "2": {"count": 4, "tolerance_steps": -1.0}})
    assert plan["tolerances"] == {"0": 5.0, "1": 0.0, "2": 0.0}


def test_segment_rises_from_measured_anchor_and_books_smallest_deviation():
    rows = [row("a", 1, best_focus_steps=100.0),
            row("b", 0), row("c", 0), row("d", 1, best_focus_steps=100.0)]
    records = [record("b", 95.0), record("c", 110.0)]
    plan = focus_plan.derive(rows, records, basis(**{"0": 10.0}))
    # b is raised to the anchor (100), not dropped; c already sits above it.
    assert [item["preset_steps"] for item in plan["schedule"] if item["action"] == "preset"] == [100.0, 110.0]
    assert plan["summary"]["total_deviation_steps"] == pytest.approx(5.0)
    assert plan["summary"]["longest_preset_run"] == 2


def test_no_margin_scans_and_original_review_still_scans():
    rows = [row("a", 1, best_focus_steps=100.0), row("b", 0), row("c", 0)]
    records = [record("b", 100.0), record("c", 100.0, review=True)]
    plan = focus_plan.derive(rows, records, basis(**{"0": 0.0}))
    assert plan["next_action"]["action"] == "scan"
    assert plan["next_action"]["reason"] == "no_margin"

    plan = focus_plan.derive(rows, records, basis(**{"0": 10.0}))
    first = plan["schedule"][1]
    assert first["id"] == "b" and first["action"] == "preset"
    # The reviewed star is never preset; it is scanned once the chain reaches it.
    reviewed = next(item for item in plan["schedule"] if item["id"] == "c")
    assert reviewed["action"] == "scan" and reviewed["reason"] == "review"


def test_infeasible_chain_scans_and_waits_for_measurement():
    rows = [row("a", 1, best_focus_steps=200.0),
            row("b", 0), row("c", 0), row("d", 0)]
    records = [record("b", 185.0), record("c", 100.0), record("d", 195.0)]
    plan = focus_plan.derive(rows, records, basis(**{"0": 10.0}))
    # b presets to 200 (+15 > 10) -> infeasible, so b is scanned first.
    assert plan["next_action"] == {
        "id": "b", "estimate": 185.0, "filter_index": 0, "tolerance_steps": 10.0,
        "action": "scan", "status": "planned", "reason": "infeasible", "anchor_steps": 200.0,
    }
    assert plan["deferred"] == 2  # c and d wait for the measured b

    # Once b's measurement arrives the chain resumes from it.
    events = [{"kind": "scan_receipt", "seq": 1, "id": "b", "receipt_id": "r1", "measured_steps": 185.0}]
    plan = focus_plan.derive(rows, records, basis(**{"0": 10.0}), events)
    assert plan["next_action"]["id"] == "c"
    assert plan["summary"]["scan"] == 1


def test_late_report_keeps_confirmation_and_rescans_last_confirmed_star():
    rows = [row("a", 1, best_focus_steps=100.0), row("b", 0), row("c", 0)]
    records = [record("b", 95.0), record("c", 96.0)]
    events = [
        {"kind": "confirmation", "seq": 1, "id": "b", "preset_steps": 100.0},
        {"kind": "late_report", "seq": 2, "id": "b", "note": "preset drifted"},
    ]
    plan = focus_plan.derive(rows, records, basis(**{"0": 10.0}), events)
    assert plan["next_action"]["action"] == "scan"
    assert plan["next_action"]["id"] == "b"
    assert plan["next_action"]["reason"] == "late_report"
    assert plan["confirmations"] == [{"seq": 1, "id": "b", "preset_steps": 100.0, "status": "missed"}]
    assert plan["missed"] == [{"id": "b", "seq": 2}]


def test_receipt_retry_is_idempotent_and_does_not_advance_twice():
    rows = [row("a", 1, best_focus_steps=100.0), row("b", 0), row("c", 0)]
    records = [record("b", 90.0), record("c", 91.0)]
    once = focus_plan.derive(rows, records, basis(**{"0": 10.0}), [
        {"kind": "scan_receipt", "seq": 1, "id": "b", "receipt_id": "R", "measured_steps": 100.0},
    ])
    twice = focus_plan.derive(rows, records, basis(**{"0": 10.0}), [
        {"kind": "scan_receipt", "seq": 1, "id": "b", "receipt_id": "R", "measured_steps": 100.0},
        {"kind": "scan_receipt", "seq": 2, "id": "b", "receipt_id": "R", "measured_steps": 100.0},
    ])
    assert once["summary"] == twice["summary"]
    assert once["next_action"] == twice["next_action"]


def test_supplemental_report_and_confirmation_ordered_by_ledger_sequence():
    rows = [row("a", 1, best_focus_steps=100.0), row("b", 0)]
    records = [record("b", 95.0)]
    late_first = [
        {"kind": "late_report", "seq": 1, "id": "b", "note": "not yet in place"},
        {"kind": "confirmation", "seq": 2, "id": "b", "preset_steps": 100.0},
    ]
    plan = focus_plan.derive(rows, records, basis(**{"0": 10.0}), late_first)
    # Confirmation posted after the report wins: the preset is applied.
    assert plan["next_action"] == {"action": "done"}
    assert plan["confirmations"][0]["status"] == "applied"

    confirm_first = late_first[::-1]
    confirm_first[0]["seq"], confirm_first[1]["seq"] = 1, 2
    plan = focus_plan.derive(rows, records, basis(**{"0": 10.0}), confirm_first)
    assert plan["next_action"]["action"] == "scan"
    assert plan["confirmations"][0]["status"] == "missed"


def test_forced_scan_overrides_confirmation_but_keeps_it_for_review():
    rows = [row("a", 1, best_focus_steps=100.0), row("b", 0)]
    records = [record("b", 100.0, review=True)]
    events = [{"kind": "confirmation", "seq": 1, "id": "b", "preset_steps": 100.0}]
    plan = focus_plan.derive(rows, records, basis(**{"0": 10.0}), events)
    # The original decision said scan, so the confirmation is not applied.
    assert plan["next_action"]["action"] == "scan"
    assert plan["next_action"]["reason"] == "review"
    assert plan["confirmations"][0]["status"] == "overridden"


def test_plan_is_deterministic_and_finite():
    rows = [row("a", 1, best_focus_steps=10.0), row("b", 0), row("c", 0)]
    records = [record("b", 10.0), record("c", 11.0)]
    first = focus_plan.derive(rows, records, basis(**{"0": 3.0}))
    second = focus_plan.derive(rows, records, basis(**{"0": 3.0}))
    assert first == second
    assert math.isfinite(first["summary"]["total_deviation_steps"])
