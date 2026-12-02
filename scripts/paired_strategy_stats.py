"""Paired comparison of charging strategies across risk days (SO5 inference).

Every strategy is solved on the same sessions and grid hours, so days are
paired observations. For each pair of strategies (A vs B) and each day the
difference d = absorbed_A - absorbed_B (MWh) is taken, and the script reports:

    wins / ties / losses   |d| <= --tie-mwh counts as a tie (solver-level noise)
    sign test              exact two-sided binomial test on the non-tied days
    Wilcoxon signed-rank   two-sided, ties dropped (zero_method="wilcox");
                           None when fewer than 2 non-tied days
    bootstrap 95% CI       of the mean daily difference (percentile, seeded);
                           with few non-zero days it is shown but not meaningful
    top_day_share          share of the total difference from the single
                           largest day (1.0 = one day carries everything)

It also reports, per strategy, the share of each day's risk energy absorbed
and the Spearman correlation of that share with the day's risk energy, and
draws that relationship (absorbed share against daily risk, log x).

Input is an so5_risk_days_by_day.csv written by run_experiments.py. Several
inputs (e.g. scenario years) are analysed separately, never pooled: they
reuse the same 2024 weather days, so pooling would double-count them.

Usage
    .venv\\Scripts\\python.exe scripts\\paired_strategy_stats.py results\\experiments\\so5_risk_days_by_day.csv
    .venv\\Scripts\\python.exe scripts\\paired_strategy_stats.py a.csv b.csv --label 2028 --label 2030
Writes <input folder>/paired_strategy_stats.json, absorbed_share_by_day.csv and
figures/absorbed_share_vs_risk.png next to each input.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

DEFAULT_PAIRS = [("curtailment_aware", "solar_following"),
                 ("curtailment_aware", "uncontrolled"),
                 ("solar_following", "uncontrolled")]
SHARE_STRATEGIES = ["uncontrolled", "solar_following", "curtailment_aware"]


def paired_test(a: pd.Series, b: pd.Series, tie_mwh: float = 0.05,
                n_boot: int = 10_000, seed: int = 0) -> dict:
    """Paired statistics of a - b over the same days."""
    d = (a - b).astype(float).to_numpy()
    if len(d) == 0:
        raise ValueError("no days to compare")
    nonzero = d[np.abs(d) > tie_mwh]
    wins, losses = int((nonzero > 0).sum()), int((nonzero < 0).sum())
    sign_p = float(stats.binomtest(wins, wins + losses, 0.5).pvalue) if wins + losses else 1.0
    wilcoxon_p = (float(stats.wilcoxon(nonzero, zero_method="wilcox").pvalue)
                  if len(nonzero) >= 2 else None)
    rng = np.random.default_rng(seed)
    boot = d[rng.integers(0, len(d), size=(n_boot, len(d)))].mean(axis=1)
    lo, hi = np.percentile(boot, [2.5, 97.5])
    total = float(d.sum())
    top = float(np.abs(d).max())
    return {
        "days": int(len(d)), "wins": wins, "ties": int(len(d) - wins - losses), "losses": losses,
        "total_diff_mwh": round(total, 2),
        "mean_diff_mwh": round(float(d.mean()), 3),
        "median_diff_nontied_mwh": round(float(np.median(nonzero)), 2) if len(nonzero) else None,
        "sign_test_p": round(sign_p, 4),
        "wilcoxon_p": round(wilcoxon_p, 4) if wilcoxon_p is not None else None,
        "bootstrap_ci95_mean_mwh": [round(float(lo), 2), round(float(hi), 2)],
        "bootstrap_ci_meaningful": bool(len(nonzero) >= 5),
        "top_day_share_of_abs_diff": round(top / float(np.abs(d).sum()), 3) if np.abs(d).sum() else None,
        "tie_tolerance_mwh": tie_mwh,
    }


def absorbed_share(by_day: pd.DataFrame, strategies=SHARE_STRATEGIES) -> pd.DataFrame:
    """Share of each day's risk energy absorbed by each strategy (0-1)."""
    risk = by_day["risk_mwh"]
    if (risk <= 0).any():
        raise ValueError("risk-day table contains a day without risk")
    out = pd.DataFrame({"risk_mwh": risk})
    for s in strategies:
        if s in by_day:
            out[s] = (by_day[s] / risk).round(4)
    return out


def share_summary(share: pd.DataFrame, by_day: pd.DataFrame) -> dict:
    """Pooled share and its rank correlation with daily risk energy, per strategy."""
    out = {}
    for s in share.columns.drop("risk_mwh"):
        rho = stats.spearmanr(share["risk_mwh"], share[s]) if len(share) >= 3 else None
        out[s] = {"absorbed_mwh": round(float(by_day[s].sum()), 1),
                  "risk_mwh": round(float(by_day["risk_mwh"].sum()), 1),
                  "pooled_share": round(float(by_day[s].sum() / by_day["risk_mwh"].sum()), 4),
                  "median_daily_share": round(float(share[s].median()), 4),
                  "spearman_share_vs_risk": round(float(rho.statistic), 3) if rho else None,
                  "spearman_p": round(float(rho.pvalue), 4) if rho else None}
    return out


def plot_share(share: pd.DataFrame, label: str, path: Path) -> None:
    import matplotlib.pyplot as plt
    import run_experiments as rx
    fig, ax = plt.subplots(figsize=(8, 5))
    rx._style(ax)
    ax.grid(axis="x", color=rx.GRID, linewidth=0.8)
    # Solar-following is a ring drawn under the dots: where it ties with
    # curtailment-aware the green dot sits inside the orange ring instead of hiding it.
    for s in [c for c in SHARE_STRATEGIES if c in share]:
        if s == "solar_following":
            ax.scatter(share["risk_mwh"], 100 * share[s], s=190, facecolor="none",
                       edgecolor=rx.COLORS[s], linewidth=2, label=rx.LABELS[s], zorder=2)
        else:
            ax.scatter(share["risk_mwh"], 100 * share[s], s=64, color=rx.COLORS[s],
                       edgecolor="white", linewidth=1.5, label=rx.LABELS[s], zorder=3)
    ax.text(0, 1.01, "Dot inside a ring: curtailment-aware and solar-following tie that day",
            transform=ax.transAxes, fontsize=8.5, color=rx.INK_2, va="bottom")
    ax.set_xscale("log")
    ax.set_ylim(0, 105)
    ax.set_xlabel("Curtailment risk energy on the day (MWh, log scale)", color=rx.INK_2)
    ax.set_ylabel("Share of the day's risk absorbed (%)", color=rx.INK_2)
    ax.set_title(f"EV charging absorbs small risk days, not large ones ({label})",
                 loc="left", color=rx.INK, fontsize=11, pad=20)
    ax.legend(frameon=False, fontsize=8.5, loc="upper right")
    fig.text(0.01, 0.01, "Inferred scenario signal. Per the session volume of the run; "
             "session distribution uncalibrated (synthetic_parametric_uncalibrated).",
             fontsize=7.5, color=rx.INK_2)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(path, dpi=160)
    plt.close(fig)


def analyse(path: Path, label: str, pairs, tie_mwh: float, figure: bool = True) -> dict:
    by_day = pd.read_csv(path, index_col="day")
    result = {"input": str(path), "label": label, "pairs": {}}
    for a, b in pairs:
        if a in by_day and b in by_day:
            result["pairs"][f"{a} vs {b}"] = paired_test(by_day[a], by_day[b], tie_mwh)
    share = absorbed_share(by_day)
    result["absorbed_share"] = share_summary(share, by_day)
    out = path.parent
    share.to_csv(out / "absorbed_share_by_day.csv")
    (out / "paired_strategy_stats.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    if figure:
        (out / "figures").mkdir(exist_ok=True)
        plot_share(share, label, out / "figures/absorbed_share_vs_risk.png")
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("by_day_csv", type=Path, nargs="+")
    ap.add_argument("--label", action="append", help="one per input, e.g. the scenario year")
    ap.add_argument("--tie-mwh", type=float, default=0.05)
    ap.add_argument("--no-figure", action="store_true")
    args = ap.parse_args()
    labels = args.label or [p.parent.name for p in args.by_day_csv]
    if len(labels) != len(args.by_day_csv):
        raise SystemExit("give one --label per input")
    for path, label in zip(args.by_day_csv, labels):
        r = analyse(path, label, DEFAULT_PAIRS, args.tie_mwh, not args.no_figure)
        print(f"\n== {label}  ({path})")
        rows = pd.DataFrame(r["pairs"]).T[["days", "wins", "ties", "losses", "total_diff_mwh",
                                           "sign_test_p", "wilcoxon_p", "bootstrap_ci95_mean_mwh",
                                           "top_day_share_of_abs_diff"]]
        print(rows.to_string())
        print(pd.DataFrame(r["absorbed_share"]).T.to_string())


if __name__ == "__main__":
    main()
