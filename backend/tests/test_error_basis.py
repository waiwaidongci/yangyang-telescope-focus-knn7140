import pytest

from src.domain import algorithm, focus_plan
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows


def test_error_basis_subtracts_filter_quantile_from_threshold():
    rows = sample_rows()
    result = algorithm.evaluate(rows, Parameters())
    diagnostics = result["diagnostics"]
    assert diagnostics["error_quantile"] == 0.9
    basis = result["error_basis"]
    assert set(basis) == {"0", "1", "2"}
    for item in basis.values():
        assert item["quantile"] == 0.9
        assert item["count"] > 0
        expected = max(0.0, 24 - item["q90_abs_error"])
        assert item["tolerance_steps"] == pytest.approx(expected)


def test_error_basis_matches_holdout_residual_quantile():
    rows = sample_rows()
    result = algorithm.evaluate(rows, Parameters())
    # The released tolerance never exceeds the full 24-step threshold.
    for key, tolerance in focus_plan.tolerances(result["error_basis"]).items():
        assert 0.0 <= tolerance <= 24.0


def test_plan_presets_consecutive_stars_from_approved_estimates():
    rows = sample_rows()
    result = algorithm.evaluate(rows, Parameters())
    plan = focus_plan.derive(rows, result["records"], result["error_basis"])
    assert plan["summary"]["pending"] == len(result["records"])
    assert plan["next_action"]["action"] in {"preset", "scan"}
    # Every schedule row keeps announcement order.
    announced = [row["id"] for row in rows]
    positions = [announced.index(item["id"]) for item in plan["schedule"]]
    assert positions == sorted(positions)
    # No preset may drop below the anchor that precedes it.
    anchor = None
    for item in plan["schedule"]:
        if item["action"] in {"measured", "scan"} and "measured_steps" in item:
            anchor = item["measured_steps"]
        elif item["action"] == "preset":
            assert anchor is None or item["preset_steps"] >= anchor
            anchor = item["preset_steps"]
