---
doc_id: "ADR-001"
citation_key: "ADR-001-OSHA-ITA"
title: "Audit-Closed Pre-Registration & Falsification Contract — OSHA ITA Industrial Injury Severity Study"
date: "2026-12-24"
evidence_tier: "internal_empirical"
kind: "adr"
status: "active"
domain_tags: ["preregistration", "osha-ita", "industrial-safety", "econometrics", "evaluation-contract"]
key_entities: ["Form 300A", "Form 300/301", "NAICS 31-33", "NAICS 493110", "NAICS 238", "NB2 GLM", "Benjamini-Hochberg FDR"]
---
# ADR-001: Audit-Closed Pre-Registration Contract — OSHA ITA Industrial Injury Severity Study

## 1. Context & Target Sectors {#sec-context}
This ADR freezes the data-cleaning rules, econometric estimators, sensitivity grids, and hypothesis falsification criteria before full econometric estimation and Co-Scientist Workbench Run-01 tournament execution across three core U.S. industrial sectors:
- **Manufacturing:** `NAICS 31–33`
- **Warehousing & Storage / High-Velocity Fulfillment:** `NAICS 493` (primary focus: General Warehousing and Storage `NAICS 493110`)
- **Specialty Trade Contractors / Skilled Trades:** `NAICS 238`

## 2. Frozen Data Scope, Schema Harmonization & Cleaning Contract (`HNC-01` – `HNC-08`) {#sec-cleaning}
1. **Dynamic Zero-Auth Acquisition:** Scrape current `.zip`/`.csv` links from `https://www.osha.gov/itadata` covering Form 300A Summary Data (`CY 2016–2025`, 10 archives) and Form 300/301 Case Detail Data (`CY 2023–2025`, 3 archives), logging cryptographic SHA-256 checksums for every downloaded archive and extracted CSV.
2. **Schema Harmonization:** Preserve leading zeros on `ein`, `zip_code`, and `naics_code` as `VARCHAR`; harmonize filing year across Form 300A (`year_filing_for`), CY 2023 Case Detail (`year_filing_for`), and CY 2024–2025 Case Detail (`year_of_filing`); handle `date_submitted` vs. `created_timestamp`; explicitly flag `has_oiics_pred` (BLS `*_pred` OIICS fields present in 49-column CY 2023–2024 Case Detail and absent in partial 39-column CY 2025 Case Detail through `08-31-2026`).
3. **Statutory Scope & Denominator Cleaning:**
   - Private industry only (`establishment_type = 1`), `annual_average_employees >= 20` (Form 300A), `size IN (22, 3) OR annual_average_employees >= 100` (Form 300/301 `LEFT JOIN` panel).
   - Primary work-hour window: `hours_per_worker BETWEEN 200 AND 4500`; mandatory robustness grids: `hours_per_worker BETWEEN 500 AND 4500` and `is_exact_2000h = FALSE` (`total_hours_worked != 2000 * annual_average_employees`).
   - Within-6-digit-NAICS robust IQR outlier flags (`[Q25 - 2.5*IQR, Q75 + 2.5*IQR]`), 99th-percentile Winsorization checks on annual counts/days, and explicit tracking of the statutory 180-calendar-day cap on `dafw_num_away` and `djtr_num_tr`.
   - Longitudinal facility linkage via composite key `(ein_clean, normalized_street_address, zip5, naics4)` (`HNC-03`).
   - Federal OSHA jurisdiction flag (`is_federal_osha_state`) restricted to the 29 Federal-OSHA private-sector states (+ DC) (`HNC-06`).
   - `SOC_code = 9999` recoded to `NULL`; occupation tests gated on `SOC_probability >= 0.85` and `COALESCE(Unexpected_NAICS_SOC_Combo, 'N') = 'N'` (`HNC-08`).

## 3. Frozen Econometric Specification & Multiple-Testing Controls {#sec-econometrics}
- **Primary Frequency Estimators:** Negative Binomial (`NB2`) and Quasi-Poisson count GLMs (plus Two-Part Hurdle NB2 where zero-inflation dominates) on integer counts with log link and fixed unit offset `OFFSET(LN(total_hours_worked))` (`HNC-04`). Fractional logit for `DJTR / (DAFW + DJTR)` restricted-duty share.
- **Overtime Functional Form:** 4-knot restricted cubic splines on `hours_per_worker` with knots at `1,800`, `2,000`, `2,250`, and `2,500` hours/employee/year.
- **Fixed Effects & Inference:** 6-digit `naics_code` and `state × filing_year` fixed effects (or establishment-by-year FE for monthly thermal models); two-way cluster-robust standard errors by corporate parent `ein_clean` and `state × naics4`.
- **Reproducibility & Multiple Testing:** Fixed seed (`seed = 42`), full reporting of primary + sensitivity specifications without post-hoc metric cherry-picking, and **Benjamini-Hochberg FDR (`q < 0.05`)** across secondary subgroup/exploratory contrasts.

## 4. Frozen Falsification Criteria for Seed Hypotheses (`H1` – `H5`) {#sec-falsification}
1. **H1 (Multi-Plant `ein` Restricted-Duty Absorption vs. Acute Trauma Invariance):** Supported if `LN(ein_plant_count)` significantly increases `DJTR / (DAFW + DJTR)` (`p < 0.05`) and `djtr_num_tr` in musculoskeletal `Nature_code_pred` strata across `NAICS 493110` & `31–33` while leaving acute fracture/amputation `DAFW` non-decreasing/invariant. *Falsified if:* `LN(ein_plant_count)` reduces `DAFW` and `DJTR` proportionally across both strata or `p >= 0.05` on restricted-duty share.
2. **H2 (Supra-Linear Annual Overtime Inflection + Shift-Tail Elapsed-Hour Collapse):** Supported if the `hours_per_worker` spline exhibits a statistically positive second derivative above `2,250` hrs/yr (holding under `is_exact_2000h = FALSE` and `[500, 4500]` sensitivities) paired with elevated severe `DAFW` (`dafw_num_away >= 14`) concentration at elapsed shift duration `delta_t >= 8.5` hours (net of 10:00 AM diurnal clock-hour baseline). *Falsified if:* spline curvature `<= 0` above `2,250` hrs/yr or null shift-tail concentration (`p >= 0.05`).
3. **H3 (Mega-Fulfillment Scale Divergence: `493110` vs. `31–33`):** Supported if `LN(annual_average_employees)` exhibits positive elasticity (`beta > 0, p < 0.05`) on Overexertion/Repetitive Bodily-Reaction incidence in `NAICS 493110` while diverging positively from `NAICS 31–33` scale economies. *Falsified if:* `beta <= 0` or `p >= 0.05` in `493110`, or no positive divergence vs. `31–33`.
4. **H4 (Specialty Trades `NAICS 238` Safety-Pyramid Truncation Leading Indicator):** Supported if year-`t` `Truncated_t = I(total_other_cases_t == 0 AND total_dafw_cases_t >= 1)` positively predicts year-`t+1` `total_dafw_days`, severe `DAFW` (`>= 21` days), or fatalities conditional on lagged `DART_t` (`beta > 0, p < 0.05`). *Falsified if:* `beta <= 0` or `p >= 0.05`.
5. **H5 (Indoor Thermal-Overtime Multiplicative Synergy & Heat-Rule Attenuation):** Supported if establishment-by-year FE monthly panels exhibit a positive `July_August × High_Overtime` interaction (`beta > 0, p < 0.05`) on afternoon (`13:00–19:00`) and severe `DAFW` (`>= 7` days) incidents in indoor `31–33` & `493110` plants, attenuated in states with active mandatory occupational heat standards. *Falsified if:* interaction `<= 0` or `p >= 0.05` indoors, or zero attenuation under state heat rules.
