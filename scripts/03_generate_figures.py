#!/usr/bin/env python3
"""
Deterministic 300-DPI Publication Figures & 1-Page Executive Infographic
========================================================================
Generates strictly deterministic (0 generative-AI visuals, PNAS #3 compliant)
300-DPI PNG figures directly from verified data/processed/ CSV and JSON files:
  1. figures/fig1_overtime_spline_inflection.png
  2. figures/fig2_scale_divergence_493110_vs_31_33.png
  3. figures/fig3_ein_djtr_substitution_and_truncation.png
  4. local/handoffs/OSHA_ITA_1Page_Infographic_300dpi.png

Usage:
    python scripts/03_generate_figures.py
    python scripts/03_generate_figures.py --zenodo-doi "10.5281/zenodo.XXXXXXX"
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROC = PROJECT_ROOT / "data" / "processed"
FIGS = PROJECT_ROOT / "figures"
HANDOFFS = PROJECT_ROOT / "local" / "handoffs"
RUN01_AUDIT = PROJECT_ROOT / "workbench_exports" / "runs" / "RUN-20261224-01" / "audit_report.json"

# Colorblind-safe publication palette (Okabe-Ito inspired)
NAVY = "#0B3C5D"
VERMILION = "#D95F02"
TEAL = "#1B9E77"
SLATE = "#4A5568"
LIGHT_BG = "#F8FAFC"
CRIMSON = "#B91C1C"
GOLD = "#D97706"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["DejaVu Sans", "Segoe UI", "Arial"],
    "axes.edgecolor": "#CBD5E1",
    "axes.linewidth": 0.9,
    "grid.color": "#E2E8F0",
    "grid.linewidth": 0.7,
    "figure.facecolor": "white",
    "axes.facecolor": "white",
})


def style_ax(ax: plt.Axes) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, linestyle="--", alpha=0.65, zorder=0)
    ax.tick_params(colors="#1E293B", labelsize=9.5)


def make_fig1(model_summary: dict, stress: dict) -> None:
    """Figure 1: 4-Knot Annual Overtime Splines (H2) + Kronmal OLS / Lagged / H5 Thermal Contrast."""
    df_c = pd.read_csv(PROC / "fig1_spline_curve_data.csv")
    df_c = df_c[(df_c["outcome"] == "total_dafw_cases") & (df_c["hours_per_worker"] <= 3200)].copy()

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.4, 6.1), dpi=300)
    fig.subplots_adjust(wspace=0.52, top=0.84, bottom=0.14)

    # Panel A: 4-Knot RCS NB2 Splines
    sector_styles = [
        ("NAICS_31_33", "Manufacturing (NAICS 31–33; n=472,694)", NAVY, "-", 2.3),
        ("NAICS_493110", "General Warehousing (NAICS 493110; n=48,224)", VERMILION, "-", 2.3),
        ("NAICS_238", "Specialty Trades (NAICS 238; n=143,728)", TEAL, "--", 2.0),
    ]
    for sec, lbl, col, ls, lw in sector_styles:
        sub = df_c[df_c["sector"] == sec].sort_values("hours_per_worker")
        ax1.plot(sub["hours_per_worker"], sub["irr_vs_2000h"], label=lbl, color=col, linestyle=ls, linewidth=lw, zorder=4)
        ax1.fill_between(sub["hours_per_worker"], sub["ci95_lo"], sub["ci95_hi"], color=col, alpha=0.12, zorder=3)

    for k in (1800, 2000, 2250, 2500):
        ax1.axvline(k, color="#94A3B8", linestyle=":", linewidth=1.0, zorder=1)
    ax1.axhline(1.0, color="#334155", linestyle="-.", linewidth=0.9, alpha=0.7, zorder=2)

    ax1.annotate(
        "Convex curvature >2,250h\nMfg: +6.7% (p=5.9e-15)\nWhse: +14.9% (p=1.5e-4)\nTrades: +5.0% (p=0.013)",
        xy=(2450, 0.85), xytext=(2380, 1.15),
        fontsize=8.3, color="#0F172A",
        bbox=dict(boxstyle="round,pad=0.4", facecolor="#FFF7ED", edgecolor=VERMILION, lw=0.9),
        arrowprops=dict(arrowstyle="->", color=VERMILION, lw=1.1),
    )
    ax1.text(1430, 0.72, "Low-H/E selection &\nworkforce churn dilution", fontsize=8.2, color=SLATE, style="italic")
    ax1.set_title("A. 4-Knot Restricted Cubic Spline NB2 DAFW Curves (Ref = 2,000h)", fontsize=10.8, fontweight="bold", color="#0F172A", pad=10)
    ax1.set_xlabel("Annual Hours per Employee (H/E, excl. exact 2,000h defaults)", fontsize=9.8, fontweight="bold", color="#1E293B")
    ax1.set_ylabel("DAFW Incidence Rate Ratio (vs. 2,000 hrs/yr)", fontsize=9.8, fontweight="bold", color="#1E293B")
    ax1.set_xlim(1400, 3200)
    ax1.set_ylim(0.66, 1.46)
    style_ax(ax1)
    ax1.legend(loc="upper right", fontsize=8.0, frameon=True, facecolor="white", framealpha=0.95)

    # Panel B: Methodological Comparison (H2 Curvature, S2 Lagged Curvature, H5 Indoor Summer-OT Surge, H2b Shift-Tail Null)
    kv = model_summary["key_hypothesis_results"]
    s2_map = {m["model_id"]: m for m in stress["S2_h2_lagged_overtime_spline"]["models"] if m["term"] == "lag_curvature_above_2250"}
    h5_any = next(
        r for r in pd.read_csv(PROC / "econometric_sensitivity_grid.csv").to_dict("records")
        if r["model_id"] == "H5_CondFEPois_Indoor_Mfg_and_493110_afternoon_cases_AnyStateHeatRule" and r["exp_est"] > 1.05
    )

    items = [
        ("H2 Curvature (>2,250h)\nMfg 31–33 (NB2)", kv["H2_overtime_spline_and_shift_tail"]["mfg_curvature_above_2250"], NAVY),
        ("S2 Lagged H(t-1)/E(t-1)\nMfg 31–33 (NB2)", s2_map["S2_LaggedSpline_NAICS_31_33"], NAVY),
        ("H2 Curvature (>2,250h)\nWhse 493110 (NB2)", kv["H2_overtime_spline_and_shift_tail"]["wh_493110_curvature_above_2250"], VERMILION),
        ("S2 Lagged H(t-1)/E(t-1)\nWhse 493110 (NB2)", s2_map["S2_LaggedSpline_NAICS_493110"], VERMILION),
        ("H5 Indoor Jul-Aug × High OT\nAfternoon (Estab-Yr FE)", kv["H5_indoor_thermal_overtime_synergy"]["indoor_afternoon_jul_aug_x_ot"], TEAL),
        ("H5 Sensitivity (Any Heat Rule)\nAfternoon (q=0.039)", h5_any, TEAL),
        ("H2b Shift-Tail ≥8.5h (24h FE)\nSevere ≥14d Odds (Null)", kv["H2_overtime_spline_and_shift_tail"]["shift_tail_8p5h_severe14d_pooled"], SLATE),
    ]
    y_pos = np.arange(len(items))[::-1]
    for yp, (lbl, rec, col) in zip(y_pos, items):
        est = float(rec["exp_est"])
        lo = float(rec["exp_ci95_lo"])
        hi = float(rec["exp_ci95_hi"])
        ax2.errorbar(est, yp, xerr=[[est - lo], [hi - est]], fmt="o", color=col, ecolor=col, elinewidth=2.0, capsize=4, markersize=6.8, zorder=4)
        ax2.text(hi + 0.012, yp, f"{est:.3f} (p={rec['p_value']:.1e})" if rec["p_value"] < 0.001 else f"{est:.3f} (p={rec['p_value']:.3f})", va="center", fontsize=8.0, color="#0F172A")

    ax2.axvline(1.0, color=CRIMSON, linestyle="--", linewidth=1.1, zorder=2)
    ax2.set_yticks(y_pos)
    ax2.set_yticklabels([x[0] for x in items], fontsize=8.4)
    ax2.set_xlim(0.88, 1.50)
    ax2.set_ylim(-1.35, 6.55)
    ax2.set_xlabel("Incidence Rate Ratio / Curvature Ratio / Odds Ratio (95% 2-Way Clustered CI)", fontsize=9.2, fontweight="bold", color="#1E293B")
    ax2.set_title("B. Overtime Curvature, Lagged H(t-1) & Indoor Thermal-OT Synergy", fontsize=10.8, fontweight="bold", color="#0F172A", pad=10)
    style_ax(ax2)

    # Kronmal warning callout box cleanly positioned below y=0 error bar
    kd = model_summary["kronmal_ols_ratio_bias_demo_hnc04"]
    ax2.text(
        0.50, 0.025,
        f"HNC-04 Naive OLS Ratio Bias (Banned): Mfg {kd['NAICS_31_33']['naive_ols_dart_slope_per_500h']:.2f}, "
        f"Whse {kd['NAICS_493110']['naive_ols_dart_slope_per_500h']:.2f}, Trades {kd['NAICS_238']['naive_ols_dart_slope_per_500h']:.2f} DART/+500h (p<1e-150)",
        transform=ax2.transAxes, ha="center", va="bottom", fontsize=7.6, color="#7F1D1D",
        bbox=dict(boxstyle="round,pad=0.35", facecolor="#FEF2F2", edgecolor="#FCA5A5", lw=0.8),
    )

    fig.suptitle("Figure 1. Work-Hour Intensity, Lagged Overtime Curvature, and Within-Plant Summer Thermal Synergy (OSHA ITA 2016–2025)", fontsize=12.2, fontweight="bold", color="#0F172A", y=0.96)
    fig.text(0.5, 0.02, "Source: Deterministic DuckDB/Python NB2 & Conditional Estab-Year FE Poisson models on public OSHA ITA CY 2016–2025 Form 300A (N=2,273,973) & CY 2023–2025 Case Detail (N=2,363,810). Two-way clustered SEs (EIN & State×NAICS4).", ha="center", fontsize=8.0, color=SLATE)
    fig.savefig(FIGS / "fig1_overtime_spline_inflection.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2(model_summary: dict, stress: dict) -> None:
    """Figure 2: Mega-Fulfillment Scale Divergence (NAICS 493110 vs NAICS 31-33) & DJTR Share."""
    df2 = pd.read_csv(PROC / "fig2_scale_divergence_data.csv")
    bins_order = ["1_100_to_149", "2_150_to_249", "3_250_to_499", "4_500_to_999", "5_1000_plus"]
    bin_labels = ["100–149", "150–249", "250–499", "500–999", "1,000+"]
    x = np.arange(len(bins_order))

    wh = df2[df2["sector"] == "NAICS_493110"].set_index("size_bin").loc[bins_order]
    mfg = df2[df2["sector"] == "NAICS_31_33"].set_index("size_bin").loc[bins_order]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 6.2), dpi=300)
    fig.subplots_adjust(wspace=0.26, top=0.84, bottom=0.22)

    # Panel A: Overexertion vs Acute Contact across scale
    ax1.plot(x, wh["overexertion_rate_hw"], marker="o", linewidth=2.6, markersize=7.5, color=VERMILION, label="Warehousing 493110: Overexertion & Repetitive (4.19×)")
    ax1.plot(x, wh["acute_contact_rate_hw"], marker="s", linewidth=2.1, markersize=6.5, linestyle="--", color=GOLD, label="Warehousing 493110: Acute Contact/Falls/Transport (flat)")
    ax1.plot(x, mfg["overexertion_rate_hw"], marker="^", linewidth=2.2, markersize=6.5, color=NAVY, label="Manufacturing 31–33: Overexertion & Repetitive")
    ax1.plot(x, mfg["acute_contact_rate_hw"], marker="D", linewidth=2.0, markersize=6.0, linestyle="--", color=TEAL, label="Manufacturing 31–33: Acute Contact/Falls (-45.7%)")

    for xi, val in zip(x, wh["overexertion_rate_hw"]):
        ax1.text(xi, val + 0.14, f"{val:.2f}", ha="center", fontsize=8.4, fontweight="bold", color=VERMILION)
    ax1.text(4, wh["acute_contact_rate_hw"].iloc[-1] + 0.14, f"{wh['acute_contact_rate_hw'].iloc[-1]:.2f}", ha="center", fontsize=8.2, color="#92400E")
    ax1.text(4, mfg["acute_contact_rate_hw"].iloc[-1] + 0.12, f"{mfg['acute_contact_rate_hw'].iloc[-1]:.2f}", ha="center", fontsize=8.2, color=TEAL)

    s1_models = {m["model_id"]: m for m in stress["S1_h3_leave_dominant_ein_out"]["models"] if m["term"] == "ln_emp_x_493110_diff"}
    ax1.annotate(
        f"NB2 Overexertion Divergence:\nFull: IRR=1.482 (p=6.8e-9)\nExcl. Top-1 EIN: IRR={s1_models['S1_Excl_Top1_493110_EIN_Overexertion']['exp_est']:.3f} (p=1.1e-5)\nExcl. Top-3 EINs: IRR={s1_models['S1_Excl_Top3_493110_EINs_Overexertion']['exp_est']:.3f} (p=1.7e-17)",
        xy=(3.0, 2.66), xytext=(0.05, 3.05),
        fontsize=8.0, color="#0F172A",
        bbox=dict(boxstyle="round,pad=0.4", facecolor="#FFF7ED", edgecolor=VERMILION, lw=0.9),
        arrowprops=dict(arrowstyle="->", color=VERMILION, lw=1.1),
    )
    ax1.set_xticks(x)
    ax1.set_xticklabels(bin_labels)
    ax1.set_ylim(0, 4.35)
    ax1.set_xlabel("Establishment Headcount Scale (Annual Average Employees)", fontsize=9.8, fontweight="bold", color="#1E293B")
    ax1.set_ylabel("Hours-Weighted Case Rate per 200,000 Hours", fontsize=9.8, fontweight="bold", color="#1E293B")
    ax1.set_title("A. OIICS Overexertion vs. Acute Trauma Scale Divergence (2023–2024)", fontsize=10.6, fontweight="bold", color="#0F172A", pad=10)
    style_ax(ax1)
    ax1.legend(loc="upper center", bbox_to_anchor=(0.50, -0.17), ncol=2, fontsize=7.8, frameon=True, facecolor="white", framealpha=0.95)

    # Panel B: DJTR / DART Share (%) across scale
    width = 0.36
    b1 = ax2.bar(x - width / 2, wh["djtr_share_pct"], width, color=VERMILION, label="General Warehousing (NAICS 493110)", zorder=3)
    b2 = ax2.bar(x + width / 2, mfg["djtr_share_pct"], width, color=NAVY, label="Manufacturing (NAICS 31–33)", zorder=3)
    for rect in b1:
        h = rect.get_height()
        ax2.text(rect.get_x() + rect.get_width() / 2, h + 1.3, f"{h:.1f}%", ha="center", va="bottom", fontsize=8.3, fontweight="bold", color=VERMILION)
    for rect in b2:
        h = rect.get_height()
        ax2.text(rect.get_x() + rect.get_width() / 2, h + 1.3, f"{h:.1f}%", ha="center", va="bottom", fontsize=8.2, color=NAVY)

    ax2.axhline(50.0, color=SLATE, linestyle=":", linewidth=1.0, zorder=2)
    ax2.annotate(
        "Nearly 4 in 5 lost-time/restricted\ninjuries at 1,000+ hubs routed to DJTR\n(525 plant-yrs; 1.91B work hours)",
        xy=(3.82, 79.0), xytext=(0.10, 67.5),
        fontsize=8.1, color="#0F172A",
        bbox=dict(boxstyle="round,pad=0.38", facecolor="#F0FDF4", edgecolor=TEAL, lw=0.9),
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.1),
    )
    ax2.set_xticks(x)
    ax2.set_xticklabels(bin_labels)
    ax2.set_ylim(0, 96)
    ax2.set_xlabel("Establishment Headcount Scale (Annual Average Employees)", fontsize=9.8, fontweight="bold", color="#1E293B")
    ax2.set_ylabel("Restricted-Duty Share: DJTR / (DAFW + DJTR) (%)", fontsize=9.8, fontweight="bold", color="#1E293B")
    ax2.set_title("B. Restricted-Duty Absorption Share by Establishment Headcount", fontsize=10.6, fontweight="bold", color="#0F172A", pad=10)
    style_ax(ax2)
    ax2.legend(loc="upper left", fontsize=8.2, frameon=True, facecolor="white")

    fig.suptitle("Figure 2. Mega-Fulfillment Scale Divergence: Overexertion Surge, Acute Stability, and 78.7% Restricted-Duty Routing", fontsize=12.0, fontweight="bold", color="#0F172A", y=0.96)
    fig.text(0.5, 0.02, "Source: HNC-01 LEFT JOIN of clean Form 300A (100+ emp, preserving zero-injury plants) to CY 2023–2024 OIICS Case Detail (n=52,879 plant-years). Two-way clustered NB2 models control for H/E, EIN network size, high-confidence SOC mix, NAICS6 & State×Year FE.", ha="center", fontsize=7.9, color=SLATE)
    fig.savefig(FIGS / "fig2_scale_divergence_493110_vs_31_33.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig3(model_summary: dict, stress: dict) -> None:
    """Figure 3: H1 Corporate EIN Duration vs Share + H4 NAICS 238 Simpson's Paradox Falsification."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.2, 6.1), dpi=300)
    fig.subplots_adjust(wspace=0.36, top=0.84, bottom=0.14)

    # Panel A: H1 Multi-Plant EIN Effect (Controlling for Facility Scale & Two-Way EIN Clustering)
    h1 = model_summary["key_hypothesis_results"]["H1_multi_plant_djtr_absorption"]
    s3_map = {m["model_id"]: m for m in stress["S3_h1_combined_180_cap_audit"]["models"]}

    h1_items = [
        ("493110 MSD DJTR Share\n(Frac. Logit, OR)", h1["primary_493110_msd_share"], SLATE),
        ("493110 Acute DJTR Share\n(Frac. Logit, OR)", h1["primary_493110_acute_share"], SLATE),
        ("31–33 MSD DJTR Share\n(Frac. Logit, OR)", h1["primary_31_33_msd_share"], SLATE),
        ("493110 MSD 180d Cap Hit\n(S3 Logit, OR)", s3_map["S3_Logit_Cap180_NAICS_493110"], NAVY),
        ("493110 MSD DJTR Days\n(All Cases, NB2 IRR)", h1["msd_djtr_duration_493110"], VERMILION),
        ("493110 MSD DJTR Days\n(S3 <180d Uncapped, IRR)", s3_map["S3_NB2_UncappedDJTR_NAICS_493110"], VERMILION),
    ]
    yp = np.arange(len(h1_items))[::-1]
    for y_i, (lbl, rec, col) in zip(yp, h1_items):
        est, lo, hi = float(rec["exp_est"]), float(rec["exp_ci95_lo"]), float(rec["exp_ci95_hi"])
        ax1.errorbar(est, y_i, xerr=[[est - lo], [hi - est]], fmt="o", color=col, ecolor=col, elinewidth=2.1, capsize=4, markersize=7.0, zorder=4)
        p_txt = f"p={rec['p_value']:.4f}" if rec["p_value"] < 0.05 else f"p={rec['p_value']:.2f}"
        ax1.text(hi + 0.008, y_i, f"{est:.3f} ({p_txt})", va="center", fontsize=8.2, color="#0F172A", fontweight="bold" if col == VERMILION else "normal")

    ax1.axvline(1.0, color=CRIMSON, linestyle="--", linewidth=1.1, zorder=2)
    ax1.set_yticks(yp)
    ax1.set_yticklabels([x[0] for x in h1_items], fontsize=8.6)
    ax1.set_xlim(0.82, 1.32)
    ax1.set_ylim(-1.35, 5.55)
    ax1.set_xlabel("Effect per +1 Log Corporate Parent Plant Count (95% 2-Way EIN-Clustered CI)", fontsize=9.1, fontweight="bold", color="#1E293B")
    ax1.set_title("A. H1 Corporate EIN Scale: Share Null vs. MSD Duration Extension", fontsize=10.5, fontweight="bold", color="#0F172A", pad=10)
    style_ax(ax1)
    ax1.text(
        0.50, 0.025,
        "Controlling for LN(emp) & EIN clustering: site scale drives DJTR share, while\nmulti-plant EIN scale independently extends MSD restricted days (+2.4%, p=0.0056).",
        transform=ax1.transAxes, ha="center", va="bottom", fontsize=7.8, color="#0F172A",
        bbox=dict(boxstyle="round,pad=0.35", facecolor="#FFF7ED", edgecolor=VERMILION, lw=0.8),
    )

    # Panel B: H4 NAICS 238 Pyramid Truncation — Simpson's Paradox Reversal
    trunc_df = pd.read_csv(PROC / "naics238_pyramid_truncation_priors.csv")
    rec_t = trunc_df[trunc_df["panel_window"] == "Recent_2021_2024_to_2025"].set_index("pyramid_group_t")
    raw_days_rr = float(rec_t.loc["2_Truncated_ZeroColJ_DAFW_t", "dafw_days_per_200k_t1"]) / float(rec_t.loc["3_NonTruncated_ColJ_and_DAFW_t", "dafw_days_per_200k_t1"])
    raw_cases_rr = float(rec_t.loc["2_Truncated_ZeroColJ_DAFW_t", "dafw_rate_hw_t1"]) / float(rec_t.loc["3_NonTruncated_ColJ_and_DAFW_t", "dafw_rate_hw_t1"])
    raw_deaths_rr = float(rec_t.loc["2_Truncated_ZeroColJ_DAFW_t", "deaths_per_100k_fte_t1"]) / float(rec_t.loc["3_NonTruncated_ColJ_and_DAFW_t", "deaths_per_100k_fte_t1"])

    h4 = model_summary["key_hypothesis_results"]["H4_naics238_pyramid_truncation"]
    metrics = ["DAFW Days\n(Year t+1)", "DAFW Cases\n(Year t+1)", "Fatalities\n(Year t+1)"]
    raw_vals = [raw_days_rr, raw_cases_rr, raw_deaths_rr]
    adj_recs = [h4["full_2016_2025_dafw_days_t1"], h4["full_2016_2025_dafw_cases_t1"], h4["full_2016_2025_deaths_t1"]]
    adj_vals = [float(r["exp_est"]) for r in adj_recs]
    adj_lo = [float(r["exp_est"]) - float(r["exp_ci95_lo"]) for r in adj_recs]
    adj_hi = [float(r["exp_ci95_hi"]) - float(r["exp_est"]) for r in adj_recs]

    x2 = np.arange(len(metrics))
    w = 0.35
    bars_raw = ax2.bar(x2 - w / 2, raw_vals, w, color="#CBD5E1", edgecolor=SLATE, linewidth=1.0, label="Unadjusted Descriptive Ratio (Confounded by Small Shop Size)", zorder=3)
    bars_adj = ax2.bar(x2 + w / 2, adj_vals, w, color=NAVY, edgecolor="#082F49", linewidth=1.0, label="Adjusted Count-Offset GLM (LN(emp_t), DART_t, NAICS6 & State×Yr FE)", zorder=3)
    ax2.errorbar(x2 + w / 2, adj_vals, yerr=[adj_lo, adj_hi], fmt="none", ecolor="#0F172A", elinewidth=1.8, capsize=4.5, zorder=5)

    for b in bars_raw:
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + 0.03, f"{h:.2f}×", ha="center", va="bottom", fontsize=8.4, color=SLATE, fontweight="bold")
    for idx_b, (b, r) in enumerate(zip(bars_adj, adj_recs)):
        p_s = "p<1e-13" if r["p_value"] < 1e-13 else f"p={r['p_value']:.2f}"
        if idx_b < 2:
            ax2.text(b.get_x() + b.get_width() / 2, b.get_height() * 0.50, f"{r['exp_est']:.2f}×\n({p_s})", ha="center", va="center", fontsize=8.3, color="white", fontweight="bold", zorder=6)
        else:
            ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + adj_hi[idx_b] + 0.04, f"{r['exp_est']:.2f}×\n({p_s})", ha="center", va="bottom", fontsize=8.1, color=NAVY, fontweight="bold", zorder=6)

    ax2.axhline(1.0, color=CRIMSON, linestyle="--", linewidth=1.1, zorder=4)
    ax2.set_xticks(x2)
    ax2.set_xticklabels(metrics, fontsize=9.2, fontweight="bold")
    ax2.set_ylim(0, 1.92)
    ax2.set_ylabel("Year t+1 Rate Ratio: Zero-Col-J Truncated\nvs. Non-Truncated (DAFW_t ≥ 1)", fontsize=9.0, fontweight="bold", color="#1E293B")
    ax2.set_title("B. H4 NAICS 238 Pyramid Truncation: Simpson's Paradox Falsification", fontsize=10.5, fontweight="bold", color="#0F172A", pad=10)
    style_ax(ax2)
    ax2.legend(loc="upper left", fontsize=7.9, frameon=True, facecolor="white")

    fig.suptitle("Figure 3. Corporate Parent Restricted-Duty Duration (H1) and Specialty-Trade Pyramid Truncation Reversal (H4)", fontsize=12.0, fontweight="bold", color="#0F172A", y=0.96)
    fig.text(0.5, 0.02, "Source: Deterministic Python/DuckDB NB2, Poisson QMLE & Fractional Logit estimates with two-way clustered SEs (EIN & State×NAICS4). H4 panel links 28,859 active-DAFW NAICS 238 contractor pairs via HNC-03 composite facility keys (2016–2025).", ha="center", fontsize=7.9, color=SLATE)
    fig.savefig(FIGS / "fig3_ein_djtr_substitution_and_truncation.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_linkedin_infographic(s1_priors: dict, model_summary: dict, stress: dict, audit: dict, zenodo_doi: str | None) -> None:
    """1-Page 300-DPI Executive LinkedIn Infographic Card."""
    fig = plt.figure(figsize=(10.5, 13.5), dpi=300, facecolor="#F8FAFC")

    # Header Banner
    ax_hdr = fig.add_axes([0.03, 0.87, 0.94, 0.11], facecolor=NAVY)
    ax_hdr.set_xticks([])
    ax_hdr.set_yticks([])
    for s in ax_hdr.spines.values():
        s.set_visible(False)
    ax_hdr.text(0.03, 0.72, "U.S. INDUSTRIAL WORKPLACE INJURY SEVERITY (OSHA ITA 2016–2025)", color="#93C5FD", fontsize=10.5, fontweight="bold")
    ax_hdr.text(0.03, 0.36, "Scale Divergence, Restricted-Duty Routing & Econometric Audit", color="white", fontsize=18.0, fontweight="bold")
    ax_hdr.text(0.03, 0.10, "2,273,973 Clean Form 300A Establishment-Years  •  2,363,810 Form 300/301 Cases  •  996,050 Unique Facilities  •  8 Hard Negative Constraints", color="#E2E8F0", fontsize=9.2)

    # Top KPI Strip (4 cards)
    kpis = [
        ("4.19×", "Overexertion Surge in\n1,000+ Warehouses", "0.88 → 3.67 / 200k hrs\nNB2 Div. p = 6.85e-9", VERMILION),
        ("78.7%", "Restricted-Duty Share\nat 1,000+ Fulfillment", "Nearly 4 in 5 DART cases\nrouted to DJTR light duty", NAVY),
        ("0.836×", "NAICS 238 Truncation\nSimpson's Paradox", "Raw +33.6% reverses after\nsize & DART_t controls", TEAL),
        ("15 / 32", "AI Claims Verified\n(17 Quarantined)", "31/31 Live CrossRef DOIs\n0 Generative-AI Visuals", "#6D28D9"),
    ]
    for i, (big, title, sub, col) in enumerate(kpis):
        ax_k = fig.add_axes([0.03 + i * 0.24, 0.745, 0.22, 0.108], facecolor="white")
        ax_k.set_xticks([])
        ax_k.set_yticks([])
        for sp_k in ax_k.spines.values():
            sp_k.set_edgecolor("#CBD5E1")
            sp_k.set_linewidth(1.0)
        ax_k.add_patch(mpatches.Rectangle((0, 0.90), 1, 0.10, transform=ax_k.transAxes, color=col, clip_on=False))
        ax_k.text(0.5, 0.66, big, ha="center", va="center", fontsize=20, fontweight="bold", color=col)
        ax_k.text(0.5, 0.36, title, ha="center", va="center", fontsize=8.4, fontweight="bold", color="#0F172A")
        ax_k.text(0.5, 0.11, sub, ha="center", va="center", fontsize=7.4, color=SLATE)

    # Middle Left Chart: Scale Divergence (NAICS 493110 vs 31-33)
    df2 = pd.read_csv(PROC / "fig2_scale_divergence_data.csv")
    bins_order = ["1_100_to_149", "2_150_to_249", "3_250_to_499", "4_500_to_999", "5_1000_plus"]
    bin_labels = ["100–149", "150–249", "250–499", "500–999", "1,000+"]
    x = np.arange(len(bins_order))
    wh = df2[df2["sector"] == "NAICS_493110"].set_index("size_bin").loc[bins_order]
    mfg = df2[df2["sector"] == "NAICS_31_33"].set_index("size_bin").loc[bins_order]

    ax_ml = fig.add_axes([0.075, 0.445, 0.375, 0.255], facecolor="white")
    ax_ml.plot(x, wh["overexertion_rate_hw"], marker="o", lw=2.5, color=VERMILION, label="493110 Overexertion")
    ax_ml.plot(x, wh["acute_contact_rate_hw"], marker="s", lw=1.9, ls="--", color=GOLD, label="493110 Acute Contact")
    ax_ml.plot(x, mfg["overexertion_rate_hw"], marker="^", lw=2.0, color=NAVY, label="31–33 Overexertion")
    ax_ml.plot(x, mfg["acute_contact_rate_hw"], marker="D", lw=1.8, ls="--", color=TEAL, label="31–33 Acute Contact")
    ax_ml.set_xticks(x)
    ax_ml.set_xticklabels(bin_labels, fontsize=8.2)
    ax_ml.set_ylabel("Rate / 200,000 Hours", fontsize=8.8, fontweight="bold")
    ax_ml.set_xlabel("Facility Headcount Band (CY 2023–2024 OIICS)", fontsize=8.6, fontweight="bold")
    ax_ml.set_title("1. Mega-Fulfillment Overexertion Divergence (H3)", fontsize=9.8, fontweight="bold", color="#0F172A", pad=8)
    ax_ml.set_ylim(0, 4.25)
    style_ax(ax_ml)
    ax_ml.legend(loc="upper left", fontsize=7.4, frameon=True, facecolor="white")
    ax_ml.text(4, 3.80, "3.67", ha="center", fontsize=8.3, fontweight="bold", color=VERMILION)

    # Middle Right Chart: H4 Simpson's Paradox + H5 Indoor Summer-OT
    ax_mr = fig.add_axes([0.605, 0.445, 0.360, 0.255], facecolor="white")
    h4 = model_summary["key_hypothesis_results"]["H4_naics238_pyramid_truncation"]
    h5 = model_summary["key_hypothesis_results"]["H5_indoor_thermal_overtime_synergy"]
    s1_t3 = next(m for m in stress["S1_h3_leave_dominant_ein_out"]["models"] if m["model_id"] == "S1_Excl_Top3_493110_EINs_Overexertion" and m["term"] == "ln_emp_x_493110_diff")
    s3_u = next(m for m in stress["S3_h1_combined_180_cap_audit"]["models"] if m["model_id"] == "S3_NB2_UncappedDJTR_NAICS_493110")

    f_items = [
        ("H3 Overexertion\n(Excl. Top-3 EINs)", s1_t3, VERMILION),
        ("H5 Indoor\nJul–Aug × OT", h5["indoor_afternoon_jul_aug_x_ot"], TEAL),
        ("H1 Uncapped\nMSD DJTR Days", s3_u, NAVY),
        ("H4 NAICS 238\nDAFW Days", h4["full_2016_2025_dafw_days_t1"], CRIMSON),
    ]
    y_f = np.arange(len(f_items))[::-1]
    for yi, (lbl, rec, col) in zip(y_f, f_items):
        e, lo, hi = float(rec["exp_est"]), float(rec["exp_ci95_lo"]), float(rec["exp_ci95_hi"])
        ax_mr.errorbar(e, yi, xerr=[[e - lo], [hi - e]], fmt="o", color=col, ecolor=col, lw=2.2, capsize=4, markersize=7)
        ax_mr.text(hi + 0.03, yi, f"{e:.2f}×", va="center", fontsize=8.3, fontweight="bold", color=col)
    ax_mr.axvline(1.0, color=SLATE, ls="--", lw=1.0)
    ax_mr.set_yticks(y_f)
    ax_mr.set_yticklabels([x[0] for x in f_items], fontsize=8.2)
    ax_mr.set_xlim(0.70, 2.08)
    ax_mr.set_xlabel("Two-Way Clustered IRR (95% CI)", fontsize=8.6, fontweight="bold")
    ax_mr.set_title("2. Verified Count-Offset GLM Forest Summary", fontsize=10.0, fontweight="bold", color="#0F172A", pad=8)
    style_ax(ax_mr)

    # Bottom Panel 1: 4 Operations & PMP Governance Takeaways
    ax_bl = fig.add_axes([0.03, 0.105, 0.455, 0.285], facecolor="white")
    ax_bl.set_xticks([])
    ax_bl.set_yticks([])
    for sp_b in ax_bl.spines.values():
        sp_b.set_edgecolor("#CBD5E1")
    ax_bl.text(0.04, 0.90, "3. EXECUTIVE OPERATIONS & PMP GOVERNANCE TAKEAWAYS", fontsize=9.2, fontweight="bold", color=NAVY)
    bullets_ops = [
        "• Fulfillment Automation Charters (H3 + S1): Scale economies\n  reduce acute collisions in Manufacturing (-45.7%), but 1,000+\n  warehouses experience a 4.19× overexertion surge (persisting\n  excl. Top-3 corporate EINs, p=1.7e-17). Embed ergonomic pace\n  governors & task rotation directly in WES CapEx KPIs.",
        "• Audit Restricted-Duty Duration, Not Just DAFW (H1 + S3):\n  Mega-hubs route 78.7% of DART cases to DJTR; multi-plant EIN\n  scale extends uncensored MSD restricted duration (p=0.0056).",
        "• Retire Raw TRIR / Zero-Col-J Contractor Screens (H4):\n  Unadjusted NAICS 238 truncation reverses (IRR=0.836) after\n  headcount & DART controls—weight direct hazard controls.",
        "• Summer Q3 Overtime Shift-Timing (H5): Indoor afternoon risk\n  rises +7.6%–8.4% during Jul–Aug overtime surges (Estab-Yr FE).",
    ]
    ax_bl.text(0.04, 0.82, "\n\n".join(bullets_ops), va="top", fontsize=7.9, color="#1E293B", linespacing=1.28)

    # Bottom Panel 2: Audit-Closed Open-Science & CARE Architecture
    ax_br = fig.add_axes([0.515, 0.105, 0.455, 0.285], facecolor="white")
    ax_br.set_xticks([])
    ax_br.set_yticks([])
    for sp_b in ax_br.spines.values():
        sp_b.set_edgecolor("#CBD5E1")
    ax_br.text(0.04, 0.90, "4. AUDIT-CLOSED ENGINEERING & CARE RESPONSIBLE AI GATE", fontsize=9.2, fontweight="bold", color="#6D28D9")
    vc = audit["verdict_counts"]
    bullets_ai = [
        "• Zero-Auth Reproducible Pipeline: Live SHA-256 ingestion of\n  all 10 Form 300A (2016–2025) & 3 Case Detail (2023–2025)\n  federal archives; machine-precision (≤1.7e-8) solver parity vs\n  statsmodels.GLM with two-way EIN & State×NAICS4 SEs.",
        "• Real-World Taxonomy Traps Caught: Year-aware OIICS 2.01\n  → 3.03 Nature code-flip (Nature 12 flipped MSD → Severe\n  Wounds in 2024); 37,060 zero-injury 100+ plants preserved\n  via HNC-01 LEFT JOIN; 14.57% SOC=9999 recoded to NULL.",
        f"• Two-Stage AI Quarantine (RUN-20261224-01, 1,888 sources):\n  {vc['verified']}/{audit['total_claims']} verified | {vc['unsupported_leap']} unsupported leaps | {vc['unverified_id']} unverified blogs\n  | {vc['fabricated_or_refuted']} citation misattribution caught (CLM-18 Vegso/Lee swap).",
        "• Open-Science Standard: 31/31 live HTTP-200 references,\n  5/5 Readiness Linter PASS, 8-Principle CARE + PNAS report.",
    ]
    ax_br.text(0.04, 0.82, "\n\n".join(bullets_ai), va="top", fontsize=7.9, color="#1E293B", linespacing=1.28)

    # Footer
    ax_ft = fig.add_axes([0.03, 0.02, 0.94, 0.065], facecolor="#0F172A")
    ax_ft.set_xticks([])
    ax_ft.set_yticks([])
    for sp_f in ax_ft.spines.values():
        sp_f.set_visible(False)
    doi_txt = f"CERN Zenodo DOI: https://doi.org/{zenodo_doi}" if zenodo_doi else "Open Repository: https://github.com/atcarpen/osha-industrial-injury-severity"
    ax_ft.text(0.025, 0.62, "Author: Aaron Thomas Carpenter, MBA, PMP  —  Independent Researcher, Greenfield, Indiana, USA", color="white", fontsize=9.0, fontweight="bold")
    ax_ft.text(0.025, 0.22, f"ORCID: https://orcid.org/0009-0006-0733-6414   |   {doi_txt}   |   License: MIT / CC-BY-4.0", color="#93C5FD", fontsize=8.0)

    HANDOFFS.mkdir(parents=True, exist_ok=True)
    fig.savefig(HANDOFFS / "OSHA_ITA_1Page_Infographic_300dpi.png", dpi=300)
    plt.close(fig)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate deterministic 300-DPI OSHA ITA manuscript figures & executive infographic.")
    parser.add_argument("--zenodo-doi", default=None, help="Optional minted Zenodo DOI (e.g. 10.5281/zenodo.XXXXXXX) to stamp on infographic.")
    args = parser.parse_args()

    FIGS.mkdir(parents=True, exist_ok=True)
    HANDOFFS.mkdir(parents=True, exist_ok=True)

    s1_priors = json.loads((PROC / "sprint1_empirical_priors_summary.json").read_text(encoding="utf-8"))
    model_summary = json.loads((PROC / "model_results_summary.json").read_text(encoding="utf-8"))
    stress = json.loads((PROC / "run01_reflection_stress_tests.json").read_text(encoding="utf-8"))
    audit = json.loads(RUN01_AUDIT.read_text(encoding="utf-8"))

    make_fig1(model_summary, stress)
    make_fig2(model_summary, stress)
    make_fig3(model_summary, stress)
    make_linkedin_infographic(s1_priors, model_summary, stress, audit, args.zenodo_doi)

    for p in (
        FIGS / "fig1_overtime_spline_inflection.png",
        FIGS / "fig2_scale_divergence_493110_vs_31_33.png",
        FIGS / "fig3_ein_djtr_substitution_and_truncation.png",
        HANDOFFS / "OSHA_ITA_1Page_Infographic_300dpi.png",
    ):
        print(f"  [OK 300-DPI] {p.relative_to(PROJECT_ROOT).as_posix()} ({p.stat().st_size/1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
