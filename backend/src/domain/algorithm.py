"""Transfer reference-star focus settings to repeatable field configurations."""

import numpy as np
from sklearn.metrics import mean_absolute_error
from sklearn.neighbors import KNeighborsRegressor
from sklearn.model_selection import train_test_split

from src.domain.decision import RULE
from src.domain.numeric import matrix, number


SENSORS = ("tube_c", "elevation_deg", "filter_index")
# Scale differences by a field operator's notion of one configuration step.
STEP_SCALES = np.array([10.0, 22.0, 0.55])
SUPPORT_LIMIT = 0.78
SPREAD_LIMIT = 27.0
# Tolerance = handoff threshold minus the per-filter holdout error quantile.
ERROR_QUANTILE = 0.9


def error_basis(rows, measured, test, holdout):
    """Quantify holdout error per filter so a preset can budget its deviation.

    A filter with no holdout sample gets no tolerance (``count == 0``), so the
    plan never presets it from guesswork.
    """
    filters = matrix(rows, ("filter_index",)).ravel().astype(int)
    residual = np.abs(measured[test] - holdout)
    basis = {}
    for filter_index in sorted({int(value) for value in filters}):
        sample = residual[filters[test] == filter_index]
        quantile = float(np.quantile(sample, ERROR_QUANTILE)) if sample.size else 0.0
        basis[str(filter_index)] = {
            "count": int(sample.size),
            "quantile": ERROR_QUANTILE,
            "q90_abs_error": number(quantile),
            "tolerance_steps": number(max(0.0, RULE["threshold"] - quantile)) if sample.size else 0.0,
        }
    return basis


def evaluate(rows, params):
    rows = sorted(rows, key=lambda row: row["id"])
    sensors = matrix(rows, SENSORS) / STEP_SCALES
    measured = matrix(rows, ("best_focus_steps",)).ravel()
    reference = np.array([i for i, row in enumerate(rows) if row["observed"]], dtype=int)
    pending = [i for i, row in enumerate(rows) if not row["observed"]]
    if len(reference) < max(25, 2 * params.neighbors):
        raise ValueError("More completed reference-star focus scans are required.")

    train, test = train_test_split(reference, test_size=0.25, random_state=43)
    model = KNeighborsRegressor(n_neighbors=params.neighbors, weights="distance", algorithm="brute")
    model.fit(sensors[train], measured[train])
    holdout = model.predict(sensors[test])

    model.fit(sensors[reference], measured[reference])
    release = np.array(pending, dtype=int) if pending else test
    if not pending:
        model.fit(sensors[train], measured[train])
        reference = train
    estimates = model.predict(sensors[release])
    distances, neighbor_rows = model.kneighbors(sensors[release])

    records = []
    for idx, estimate, distance, neighbors in zip(release, estimates, distances, neighbor_rows):
        positions = reference[neighbors]
        spread = np.ptp(measured[positions])
        records.append({
            "id": rows[idx]["id"], "focus_steps": number(estimate),
            "preset_step": int(np.rint(estimate)), "nearest_scan_id": rows[positions[0]]["id"],
            "furthest_neighbor_distance": number(distance[-1]), "neighbor_spread_steps": number(spread),
            "review": bool(distance[-1] > SUPPORT_LIMIT or spread > SPREAD_LIMIT),
        })

    return {
        "metrics": {"focus_holdout_mae": number(mean_absolute_error(measured[test], holdout)),
                    "focus_baseline_mae": number(np.abs(measured[test] - np.median(measured[train])).mean())},
        "diagnostics": {"reference_count": int(len(train) + len(test)), "holdout_count": len(test),
                        "release_source": "pending" if pending else "holdout",
                        "distance_step_scales": dict(zip(SENSORS, map(number, STEP_SCALES))),
                        "neighbors": params.neighbors, "support_distance_limit": SUPPORT_LIMIT,
                        "error_quantile": ERROR_QUANTILE},
        "error_basis": error_basis(rows, measured, test, holdout),
        "records": records,
    }
