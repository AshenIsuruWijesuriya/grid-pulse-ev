"""Tests for scripts/paired_strategy_stats.py."""

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import paired_strategy_stats as ps  # noqa: E402


def test_single_nonzero_day_is_not_significant():
    # The 2028 pattern: nine ties and one day carrying the whole difference.
    a = pd.Series([3.09, 13.56, 75.21, 68.11, 53.72, 80.05, 67.2, 55.04, 81.37, 23.12])
    b = a.copy()
    b.iloc[3] = 59.67
    r = ps.paired_test(a, b)
    assert (r["wins"], r["ties"], r["losses"]) == (1, 9, 0)
    assert r["sign_test_p"] == 1.0
    assert r["wilcoxon_p"] is None
    assert r["top_day_share_of_abs_diff"] == 1.0
    assert r["total_diff_mwh"] == pytest.approx(8.44)
    assert not r["bootstrap_ci_meaningful"]


def test_nine_wins_one_tie_sign_test():
    a = pd.Series([10.0] * 9 + [5.0])
    b = pd.Series([9.0] * 9 + [5.0])
    r = ps.paired_test(a, b)
    assert (r["wins"], r["ties"], r["losses"]) == (9, 1, 0)
    assert r["sign_test_p"] == pytest.approx(2 * 0.5 ** 9, abs=1e-4)


def test_tie_tolerance_absorbs_solver_noise():
    r = ps.paired_test(pd.Series([1.00, 2.03]), pd.Series([1.02, 2.00]), tie_mwh=0.05)
    assert r["ties"] == 2 and r["sign_test_p"] == 1.0


def test_absorbed_share_and_rejects_riskless_days():
    by_day = pd.DataFrame({"risk_mwh": [10.0, 100.0], "uncontrolled": [5.0, 10.0],
                           "solar_following": [10.0, 12.0], "curtailment_aware": [10.0, 15.0]},
                          index=pd.Index(["d1", "d2"], name="day"))
    share = ps.absorbed_share(by_day)
    assert share.loc["d1", "curtailment_aware"] == 1.0
    assert share.loc["d2", "uncontrolled"] == 0.1
    with pytest.raises(ValueError):
        ps.absorbed_share(by_day.assign(risk_mwh=[0.0, 1.0]))
