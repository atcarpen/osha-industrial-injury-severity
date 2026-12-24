# Scale Divergence, Restricted-Duty Absorption, and Recordkeeping Artifacts in U.S. Industrial Workplace Injuries (OSHA ITA 2016–2025)

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25612649.svg)](https://doi.org/10.5281/zenodo.25612649)
[![License: MIT / CC-BY-4.0](https://img.shields.io/badge/License-MIT%20(code)%20%7C%20CC--BY--4.0%20(paper%20%26%20data)-0B3C5D.svg)](LICENSE)
[![ORCID](https://img.shields.io/badge/ORCID-0009--0006--0733--6414-A6CE39.svg)](https://orcid.org/0009-0006-0733-6414)
[![Open-Science Linter](https://img.shields.io/badge/Open--Science%20Linter-5%2F5%20PASS-0F766E.svg)](scripts/lint_open_science_readiness.py)
[![CARE Responsible AI](https://img.shields.io/badge/CARE%20%2B%20PNAS%20AI%20Audit-PASS%20(15%2F32%20Verified%2C%2017%20Quarantined)-6D28D9.svg)](CARE_Responsible_AI_Checklist.md)

**Author:** Aaron Thomas Carpenter, MBA, PMP — Independent Researcher, Greenfield, Indiana, USA  
**Permanent CERN Zenodo DOI (`v1.0.0`):** https://doi.org/10.5281/zenodo.25612649 *(All versions: https://doi.org/10.5281/zenodo.25612648)*  
**ORCID:** https://orcid.org/0009-0006-0733-6414 · **OSF:** https://osf.io/skerx/  
**Companion Open-Science Study #1 (*The Chuck Protocol*):** https://doi.org/10.5281/zenodo.25578259  
**Manuscript:** [Markdown](manuscript/OSHA_ITA_Industrial_Injury_Severity.md) · [PDF](manuscript/OSHA_ITA_Industrial_Injury_Severity.pdf) · [DOCX](manuscript/OSHA_ITA_Industrial_Injury_Severity.docx)

---

## Executive Summary

Public U.S. Occupational Safety and Health Administration (OSHA) Injury Tracking Application (ITA) records (`https://www.osha.gov/itadata`) now provide ten waves of establishment-level Form 300A summaries (`CY 2016–2025`) and three waves of incident-level Form 300/301 Case Detail logs (`CY 2023–2025`). Yet naive analyses frequently suffer from `INNER JOIN` zero-injury truncation, Kronmal shared-variable ratio-OLS bias, unstable longitudinal `establishment_ID` keys, and an undocumented **CY 2023 -> CY 2024 OIICS `Nature 12` code flip** discovered during live ingestion.

This repository provides a **zero-authentication, end-to-end deterministic Python/DuckDB pipeline** over **17 SHA-256-logged federal OSHA assets** (`3,206,055` raw Form 300A filings -> **`2,273,973` clean private-sector establishment-years** across **`996,050` composite facilities**; **`2,363,810` Form 300/301 cases**), testing five pre-registered hypotheses (`H1`–`H5`, [`ADR-001`](memory/decisions/ADR-001_osha_ita_evaluation_contract.md)) plus three Co-Scientist Reflection stress tests (`S1`–`S3`) across **Manufacturing (`NAICS 31–33`)**, **General Warehousing & Fulfillment (`NAICS 493110`)**, and **Specialty Trade Contractors (`NAICS 238`)**.

### Headline Empirical Results (Two-Way `ein` & `state × NAICS4` Clustered SEs + BH-FDR)

| Hypothesis / Stress Test | Estimator & Sample (`n`) | Verified Primary Effect | `p`-Value | `BH-FDR q` | Verdict |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **H3 — Mega-Fulfillment Overexertion** | NB2 `100+` OIICS (`50,268`) | `493110` `LN(emp)` **`IRR = 1.230`** · Div. vs. Mfg **`1.482`** (`4.19×` surge & **`78.7%`** `DJTR` at `1,000+` hubs) | `6.85e-9` | `4.65e-8` | **Strongly Supported** |
| **H3 — Acute Contact Placebo (`493110`)** | NB2 `100+` OIICS (`50,879`) | `493110` `LN(emp)` `IRR = 0.955` (flat vs. `-45.7%` Mfg scale decline) | `0.5166` | `0.6942` | **Mechanism Confirmed** |
| **S1 — Leave-Dominant-`ein`-Out (`H3`)** | NB2 `100+` OIICS (`48,876`) | Excl. Top-1 `ein` **`IRR = 1.555`** (`p = 1.1e-5`) · Excl. Top-3 **`1.692`** (`493110` `1.394`) | `1.75e-17` | — | **Industry-Wide Law** |
| **H1 & S3 — Corporate `ein` `DJTR` Routing** | Frac. Logit (`3,530`) / NB2 (`41,065`) | `DJTR` share null (`OR = 1.010, p = 0.919`); uncensored `<180d` MSD `DJTR` days **`IRR = 1.024`** | `0.0056` | `0.0355` | **Partially Supported** |
| **H2a & S2 — Annual Overtime Curvature** | NB2 4-Knot RCS (`472,694` / Lag `212,771`) | Convex break `>2,250h`: Mfg **`1.067`** (`Lag 1.078`), Whse **`1.149`** (`Lag 1.196`), Trades **`1.050`** (`Lag 1.080`) | `5.88e-15` | `6.21e-14` | **Convex Break Confirmed** |
| **H2b — Shift-Tail `>= 8.5h` Severity** | Logit 24h Clock FE (`435,024`) | Severe `DAFW >= 14d` `OR = 0.969` · Days `IRR = 1.004` | `0.2381` | `0.4039` | **Falsified (Null)** |
| **H4 — `NAICS 238` Pyramid Truncation** | NB2 `t -> t+1` (`28,859`) | Raw `+33.6%` reverses to `dafw_days_{t+1}` **`IRR = 0.836`** · Cases **`0.790`** · Deaths `0.893` | `1.42e-14` | `1.35e-13` | **Falsified (Simpson's Paradox)** |
| **H5 — Indoor Summer × Overtime Synergy** | Cond. Estab-Yr FE Pois (`311,088` mo) | Afternoon `Jul–Aug × High_OT` **`IRR = 1.076`** (`AnyRule: 1.084, q = 0.039`); Heat Rule `1.019` | `0.0363` | `0.0802` | **Partially Supported** |

---

## Key Methodological & Open-Science Safeguards

- **Live Undocumented OIICS v2.01 (2023) -> v3.03 (2024) Discovery:** `Nature 12` shifted from musculoskeletal soft-tissue injuries (`299,613` cases in 2023) to acute severe wounds/internal injuries (`26,441` cases in 2024), while MSDs moved to `Nature 14` (`298,320`). Corrected via an explicit year-aware crosswalk ([`data/processed/oiics_classification_crosswalk.csv`](data/processed/oiics_classification_crosswalk.csv)).
- **Eight Enforced Hard Negative Constraints (`HNC-01`–`HNC-08`):** Programmatic DuckDB assertions enforce zero-injury `LEFT JOIN` (`37,060` zero-injury `100+` plants preserved), zero exposure duplication, composite `MD5(ein|addr|zip5|naics4)` facility stitching, count-offset GLMs over ratio OLS (documenting severe Kronmal bias `-0.40` to `-0.75`), `[200, 4500]` + `is_exact_2000h` denominator hygiene, Federal-OSHA state tagging, zero redacted Form 301 fields, and `SOC=9999` recoding (`344,451` rows).
- **Machine-Precision Solver Verification:** Sparse damped Newton-IRLS (`scipy.sparse`) with Observed Hessian (`OIM`) NB2 bread and two-way Cameron–Gelbach–Miller (2011) clustering passes automated startup parity checks against `statsmodels.GLM` (`0.0` diff for Poisson/Fractional Logit; `<= 4.7e-8` for NB2).
- **Two-Stage AI Provenance Quarantine (`CARE` & `PNAS`):** Co-Scientist Workbench Run-01 (`1,888` sources, `48` proposals) surfaced stress tests `S1`–`S3`, while independent live CrossRef/OpenAlex/EuropePMC verification ([`audit_report.json`](workbench_exports/runs/RUN-20261224-01/audit_report.json)) verified `15/32` claims and quarantined `17/32` (`9` unsupported leaps, `7` unverified blogs/IDs, `1` citation misattribution `CLM-18`). All **`31/31` (`100%`)** manuscript references resolve live HTTP 200 ([`manuscript/references_verified.bib`](manuscript/references_verified.bib)).

---

## Publication-Quality Figures (Deterministic 300 DPI)

| Figure | File | Core Visualized Evidence |
| :--- | :--- | :--- |
| **Figure 1** | [`figures/fig1_overtime_spline_inflection.png`](figures/fig1_overtime_spline_inflection.png) | 4-knot RCS NB2 `DAFW` curves (`H2a`), lagged `H(t-1)/E(t-1)` curvature (`S2`), summer thermal-OT synergy (`H5`), and shift-tail null (`H2b`). |
| **Figure 2** | [`figures/fig2_scale_divergence_493110_vs_31_33.png`](figures/fig2_scale_divergence_493110_vs_31_33.png) | `NAICS 493110` `4.19×` overexertion surge vs. `NAICS 31–33` `-45.7%` acute decline (`H3` & `S1`) and `78.7%` `DJTR` routing at `1,000+` hubs. |
| **Figure 3** | [`figures/fig3_ein_djtr_substitution_and_truncation.png`](figures/fig3_ein_djtr_substitution_and_truncation.png) | Multi-plant `ein` null share vs. uncensored MSD `DJTR` duration extension (`H1` & `S3`) and `NAICS 238` Simpson's Paradox reversal (`H4`). |

---

## Reproducing the Entire Pipeline From Scratch

Requirements: **Python 3.11+** (`duckdb`, `pyarrow`, `numpy`, `pandas`, `scipy`, `statsmodels`, `matplotlib`, `requests`, `python-docx`), internet access to `https://www.osha.gov/itadata` (~910 MB raw federal archives downloaded to gitignored `data/raw/`), and Microsoft Edge or Chromium for Print-CSS PDF export.

```powershell
# 1. Install dependencies
pip install duckdb pyarrow numpy pandas scipy statsmodels matplotlib requests python-docx

# 2. Scrape, SHA-256 hash, clean (HNC-01..HNC-08), and export verified priors + Parquet snapshots
python scripts/01_fetch_and_clean_osha_ita.py

# 3. Run unit-tested sparse count-offset econometrics (95 main + 20 sensitivity tests)
python scripts/02_econometric_models.py

# 4. Run Co-Scientist Reflection hardening stress tests (S1, S2, S3)
python scripts/02d_run01_reflection_stress_tests.py

# 5. Re-verify live CrossRef/DataCite citations and Run-01 two-stage provenance audit
python scripts/02b_verify_seed_citations_crossref.py
python scripts/02c_audit_workbench_run01.py

# 6. Regenerate all 300-DPI figures, manuscript (.md/.docx/.pdf), CARE checklist & Readiness Linter
python scripts/03_generate_figures.py
python scripts/04_build_verified_manuscript.py
python scripts/generate_care_checklist.py
python scripts/lint_open_science_readiness.py manuscript/OSHA_ITA_Industrial_Injury_Severity.md
```

---

## Repository Structure

```text
.
├── AGENTS.md                                       # Research constitution & HNC-01..HNC-08 invariants
├── CARE_Responsible_AI_Checklist.md                # 8-Principle CARE + PNAS compliance report (PASS)
├── CITATION.cff                                    # Machine-readable software & preprint citation
├── LICENSE                                         # Dual MIT (code) / CC-BY-4.0 (paper & processed data)
├── .zenodo.json                                    # CERN Zenodo DataCite DOI metadata
├── data/processed/                                 # SHA-256 manifest, OIICS crosswalk, econometric CSV/JSON outputs
├── figures/                                        # Deterministic 300-DPI publication figures (Figs 1–3)
├── manuscript/                                     # Verified APA manuscript (.md, .docx, .pdf) & 31/31 BibTeX
├── memory/                                         # Negative results registry & ADR-001 pre-registration contract
├── reference/deep_research/                        # Pre-sprint OSHA ITA domain literature & schema synthesis
├── scripts/                                        # Deterministic Python/DuckDB ingestion, GLM, audit & build scripts
└── workbench_exports/                              # Sanitized outbound brief & quarantined Run-01 audit bundle
```

---

## Ethics, Privacy & Licensing

- **Public Federal Data Exemption:** Secondary analysis of de-identified public OSHA regulatory records (`29 CFR 1904.41`), exempt from human-subjects IRB review under **45 CFR 46.104(d)(4)**. Zero raw employer tax identifiers (`ein`), PII, or bulk raw archives are redistributed in Git.
- **License:** Source code under `scripts/` is licensed under the **MIT License**; the manuscript, figures, tables, and processed empirical outputs are licensed under **CC-BY-4.0**.
