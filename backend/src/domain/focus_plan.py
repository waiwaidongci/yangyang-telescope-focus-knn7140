"""Announcement-order focus planning for an approved neighbour estimate.

The plan walks the reference stars in the order the field team announces them
(the observation batch's published row order).  Each star whose focus is not
yet measured is either *preset* from the approved neighbour estimate or fully
*scanned*.

Tolerance.  For each filter, the allowed preset deviation ("pre置可偏离量") is
the handoff threshold (24 steps) minus the 90th percentile of the same-filter
holdout absolute error.  When that leaves no margin (``<= 0``) the star is
scanned.  Any star the original decision already flagged for inspection is
scanned too: "stars the original decision said to scan are still scanned".

Segments.  A segment starts at a measured scale (an observed scan or a scan
receipt) and only rises: a preset never drops below the running anchor.  The
booked deviation is how far the preset had to move above the estimate.  The
walk presets as many consecutive stars as it can, so the headline is the
longest scan-free run; among the feasible presets it books the smallest one,
which both keeps the anchor lowest (more stars stay reachable) and makes the
total deviation smallest.  The first star it cannot preset is scanned, the
measurement is collected, and planning resumes from it ("收实测再排").

Ledger.  Confirmations, late reports and scan receipts are replayed in ledger
order (``seq``), which is posting order when a supplemental report races a
confirmation.  A late report says a preset was not in place: the original
confirmation is kept for inspection and the last confirmed star is rescanned.
Receipt retries are idempotent: a repeated ``receipt_id`` never advances the
plan twice.
"""

import math

from src.domain.algorithm import ERROR_QUANTILE
from src.domain.decision import RULE
from src.domain.numeric import number


EVENT_KINDS = ("confirmation", "late_report", "scan_receipt")


def tolerances(error_basis):
    """Map ``filter_index`` to the allowed preset deviation in steps.

    A filter with no holdout sample has no error basis, so it never presets.
    """
    result = {}
    for key, item in (error_basis or {}).items():
        try:
            if int(item.get("count", 0)) <= 0:
                result[int(key)] = 0.0
            else:
                result[int(key)] = max(0.0, float(item.get("tolerance_steps", 0.0)))
        except (AttributeError, TypeError, ValueError):
            result[int(key)] = 0.0
    return result


def _replay(events):
    """Fold ledger events into the state the announcement-order walk needs."""
    ordered = sorted(events, key=lambda event: event["seq"])
    confirmations = []
    scans = {}
    receipt_seen = set()
    misses = {}
    for event in ordered:
        kind = event["kind"]
        if kind == "confirmation":
            confirmations.append(event)
        elif kind == "late_report":
            misses[event["id"]] = event["seq"]
        elif kind == "scan_receipt":
            receipt = event.get("receipt_id")
            if receipt is not None:
                if receipt in receipt_seen:
                    continue
                receipt_seen.add(receipt)
            scans[event["id"]] = (event["seq"], float(event["measured_steps"]))
    confirmed = {}
    for event in confirmations:
        prior = confirmed.get(event["id"])
        if prior is None or event["seq"] > prior[0]:
            confirmed[event["id"]] = (event["seq"], float(event["preset_steps"]))
    return confirmations, confirmed, scans, misses


def _confirmation_status(event, latest_seq, miss_seq):
    if miss_seq is not None and miss_seq > event["seq"]:
        return "missed"
    if latest_seq is not None and event["seq"] < latest_seq:
        return "superseded"
    return "applied"


def _plan_action(row, record, limit, anchor):
    if record.get("review"):
        return "scan", "review"
    if limit <= 0.0:
        return "scan", "no_margin"
    if anchor is None:
        return "scan", "no_anchor"
    estimate = float(record["focus_steps"])
    if max(anchor, estimate) - estimate > limit:
        return "scan", "infeasible"
    return "preset", "preset"


def derive(rows, records, error_basis, events=()):
    """Return the announcement-order schedule after replaying ``events``."""
    confirmations, confirmed, scans, misses = _replay(events)
    records_by_id = {record["id"]: record for record in records}
    tolerance = tolerances(error_basis)

    schedule = []
    anchor = None
    anchor_source = None
    halted = False
    deferred = 0
    seen = {"measured": 0, "preset": 0, "scan": 0, "planned_preset": 0, "planned_scan": 0}
    current_run = 0
    longest_run = 0
    deviation_total = 0.0
    overridden = set()

    for row in rows:
        star_id = row["id"]
        if row["observed"]:
            if not halted:
                anchor = float(row["best_focus_steps"])
                anchor_source = star_id
                seen["measured"] += 1
                schedule.append({"id": star_id, "action": "measured", "status": "observed",
                                 "measured_steps": number(anchor)})
            continue

        record = records_by_id.get(star_id)
        if record is None:
            continue

        estimate = float(record["focus_steps"])
        filter_index = int(row["filter_index"])
        limit = tolerance.get(filter_index, 0.0)

        if halted:
            deferred += 1
            continue

        miss_seq = misses.get(star_id)
        confirmation = confirmed.get(star_id)
        confirmation_valid = confirmation is not None and (miss_seq is None or confirmation[0] > miss_seq)
        receipt = scans.get(star_id)
        receipt_valid = receipt is not None and (miss_seq is None or receipt[0] > miss_seq)
        base = {"id": star_id, "estimate": number(estimate),
                "filter_index": filter_index, "tolerance_steps": number(limit)}

        if receipt_valid:
            anchor = receipt[1]
            anchor_source = star_id
            current_run = 0
            seen["scan"] += 1
            schedule.append({**base, "action": "scan", "status": "executed",
                             "measured_steps": number(receipt[1]), "reason": "scanned"})
            continue

        action, reason = _plan_action(row, record, limit, anchor)

        if action == "scan":
            if confirmation is not None:
                # The rules require a scan on this star, so any posted preset
                # confirmation is kept for review but not treated as applied.
                overridden.add(star_id)
            if miss_seq is not None and confirmation is not None:
                # A late report invalidated an earlier preset: rescan that star.
                reason = "late_report"
            item = {**base, "action": "scan", "status": "planned", "reason": reason,
                    "anchor_steps": None if anchor is None else number(anchor)}
            schedule.append(item)
            seen["planned_scan"] += 1
            # The scan result is unknown until the field reports back, so the
            # rest of the announcement order waits for that measurement.
            halted = True
            continue

        # action == "preset"
        if confirmation_valid:
            applied = max(anchor, confirmation[1])
            deviation = abs(applied - estimate)
            anchor = applied
            anchor_source = star_id
            current_run += 1
            longest_run = max(longest_run, current_run)
            deviation_total += deviation
            seen["preset"] += 1
            schedule.append({**base, "action": "preset", "status": "executed",
                             "preset_steps": number(applied), "deviation_steps": number(deviation),
                             "reason": "preset"})
            continue

        if miss_seq is not None:
            item = {**base, "action": "scan", "status": "planned", "reason": "late_report",
                    "anchor_steps": None if anchor is None else number(anchor)}
            schedule.append(item)
            seen["planned_scan"] += 1
            halted = True
            continue

        preset = max(anchor, estimate)
        deviation = preset - estimate
        item = {**base, "action": "preset", "status": "planned",
                "preset_steps": number(preset), "deviation_steps": number(deviation),
                "reason": "preset", "anchor_steps": number(anchor)}
        schedule.append(item)
        seen["planned_preset"] += 1
        anchor = preset
        anchor_source = star_id
        current_run += 1
        longest_run = max(longest_run, current_run)
        deviation_total += deviation

    next_action = next((item for item in schedule if item["status"] == "planned"), {"action": "done"})
    latest_seq = {}
    for event in confirmations:
        latest_seq[event["id"]] = event["seq"]
    readback = []
    for event in confirmations:
        miss_seq = misses.get(event["id"])
        if miss_seq is not None and miss_seq > event["seq"]:
            status = "missed"
        elif event["id"] in overridden:
            status = "overridden"
        else:
            status = _confirmation_status(event, latest_seq.get(event["id"]), miss_seq)
        readback.append({"seq": event["seq"], "id": event["id"],
                         "preset_steps": number(event["preset_steps"]), "status": status})

    return {
        "threshold_steps": RULE["threshold"],
        "error_basis": {str(key): value for key, value in (error_basis or {}).items()},
        "tolerances": {str(key): number(value) for key, value in sorted(tolerance.items())},
        "anchor_steps": None if anchor is None else number(anchor),
        "anchor_source": anchor_source,
        "schedule": schedule,
        "next_action": next_action,
        "confirmations": readback,
        "missed": [{"id": star_id, "seq": seq}
                   for star_id, seq in sorted(misses.items(), key=lambda pair: pair[1])],
        "deferred": deferred,
        "summary": {
            **seen,
            "longest_preset_run": longest_run,
            "total_deviation_steps": number(deviation_total) if math.isfinite(deviation_total) else 0.0,
            "pending": sum(1 for row in rows if not row["observed"]),
        },
    }
