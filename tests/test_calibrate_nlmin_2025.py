"""Tests for scripts/calibrate_nlmin_2025.py and the run_experiments overrides."""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_grid_scenario as bgs  # noqa: E402
import calibrate_nlmin_2025 as cal  # noqa: E402
import run_experiments as rx  # noqa: E402

TZ = "Asia/Colombo"


def _hours(days, solar_fn, disp=1200.0):
    idx = pd.date_range(days[0], periods=24 * len(days), freq="h", tz=TZ)
    h = pd.DataFrame({"solar_mw": 0.0, "mini_hydro_mw": 70.0, "dispatchable_mw": disp}, index=idx)
    ghi = pd.Series(np.where((idx.hour >= 7) & (idx.hour < 17), 900.0, 0.0), index=idx)
    for d in days:
        sel = (idx.normalize().tz_localize(None) == pd.Timestamp(d)) & (idx.hour >= 7) & (idx.hour < 17)
        h.loc[sel, "solar_mw"] = solar_fn(pd.Timestamp(d))
    return h, ghi


def test_clipped_clear_sunday_is_flagged_and_weekdays_are_not():
    days = [str(d.date()) for d in pd.date_range("2025-03-03", "2025-03-16")]   # Mon .. Sun
    h, ghi = _hours(days, lambda d: 40.0 if d == pd.Timestamp("2025-03-09") else 90.0)
    t = cal.daily_table(h, ghi)
    flagged = cal.flag_held_back(t)
    assert flagged[flagged].index.tolist() == [pd.Timestamp("2025-03-09")]
    assert t.loc["2025-03-09", "clip_index"] == pytest.approx(40 / 90, abs=1e-3)
    assert t.loc["2025-03-09", "low_demand_day"]


def test_reference_excludes_weekends_so_regular_weekend_cuts_still_show():
    # Every weekend clipped: a reference built from all days would hide it.
    days = [str(d.date()) for d in pd.date_range("2025-03-03", "2025-03-23")]
    h, ghi = _hours(days, lambda d: 45.0 if d.dayofweek >= 5 else 90.0)
    t = cal.daily_table(h, ghi)
    assert (t.loc[t.index.dayofweek >= 5, "clip_index"] < 0.6).all()


def test_event_floor_reads_dispatchable_in_event_hours():
    days = ["2025-02-15", "2025-02-16", "2025-02-17"]
    h, ghi = _hours(days, lambda d: 90.0)
    sel = (h.index.normalize().tz_localize(None) == pd.Timestamp("2025-02-16")) & (h.index.hour.isin([10, 11, 12, 13]))
    h.loc[sel, "dispatchable_mw"] = [720.0, 710.0, 730.0, 740.0]
    t = cal.daily_table(h, ghi)
    t["held_back"] = cal.flag_held_back(t)
    ev = pd.DataFrame({"event_id": ["E1", "E2"], "date_start": pd.to_datetime(["2025-02-16", "2025-04-13"]),
                       "date_end": pd.to_datetime(["2025-02-16", "2025-04-13"]),
                       "hour_start_local": ["", ""], "hour_end_local": ["", ""], "verified": [True, False]})
    f = cal.event_floors(ev, h, t)
    row = f[f["event_id"] == "E1"].iloc[0]
    assert row["revealed_floor_min_mw"] == 710 and row["revealed_floor_mean_mw"] == 725
    assert not f[f["event_id"] == "E2"].iloc[0]["in_pucsl_coverage"]


def test_recurring_policy_expands_to_weekends_and_holidays_only():
    days = [str(d.date()) for d in pd.date_range("2025-03-03", "2025-03-16")]
    h, ghi = _hours(days, lambda d: 90.0)
    t = cal.daily_table(h, ghi)
    t["held_back"] = cal.flag_held_back(t)
    ev = pd.DataFrame({"event_id": ["P1"], "date_start": pd.to_datetime(["2025-03-03"]),
                       "date_end": pd.to_datetime(["2025-03-16"]), "hour_start_local": ["9"],
                       "hour_end_local": ["15"], "applies_to": ["low_demand_days"], "verified": [False]})
    f = cal.event_floors(ev, h, t)
    # Weekends 8, 9, 15, 16 March and the Medin Poya holiday on 13 March.
    assert [d.day for d in f["date"]] == [8, 9, 13, 15, 16]
    assert set(f["hours"]) == {"09-15"}
    with pytest.raises(ValueError):
        cal.event_floors(ev.assign(applies_to=["sundays"]), h, t)


def test_window_test_sees_cut_inside_window_and_not_outside():
    days = [str(d.date()) for d in pd.date_range("2025-03-03", "2025-03-16")]
    h, ghi = _hours(days, lambda d: 90.0)
    sun = (h.index.normalize().tz_localize(None) == pd.Timestamp("2025-03-09"))
    win = sun & h.index.hour.isin([11, 12, 13])
    h.loc[win, "solar_mw"] = 45.0          # half the grid solar
    h.loc[win, "mini_hydro_mw"] = 35.0     # half the mini hydro
    t = cal.daily_table(h, ghi)
    short = cal.hourly_shortfall(h, ghi, t)
    assert short.loc[win, "mini_hydro_short_mw"].eq(35.0).all()
    assert short.loc[win, "solar_short_mw"].round(6).eq(45.0).all()
    assert short.loc[sun & ~win, ["solar_short_mw", "mini_hydro_short_mw"]].max().max() < 1e-9
    ev = pd.DataFrame({"event_id": ["E4"], "date_start": pd.to_datetime(["2025-03-09"]),
                       "date_end": pd.to_datetime(["2025-03-09"]), "hour_start_local": ["11"],
                       "hour_end_local": ["14"], "applies_to": ["all_days"],
                       "evidence_type": ["news_documented"], "verified": [False]})
    w = cal.window_test(ev, short, t).iloc[0]
    assert w["inside_mw"] == 80.0 and w["outside_mw"] == 0.0 and w["beyond_ordinary"]


def test_context_rows_are_never_tested(tmp_path):
    p = tmp_path / "ev.csv"
    p.write_text("event_id,date_start,date_end,hour_start_local,hour_end_local,applies_to,evidence_type,"
                 "verified_by_student\nC0,2025-02-09,2025-02-09,,,all_days,context_not_curtailment,no\n"
                 "E1,2025-02-16,2025-02-16,11,13,all_days,news_documented,yes\n", encoding="utf-8")
    ev = cal.load_events(p)
    assert ev["event_id"].tolist() == ["E1"] and ev["verified"].tolist() == [True]


def test_overrides_change_memory_only_and_pick_separate_outdir():
    cfg = bgs.load_config(bgs.DEFAULT_CONFIG)
    before = bgs.DEFAULT_CONFIG.read_text(encoding="utf-8")
    changed = rx.apply_overrides(cfg, 2030, 5000, 730)
    assert changed == {"scenario_year": 2030, "sessions_per_day": 5000, "nlmin_mw": 730.0}
    assert cfg["central"]["scenario_year"] == 2030 and cfg["central"]["nlmin_mw"] == 730.0
    assert bgs.DEFAULT_CONFIG.read_text(encoding="utf-8") == before
    assert rx.default_outdir(False, changed, True) == "results/experiments_y2030_s5000_n730_riskdays"
    assert rx.default_outdir(False, {}) == "results/experiments"
    with pytest.raises(ValueError):
        rx.apply_overrides(bgs.load_config(bgs.DEFAULT_CONFIG), 2040)
