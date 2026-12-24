#!/usr/bin/env python3
"""
Co-Scientist Run-01 Reflection Hardening Stress Tests (S1-S3)
=============================================================
Closes the bidirectional Antigravity <-> Co-Scientist RLEF loop by running the
three highest-leverage econometric stress tests surfaced by Run-01 Reflection
critiques (`hardworking-quicksilver-caterpillar`, Ranks #1, #17, #26):

  S1 (H3): Leave-Dominant-EIN-Out & Leave-Top-3-EIN-Out on NAICS 493110 scale
           divergence (tests whether mega-fulfillment overexertion divergence is
           confined to a single mega-retailer or persists industry-wide; zero raw
           EIN strings or company names are printed or persisted).
  S2 (H2): Lagged work-hour intensity H_{t-1}/E_{t-1} 4-knot RCS spline on
           year-t DAFW counts (breaks contemporaneous multiplicative H_obs noise
           flagged by Run-01 Reflection).
  S3 (H1): Combined 180-calendar-day statutory censoring audit (29 CFR 1904.7:
           dafw_num_away + djtr_num_tr >= 180) on MSD cases + uncensored <180d
           djtr_num_tr check.

Usage:
    python scripts/02d_run01_reflection_stress_tests.py
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

np.random.seed(42)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PARQUET_DIR = PROJECT_ROOT / "data" / "raw" / "parquet"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

P_300A = PARQUET_DIR / "summary_300a_clean.parquet"
P_CASE = PARQUET_DIR / "case_detail_clean.parquet"
P_JOIN = PARQUET_DIR / "estab_300a_case_left_joined_2023_2025.parquet"

# Dynamically import tested sparse HDFE GLM engine from 02_econometric_models.py
_spec = importlib.util.spec_from_file_location("econ02", PROJECT_ROOT / "scripts" / "02_econometric_models.py")
econ02 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(econ02)


def run_s1_leave_dominant_ein_out(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """S1: Re-estimate H3 Overexertion & Acute Contact divergence excluding Rank-1 and Top-3 493110 EINs."""
    print("  [S1] H3 Leave-Top-1-EIN-Out & Leave-Top-3-EIN-Out in NAICS 493110 ...")
    df = con.execute(
        f"""
        WITH soc_mix AS (
            SELECT
                establishment_id, filing_year,
                AVG(CASE WHEN LEFT(soc_code_clean, 2) IN ('51', '53') THEN 1.0 ELSE 0.0 END) AS prod_mat_soc_share
            FROM read_parquet('{P_CASE.as_posix()}')
            WHERE is_high_conf_soc
            GROUP BY establishment_id, filing_year
        )
        SELECT
            j.naics6, j.naics4, j.state, j.filing_year, j.ein_clean,
            CAST(j.is_naics_493110 AS INTEGER) AS is_493110,
            j.annual_average_employees, j.ein_plant_count, j.hours_per_worker,
            j.total_hours_worked, j.ln_hours_offset,
            j.cd_overexertion_cases, j.cd_acute_contact_cases,
            j.total_dart_cases, j.total_djtr_cases,
            COALESCE(m.prod_mat_soc_share, 0.5) AS prod_mat_soc_share,
            CAST(m.prod_mat_soc_share IS NOT NULL AS INTEGER) AS has_soc_mix
        FROM read_parquet('{P_JOIN.as_posix()}') j
        LEFT JOIN soc_mix m
          ON j.establishment_id = m.establishment_id AND j.filing_year = m.filing_year
        WHERE j.filing_year IN (2023, 2024)
          AND j.passes_500h_sensitivity AND NOT j.is_exact_2000h
          AND (j.is_naics_493110 OR j.sector_group = 'Manufacturing (NAICS 31-33)');
        """
    ).df()

    wh = df[df["is_493110"] == 1].copy()
    ein_rank = (
        wh[wh["ein_clean"].notna() & (wh["ein_clean"] != "")]
        .groupby("ein_clean", as_index=False)
        .agg(hrs=("total_hours_worked", "sum"), n_sites=("total_hours_worked", "count"))
        .sort_values("hrs", ascending=False)
    )
    top1_eins = set(ein_rank["ein_clean"].head(1).tolist())
    top3_eins = set(ein_rank["ein_clean"].head(3).tolist())

    total_wh_hrs = float(wh["total_hours_worked"].sum())
    mega_wh = wh[wh["annual_average_employees"] >= 1000]
    total_mega_hrs = float(mega_wh["total_hours_worked"].sum())

    concentration = {
        "n_493110_plant_years_total": int(len(wh)),
        "top1_ein_share_of_493110_hours_pct": round(100.0 * float(wh[wh["ein_clean"].isin(top1_eins)]["total_hours_worked"].sum()) / max(total_wh_hrs, 1.0), 2),
        "top3_ein_share_of_493110_hours_pct": round(100.0 * float(wh[wh["ein_clean"].isin(top3_eins)]["total_hours_worked"].sum()) / max(total_wh_hrs, 1.0), 2),
        "top1_ein_share_of_1000plus_hours_pct": round(100.0 * float(mega_wh[mega_wh["ein_clean"].isin(top1_eins)]["total_hours_worked"].sum()) / max(total_mega_hrs, 1.0), 2),
        "top3_ein_share_of_1000plus_hours_pct": round(100.0 * float(mega_wh[mega_wh["ein_clean"].isin(top3_eins)]["total_hours_worked"].sum()) / max(total_mega_hrs, 1.0), 2),
    }

    x_names = ["ln_emp_mfg", "ln_emp_x_493110_diff", "hpw_500", "ln_ein_plants", "prod_mat_soc_share", "has_soc_mix"]
    results: dict[str, Any] = {"anonymized_concentration_shares": concentration, "models": []}

    for excl_tag, excl_set in [
        ("Excl_Top1_493110_EIN", top1_eins),
        ("Excl_Top3_493110_EINs", top3_eins),
    ]:
        sub = df[~((df["is_493110"] == 1) & (df["ein_clean"].isin(excl_set)))].copy()
        le = np.log(sub["annual_average_employees"].to_numpy(dtype=np.float64))
        iw = sub["is_493110"].to_numpy(dtype=np.float64)
        X = np.column_stack([
            le, le * iw,
            (sub["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
            np.log(sub["ein_plant_count"].to_numpy(dtype=np.float64)),
            sub["prod_mat_soc_share"].to_numpy(dtype=np.float64),
            sub["has_soc_mix"].to_numpy(dtype=np.float64),
        ])
        c1, c2 = econ02.make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr]
        off = sub["ln_hours_offset"].to_numpy(dtype=np.float64)

        for y_col, tag in [("cd_overexertion_cases", "Overexertion"), ("cd_acute_contact_cases", "AcuteContact")]:
            res = econ02.fit_sparse_hdfe_glm(sub[y_col].to_numpy(dtype=np.float64), X, x_names, fe_list, c1, c2, offset=off, family="nb2")
            results["models"].append(econ02.extract_term(res, "ln_emp_x_493110_diff", "S1_H3", f"S1_{excl_tag}_{tag}", y_col, excl_tag, "Divergence_IRR"))
            results["models"].append(econ02.linear_contrast(res, np.array([1.0, 1.0, 0.0, 0.0, 0.0, 0.0]), "S1_H3", f"S1_{excl_tag}_{tag}", y_col, excl_tag, "ln_emp_493110_total", "Elasticity_IRR"))

    return results


def run_s2_lagged_overtime_spline(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """S2: Lagged H_{t-1}/E_{t-1} 4-knot RCS spline predicting year-t DAFW counts (decouples H_obs noise)."""
    print("  [S2] H2 Lagged H_{t-1}/E_{t-1} 4-knot RCS spline (stable workforce plants) ...")
    df = con.execute(
        f"""
        WITH base AS (
            SELECT
                composite_facility_key, filing_year,
                CASE
                    WHEN is_naics_493110 THEN 'NAICS_493110'
                    WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 'NAICS_31_33'
                    WHEN sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 'NAICS_238'
                END AS sec,
                ANY_VALUE(naics6) AS naics6,
                ANY_VALUE(naics4) AS naics4,
                ANY_VALUE(state) AS state,
                ANY_VALUE(ein_clean) AS ein_clean,
                MAX(ein_plant_count) AS ein_plant_count,
                SUM(annual_average_employees) AS emp,
                SUM(total_hours_worked) AS hrs,
                SUM(total_dafw_cases) AS dafw_cases,
                SUM(total_dafw_days) AS dafw_days,
                BOOL_AND(passes_500h_sensitivity) AS ok_500h,
                BOOL_OR(is_exact_2000h) AS any_2000h
            FROM read_parquet('{P_300A.as_posix()}')
            WHERE is_naics_493110 OR sector_group IN ('Manufacturing (NAICS 31-33)', 'Specialty Trade Contractors (NAICS 238)')
            GROUP BY composite_facility_key, filing_year, sec
        )
        SELECT
            t.sec, t.naics6, t.naics4, t.state, t.filing_year, t.ein_clean,
            t.ein_plant_count, t.emp, t.hrs, LN(CAST(t.hrs AS DOUBLE)) AS ln_hrs_t,
            t.dafw_cases, t.dafw_days,
            CAST(tm1.hrs AS DOUBLE) / NULLIF(tm1.emp, 0) AS hpw_lag1
        FROM base t
        INNER JOIN base tm1
          ON t.composite_facility_key = tm1.composite_facility_key
         AND t.sec = tm1.sec
         AND tm1.filing_year = t.filing_year - 1
        WHERE t.ok_500h AND tm1.ok_500h
          AND NOT t.any_2000h AND NOT tm1.any_2000h
          AND ABS(LN(CAST(t.emp AS DOUBLE) / NULLIF(CAST(tm1.emp AS DOUBLE), 0))) <= LN(1.25)
          AND (CAST(tm1.hrs AS DOUBLE) / NULLIF(tm1.emp, 0)) BETWEEN 500.0 AND 4500.0;
        """
    ).df()

    B_1800 = econ02.harrell_rcs_basis(np.array([1800.0]))[0]
    B_2000 = econ02.harrell_rcs_basis(np.array([2000.0]))[0]
    B_2250 = econ02.harrell_rcs_basis(np.array([2250.0]))[0]
    B_2500 = econ02.harrell_rcs_basis(np.array([2500.0]))[0]
    B_2750 = econ02.harrell_rcs_basis(np.array([2750.0]))[0]
    B_3000 = econ02.harrell_rcs_basis(np.array([3000.0]))[0]
    w_curv_3 = (B_2750 - B_2250) / 2.0 - (B_2250 - B_1800) / 1.8
    w_3000_2000 = B_3000 - B_2000
    w_2500_2000 = B_2500 - B_2000

    models = []
    for sec in ("NAICS_31_33", "NAICS_493110", "NAICS_238"):
        sub = df[df["sec"] == sec].copy()
        B = econ02.harrell_rcs_basis(sub["hpw_lag1"].to_numpy(dtype=np.float64))
        X = np.column_stack([
            B,
            np.log(sub["emp"].to_numpy(dtype=np.float64)),
            np.log(sub["ein_plant_count"].to_numpy(dtype=np.float64)),
        ])
        x_names = ["rcs_lag_b1", "rcs_lag_b2", "rcs_lag_b3", "ln_emp", "ln_ein_plants"]
        c1, c2 = econ02.make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr] if sec != "NAICS_493110" else [st_yr]
        res = econ02.fit_sparse_hdfe_glm(
            sub["dafw_cases"].to_numpy(dtype=np.float64), X, x_names, fe_list, c1, c2,
            offset=sub["ln_hrs_t"].to_numpy(dtype=np.float64), family="nb2"
        )
        models.append(econ02.linear_contrast(res, np.array([*w_curv_3, 0.0, 0.0]), "S2_H2_Lag", f"S2_LaggedSpline_{sec}", "dafw_cases_t", f"Stable t-1->t {sec}", "lag_curvature_above_2250", "CurvRatio"))
        models.append(econ02.linear_contrast(res, np.array([*w_2500_2000, 0.0, 0.0]), "S2_H2_Lag", f"S2_LaggedSpline_{sec}", "dafw_cases_t", f"Stable t-1->t {sec}", "lag_irr_2500h_vs_2000h", "IRR"))
        models.append(econ02.linear_contrast(res, np.array([*w_3000_2000, 0.0, 0.0]), "S2_H2_Lag", f"S2_LaggedSpline_{sec}", "dafw_cases_t", f"Stable t-1->t {sec}", "lag_irr_3000h_vs_2000h", "IRR"))

    return {"models": models}


def run_s3_combined_180_cap_audit(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """S3: Combined 180-day statutory cap (29 CFR 1904.7) & uncensored <180d MSD DJTR duration audit."""
    print("  [S3] H1 Combined 180-day cap (29 CFR 1904.7) & uncensored <180d MSD DJTR audit ...")
    df = con.execute(
        f"""
        SELECT
            CASE WHEN s.is_naics_493110 THEN 'NAICS_493110' ELSE 'NAICS_31_33' END AS sec,
            s.naics6, s.naics4, s.state, c.filing_year, s.ein_clean,
            s.ein_plant_count, s.annual_average_employees, s.hours_per_worker,
            c.incident_outcome, c.dafw_num_away, c.djtr_num_tr,
            (c.dafw_num_away + c.djtr_num_tr) AS combined_days,
            CAST((c.dafw_num_away + c.djtr_num_tr) >= 180 AS INTEGER) AS is_combined_180_cap
        FROM read_parquet('{P_CASE.as_posix()}') c
        INNER JOIN read_parquet('{P_300A.as_posix()}') s
          ON c.establishment_id = s.establishment_id AND c.filing_year = s.filing_year
        WHERE c.filing_year IN (2023, 2024)
          AND c.incident_outcome IN (2, 3)
          AND c.nature_bucket = 'MSD_Sprain_Strain_Connective'
          AND s.passes_500h_sensitivity AND NOT s.is_exact_2000h
          AND (s.is_naics_493110 OR s.sector_group = 'Manufacturing (NAICS 31-33)');
        """
    ).df()

    cap_rates = {}
    models = []
    for sec in ("NAICS_493110", "NAICS_31_33"):
        sub = df[df["sec"] == sec].copy()
        cap_rates[sec] = {
            "n_msd_dart_cases": int(len(sub)),
            "combined_180_cap_cases": int(sub["is_combined_180_cap"].sum()),
            "combined_180_cap_pct": round(100.0 * float(sub["is_combined_180_cap"].mean()), 2),
        }
        X = np.column_stack([
            np.log(sub["ein_plant_count"].to_numpy(dtype=np.float64)),
            np.log(sub["annual_average_employees"].to_numpy(dtype=np.float64)),
            (sub["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        c1, c2 = econ02.make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr] if sec != "NAICS_493110" else [st_yr]

        # Logit on combined 180-day statutory cap hit
        res_cap = econ02.fit_sparse_hdfe_glm(
            sub["is_combined_180_cap"].to_numpy(dtype=np.float64), X,
            ["ln_ein_plants", "ln_emp", "hpw_500"], fe_list, c1, c2, family="frac_logit"
        )
        models.append(econ02.extract_term(res_cap, "ln_ein_plants", "S3_H1_Cap", f"S3_Logit_Cap180_{sec}", "is_combined_180_cap", f"MSD DART Cases 2023-2024 {sec}", "OR"))

        # Uncensored (<180 combined days) MSD DJTR duration check
        sub_u = sub[(sub["incident_outcome"] == 3) & (sub["djtr_num_tr"] > 0) & (sub["combined_days"] < 180)].copy()
        Xu = np.column_stack([
            np.log(sub_u["ein_plant_count"].to_numpy(dtype=np.float64)),
            np.log(sub_u["annual_average_employees"].to_numpy(dtype=np.float64)),
            (sub_u["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        c1u, c2u = econ02.make_clusters(sub_u)
        st_yru = (sub_u["state"].astype(str) + "_" + sub_u["filing_year"].astype(str)).to_numpy()
        fe_u = [sub_u["naics6"].astype(str).to_numpy(), st_yru] if sec != "NAICS_493110" else [st_yru]
        res_u = econ02.fit_sparse_hdfe_glm(
            sub_u["djtr_num_tr"].to_numpy(dtype=np.float64), Xu,
            ["ln_ein_plants", "ln_emp", "hpw_500"], fe_u, c1u, c2u, family="nb2"
        )
        models.append(econ02.extract_term(res_u, "ln_ein_plants", "S3_H1_Cap", f"S3_NB2_UncappedDJTR_{sec}", "djtr_num_tr_lt180", f"Uncensored MSD DJTR <180d {sec}", "IRR"))

    return {"cap_summary": cap_rates, "models": models}


def main() -> int:
    con = duckdb.connect(":memory:")
    con.execute("PRAGMA threads=8;")
    s1 = run_s1_leave_dominant_ein_out(con)
    s2 = run_s2_lagged_overtime_spline(con)
    s3 = run_s3_combined_180_cap_audit(con)
    con.close()

    payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "seed": 42,
        "S1_h3_leave_dominant_ein_out": s1,
        "S2_h2_lagged_overtime_spline": s2,
        "S3_h1_combined_180_cap_audit": s3,
    }
    out_path = PROCESSED_DIR / "run01_reflection_stress_tests.json"
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n=== RUN-01 REFLECTION STRESS TESTS (S1-S3) COMPLETE ===")
    print("S1 Concentration:", json.dumps(s1["anonymized_concentration_shares"]))
    for m in s1["models"] + s2["models"] + s3["models"]:
        print(
            f"  {m['model_id']:36s} | {m['term']:26s} | n={m['n_obs']:>7,} | "
            f"{m['exp_metric']}={m['exp_est']:.4f} [{m['exp_ci95_lo']:.4f}, {m['exp_ci95_hi']:.4f}] | p={m['p_value']:.4g}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
