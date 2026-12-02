"""Calibrate NLmin against observed 2025 operation (revealed floor).

Why not sweep NLmin on 2025 data until C(t) > 0 on curtailment days?
    With all multipliers at 1 the residual load NL_s(t) equals OBSERVED
    dispatchable generation (build_grid_scenario.py, step 3). Metered data are
    recorded after operators curtailed, so on a curtailment day the meter
    already shows dispatchable output held at the operators' floor. C(t) > 0
    would then only mean "observed dispatchable < assumed NLmin": the sweep
    reads the meter back and cannot validate anything.

What this script does instead
    1. Revealed floor. During documented curtailment hours, operators held
       dispatchable output (coal + oil + major hydro) at the level they were
       willing to run down to. That level is a measurement of the floor in
       force that day; it is an UPPER bound on the technical minimum when the
       cut was a flat instruction (e.g. "50% each") rather than sized to need.
    2. Corroboration from the meter. Where PUCSL-metered grid solar falls well
       below what irradiance supports (clip index = midday yield / yield on
       nearby ordinary weekdays) on a clear day, solar was probably held back.
       PUCSL excludes embedded plants, so a documented cut of embedded plants
       can leave no trace here: low recall on documented events is expected
       and is reported, not hidden. Only documented events count for recall;
       a quiet day is not evidence of no curtailment, so precision is not
       computed.
    3. Consequence for the model. Risk in the 2025 scenario year (2024 weather
       and shapes, LTGEP multipliers) at NLmin = 520 MW and at the revealed
       floor, by month and by day type, to check whether the calibrated floor
       puts risk where 2025 curtailment was reported.

Events come from docs/known_curtailment_events_2025.csv. Rows with
verified_by_student != yes are reported as candidates only.

Usage
    .venv\\Scripts\\python.exe scripts\\calibrate_nlmin_2025.py
Writes results/nlmin_calibration_2025/ (daily table, events, summary JSON, figure).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

import build_grid_scenario as bgs

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TZ = "Asia/Colombo"
DISPATCHABLE = ["coal_mw", "oil_ceb_mw", "oil_ipp_mw", "major_hydro_mw"]
BLACKOUT = pd.Timestamp("2025-02-09")
NASA_2025 = {s: f"data/processed/solar/nasa_power_{s}_20241231_20260101_utc.csv"
             for s in ("colombo", "hambantota", "jaffna")}


# --------------------------------------------------------------------------- #
# Hourly observed frame
# --------------------------------------------------------------------------- #

def hourly_observed(dispatch_15min: Path) -> pd.DataFrame:
    """Hourly means of metered solar and dispatchable output; complete hours only.

    An hour is kept when all four of its intervals are present and unflagged,
    the same rule as the 2024 hourly series. Nothing is imputed.
    """
    d = pd.read_csv(dispatch_15min)
    d.index = pd.to_datetime(d["interval_start_local"], utc=True).dt.tz_convert(TZ)
    d["dispatchable_mw"] = d[DISPATCHABLE].sum(axis=1)
    d["ok"] = d["interval_quality_status"] == "no_interval_flags"
    h = d[["solar_mw", "dispatchable_mw"]].where(d["ok"]).resample("h").mean()
    n_ok = d["ok"].resample("h").sum()
    return h[n_ok == 4]


def irradiance(site_paths: dict, hours: pd.DatetimeIndex) -> pd.Series:
    """Mean of the sites' irradiance on local clock hours (same alignment as 2024)."""
    years = sorted(set(hours.year))
    parts = []
    for y in years:
        shape, _ = bgs.solar_shape(site_paths, y)
        parts.append(shape)
    return pd.concat(parts).reindex(hours)


# --------------------------------------------------------------------------- #
# Daily table
# --------------------------------------------------------------------------- #

def low_demand_days(days: pd.DatetimeIndex) -> pd.Series:
    """Weekend or Sri Lankan public holiday."""
    import holidays
    hol = holidays.country_holidays("LK", years=sorted(set(days.year)), language="en_US")
    return pd.Series([d.dayofweek >= 5 or d.date() in hol for d in days], index=days)


def daily_table(h: pd.DataFrame, ghi: pd.Series, window=(10, 14), ref_days: int = 7,
                min_hours: int = 3) -> pd.DataFrame:
    """Per-day midday dispatchable output and clip index of metered grid solar.

    clip_index = midday yield / median yield of ordinary weekdays within
    +/- ref_days (the day itself excluded). A local reference follows capacity
    additions; using only ordinary weekdays keeps weekend curtailment out of it.
    """
    x = h.assign(ghi=ghi)
    x = x[(x.index.hour >= window[0]) & (x.index.hour < window[1])]
    day = x.index.normalize().tz_localize(None)
    g = x.groupby(day)
    t = pd.DataFrame({
        "midday_hours": g.size(),
        "dispatchable_min_mw": g["dispatchable_mw"].min(),
        "dispatchable_mean_mw": g["dispatchable_mw"].mean(),
        "solar_mean_mw": g["solar_mw"].mean(),
        "ghi_mean_w_m2": g["ghi"].mean(),
    })
    t = t[t["midday_hours"] >= min_hours]
    t.index.name = "date"
    t["weekday"] = t.index.day_name().str[:3]
    t["low_demand_day"] = low_demand_days(t.index)
    t["system_event"] = (t.index == BLACKOUT) | (t["dispatchable_min_mw"] < 100)
    t["yield_mw_per_kw_m2"] = t["solar_mean_mw"] / t["ghi_mean_w_m2"] * 1000
    ordinary = t[~t["low_demand_day"] & ~t["system_event"]]["yield_mw_per_kw_m2"]
    ref = []
    for d in t.index:
        near = ordinary[(abs((ordinary.index - d).days) <= ref_days) & (ordinary.index != d)]
        ref.append(near.median() if len(near) >= 3 else np.nan)
    t["reference_yield"] = ref
    t["clip_index"] = (t["yield_mw_per_kw_m2"] / t["reference_yield"]).round(3)
    t["post_blackout"] = t.index > BLACKOUT
    return t


def flag_held_back(t: pd.DataFrame, max_clip: float = 0.75, min_ghi: float = 700.0) -> pd.Series:
    """Clear midday, metered grid solar well below its local reference."""
    return (t["clip_index"] < max_clip) & (t["ghi_mean_w_m2"] >= min_ghi) & ~t["system_event"]


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #

def load_events(path: Path) -> pd.DataFrame:
    ev = pd.read_csv(path, dtype=str).fillna("")
    for c in ("date_start", "date_end"):
        ev[c] = pd.to_datetime(ev[c])
    ev["verified"] = ev["verified_by_student"].str.strip().str.lower().eq("yes")
    return ev


def event_floors(ev: pd.DataFrame, h: pd.DataFrame, t: pd.DataFrame, window=(10, 14)) -> pd.DataFrame:
    """Dispatchable output held during each event day's curtailment hours."""
    rows = []
    covered = set(t.index)
    for _, e in ev.iterrows():
        for d in pd.date_range(e["date_start"], e["date_end"], freq="D"):
            lo = int(e["hour_start_local"]) if e["hour_start_local"] else window[0]
            hi = int(e["hour_end_local"]) if e["hour_end_local"] else window[1]
            row = {"event_id": e["event_id"], "date": d.date(), "verified": bool(e["verified"]),
                   "hours": f"{lo:02d}-{hi:02d}", "in_pucsl_coverage": d in covered}
            if d in covered:
                day = h.loc[str(d.date())]
                day = day[(day.index.hour >= lo) & (day.index.hour < hi)]
                row.update(revealed_floor_min_mw=round(float(day["dispatchable_mw"].min()), 0),
                           revealed_floor_mean_mw=round(float(day["dispatchable_mw"].mean()), 0),
                           pucsl_clip_index=t.loc[d, "clip_index"],
                           pucsl_flags_held_back=bool(t.loc[d, "held_back"]))
            rows.append(row)
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# Model consequence
# --------------------------------------------------------------------------- #

def scenario_risk(cfg: dict, nlmin_values: list[float], year: int = 2025) -> list[dict]:
    """Risk in scenario year `year` (2024 weather) at each NLmin, by month and day type."""
    import run_experiments as rx
    base = rx.load_base(cfg)
    complete = base["hour_status"] == "complete"
    out = []
    for v in nlmin_values:
        s = bgs.scenario_signal(base, **bgs.scenario_kwargs(cfg, year, nlmin_mw=v))[complete]
        risk = s["curtailment_risk_mw"]
        by_day = risk.groupby(s.index.normalize()).sum()
        days = by_day[by_day > 0].index.tz_localize(None)
        low = low_demand_days(days) if len(days) else pd.Series(dtype=bool)
        out.append({"nlmin_mw": v, "scenario_year": year,
                    "risk_hours": int((risk > 0).sum()),
                    "risk_energy_gwh": round(float(risk.sum() / 1000), 2),
                    "risk_days": int(len(days)),
                    "risk_days_low_demand": int(low.sum()),
                    "risk_days_by_month": {int(m): int(n) for m, n in
                                           pd.Series(days.month).value_counts().sort_index().items()}})
    return out


# --------------------------------------------------------------------------- #
# Figure
# --------------------------------------------------------------------------- #

def plot_floor(t: pd.DataFrame, ev_floors: pd.DataFrame, nlmin: float, path: Path) -> None:
    import matplotlib.pyplot as plt
    import run_experiments as rx
    x = t[~t["system_event"]]
    fig, ax = plt.subplots(figsize=(10, 5))
    rx._style(ax)
    for low, color, label in ((False, "#a3a29e", "Ordinary weekday"),
                              (True, rx.COLORS["uncontrolled"], "Weekend or public holiday")):
        p = x[x["low_demand_day"] == low]
        ax.scatter(p.index, p["dispatchable_min_mw"], s=40, color=color, edgecolor="white",
                   linewidth=1, label=label, zorder=3)
    hb = x[x["held_back"]]
    ax.scatter(hb.index, hb["dispatchable_min_mw"], s=170, facecolor="none",
               edgecolor=rx.COLORS["curtailment_aware"], linewidth=2,
               label="Grid solar held back (PUCSL meter)", zorder=2)
    if len(ev_floors) and "revealed_floor_min_mw" in ev_floors:
        e = ev_floors.dropna(subset=["revealed_floor_min_mw"])
        e_days = pd.to_datetime(e["date"])
        ax.scatter(e_days, t.loc[e_days, "dispatchable_min_mw"], s=300, facecolor="none",
                   edgecolor=rx.COLORS["solar_following"], linewidth=2,
                   label="Reported curtailment (see events file)", zorder=2)
    ax.axhline(nlmin, color=rx.INK_2, linestyle="--", linewidth=1.2)
    ax.text(x.index.min(), nlmin + 15, f"Central NLmin {nlmin:.0f} MW", fontsize=8.5, color=rx.INK_2)
    ax.axvline(BLACKOUT, color=rx.INK_2, linewidth=1)
    ax.text(BLACKOUT, ax.get_ylim()[1], " 9 Feb blackout", fontsize=8.5, color=rx.INK_2, va="top")
    ax.set_ylabel("Lowest dispatchable output, 10:00-14:00 (MW)", color=rx.INK_2)
    ax.set_title("Dispatchable output held at midday, 2025 (coal + oil + major hydro, PUCSL)",
                 loc="left", color=rx.INK, fontsize=11, pad=34)
    # Above the plot: the lowest points (the evidence) sit where a corner legend would go.
    ax.legend(frameon=False, fontsize=8.5, loc="lower left", bbox_to_anchor=(0, 1.0), ncol=4,
              borderaxespad=0.3, handletextpad=0.3, columnspacing=1.2)
    fig.text(0.01, 0.01, "Observed operation, PUCSL 15-minute dispatch averaged to complete hours. "
             "Blackout day omitted.", fontsize=7.5, color=rx.INK_2)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(path, dpi=160)
    plt.close(fig)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=bgs.DEFAULT_CONFIG)
    ap.add_argument("--dispatch", type=Path,
                    default=PROJECT_ROOT / "data/processed/grid/pucsl_2025_consolidated_dispatch_15min.csv")
    ap.add_argument("--events", type=Path, default=PROJECT_ROOT / "docs/known_curtailment_events_2025.csv")
    ap.add_argument("--max-clip", type=float, default=0.75)
    ap.add_argument("--min-ghi", type=float, default=700.0)
    ap.add_argument("--outdir", type=Path, default=PROJECT_ROOT / "results/nlmin_calibration_2025")
    args = ap.parse_args()

    cfg = bgs.load_config(args.config)
    h = hourly_observed(args.dispatch)
    t = daily_table(h, irradiance(NASA_2025, h.index))
    t["held_back"] = flag_held_back(t, args.max_clip, args.min_ghi)
    ev = load_events(args.events)
    floors = event_floors(ev, h, t)

    ok = t[~t["system_event"]]
    low = ok[ok["low_demand_day"]]
    pre, post = low[~low["post_blackout"]], low[low["post_blackout"]]
    held = ok[ok["held_back"]]
    in_cov = floors[floors["in_pucsl_coverage"]] if len(floors) else floors
    verified_in_cov = in_cov[in_cov["verified"]] if len(in_cov) else in_cov
    revealed = in_cov["revealed_floor_mean_mw"].tolist() if len(in_cov) else []
    candidates = sorted({round(v, -1) for v in revealed + held["dispatchable_mean_mw"].tolist()})
    nlmin_c = float(cfg["central"]["nlmin_mw"])
    summary = {
        "status": "Observed 2025 operation (PUCSL), Jan to mid-Mar only until Apr-Dec workbooks are added",
        "coverage": [str(t.index.min().date()), str(t.index.max().date())],
        "days_in_table": int(len(t)), "system_event_days_excluded": [str(d.date()) for d in t.index[t["system_event"]]],
        "low_demand_midday_dispatchable_min_mw": {
            "pre_blackout": {"lowest": round(float(pre["dispatchable_min_mw"].min()), 0),
                             "median": round(float(pre["dispatchable_min_mw"].median()), 0), "days": int(len(pre))},
            "post_blackout": {"lowest": round(float(post["dispatchable_min_mw"].min()), 0),
                              "median": round(float(post["dispatchable_min_mw"].median()), 0), "days": int(len(post))},
        },
        "pucsl_held_back_days": [{"date": str(d.date()), "weekday": r["weekday"],
                                  "clip_index": r["clip_index"], "ghi_mean_w_m2": round(r["ghi_mean_w_m2"], 0),
                                  "dispatchable_mean_mw": round(r["dispatchable_mean_mw"], 0),
                                  "documented": bool(len(floors) and (floors["date"] == d.date()).any())}
                                 for d, r in held.iterrows()],
        "documented_events": floors.to_dict(orient="records"),
        "events_outside_pucsl_coverage": sorted({e for e, c in zip(floors.get("event_id", []),
                                                                     floors.get("in_pucsl_coverage", []))
                                                 if not c}),
        "recall_of_pucsl_detector_on_verified_events": (
            round(float(verified_in_cov["pucsl_flags_held_back"].mean()), 3) if len(verified_in_cov) else None),
        "recall_note": "PUCSL excludes embedded plants, so cuts to them leave no trace in its solar column; "
                       "the revealed floor (dispatchable output) is the measurement, not this detector. "
                       "Precision is not computed: no report does not mean no curtailment.",
        "thresholds": {"max_clip_index": args.max_clip, "min_ghi_w_m2": args.min_ghi,
                       "window_local": "10:00-14:00", "reference": "median yield of ordinary weekdays within +/-7 days"},
        "scenario_2025_risk_by_nlmin": scenario_risk(cfg, [nlmin_c] + [c for c in candidates if c != nlmin_c]),
    }
    args.outdir.mkdir(parents=True, exist_ok=True)
    t.round(2).to_csv(args.outdir / "daily_midday_operation_2025.csv")
    floors.to_csv(args.outdir / "event_revealed_floors.csv", index=False)
    (args.outdir / "summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    plot_floor(t, floors, nlmin_c, args.outdir / "revealed_floor_2025.png")
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
