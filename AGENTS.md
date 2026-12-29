---
description: "Closed-Loop Research Constitution for the OSHA ITA Industrial Injury Severity Study: provenance quarantine, HNC-01 through HNC-08 invariants, open-science publishing policy, and git/privacy guardrails."
---
# Closed-Loop Research Constitution — OSHA ITA Industrial Injury Severity Study

## 1. Mission, Researcher Identity & Open-Science Publishing Policy (`LL-20261223-001`)
- **Author & Owner:** **Aaron Thomas Carpenter, MBA, PMP** — Independent Researcher, Greenfield, Indiana, USA.
- **Public Researcher Identity:**
  - ORCID: `https://orcid.org/0009-0006-0733-6414`
  - GitHub: `https://github.com/atcarpen`
  - OSF: `https://osf.io/skerx/`
- **Target Open-Science Release Pipeline:** Strictly **GitHub (`atcarpen`, MIT code / CC-BY-4.0 paper & data) -> CERN Zenodo Auto-Minted Permanent DOI (`.zenodo.json` + Release `v1.0.0`) -> ORCID -> OSF**. Do NOT submit to PsyArXiv or paywalled/credential-gated multi-month venues.
- **Repo-Local Git & Privacy Guardrails:**
  - Always maintain repo-local `user.name = "Aaron Thomas Carpenter"` and `user.email = "372844513+atcarpen@users.noreply.github.com"`.
  - Wrap every GitHub CLI push/release so global CLI defaults remain intact: `gh auth switch -u atcarpen; git push ...; gh auth switch -u <previous_local_user>`.
  - Never write local machine paths, personal email addresses, passwords, or API tokens into any tracked file, manifest, or manuscript. Use portable relative paths and public ORCID/GitHub/Zenodo URLs only.

## 2. Epistemic, Provenance & Quarantine Invariants
- **Retrieval-Led & Deterministic Reasoning:** Anchor every statistical claim, table, and 300-DPI figure on deterministic Python/DuckDB scripts executed against SHA-256-logged public federal datasets (`osha.gov`, `bls.gov`, `enforcedata.dol.gov`). Zero generative-AI data visuals.
- **Co-Scientist Workbench Quarantine Gate:** Treat all outputs in `workbench_exports/runs/` (hypotheses, Elo rankings, inline attributions, Literature Insights tables, ERA scripts) as unverified until audited via two-stage citation verification (live CrossRef HTTP-200 DOI checks + full-text claim entailment in `audit_report.json` conforming to `reference/schemas/workbench_run_schema.json` v2) and local DuckDB/econometric validation. Every verdict in `audit_report.json` (and companion `AUDIT_VERDICTS_*.md`) MUST separate `contradicted` (backed by a verbatim `settling_passage` + `source_locus`) from `not_found` / `unverified_identifier` / `fabricated_citation` (`settling_passage: null`, backed strictly by a versioned `search_record` logging `fulltext_version`, `sections_checked`, `terms_checked`, and verbatim `closest_passage`) alongside `verified` and `unsupported_leap` so third parties can repeat every check without trusting the auditor.
- **Immutable Raw Sources:** Never modify raw downloaded archives under `data/raw/downloads/`. Never stage PII, confidential, or proprietary files in `workbench_exports/outbound/`.
- **Human Compute Approval Gate:** Pause for explicit user approval before launching or uploading to a Co-Scientist Workbench thread (`https://labs.google.com/science/workbench/projects`).

## 3. Mandatory Hard Negative Constraints (`HNC-01` – `HNC-08`)
All ingestion scripts, econometric regressions, and Co-Scientist steering briefs must obey `memory/negative_results.md`:
- `HNC-01`: Always `LEFT JOIN` Case Detail onto Form 300A (`s.establishment_id = c.establishment_id AND s.filing_year = c.filing_year`); never `INNER JOIN` (preserves zero-injury `no_injuries_illnesses = 2` plants).
- `HNC-02`: Never `SUM(total_hours_worked)` or `SUM(annual_average_employees)` across Case Detail rows; read exposure strictly from deduplicated Form 300A rows.
- `HNC-03`: Never use `establishment_ID` as a multi-year longitudinal fixed effect; build composite facility keys from `(ein_clean, normalized_street_address, zip5, naics4)`.
- `HNC-04`: Never run OLS on `TRIR`/`DART` against `hours_per_worker` (Kronmal shared-variable ratio bias); fit NB2 / Quasi-Poisson / Two-Part Hurdle count GLMs with `OFFSET(LN(total_hours_worked))`, restricted cubic splines (`1800, 2000, 2250, 2500`), and two-way clustered SEs (`ein` & `state × NAICS4`).
- `HNC-05`: Enforce statutory private-sector scope (`establishment_type = 1`, `annual_average_employees >= 20` for 300A, `>= 100` / `size IN (22, 3)` for 300/301), drop `hours_per_worker < 200` and `> 4500`, run `[500, 4500]` and `is_exact_2000h = FALSE` sensitivities, flag within-NAICS6 IQR outliers, Winsorize extreme annual counts at p99, and account for the 180-day statutory per-case cap.
- `HNC-06`: Restrict any OSHA Severe Injury Report (`SIR`) join strictly to the 29 Federal OSHA private-sector states (+ DC), excluding the 21 private-sector State-Plan states (+ PR).
- `HNC-07`: Never reference permanently redacted Form 301 fields (`age`, `sex`, `date_hired`, ER visit, inpatient hospitalization).
- `HNC-08`: Recode `SOC_code = 9999` (`~18%` uncodable) to `NULL` and gate occupational tests on `SOC_probability >= 0.85` and `COALESCE(Unexpected_NAICS_SOC_Combo, 'N') = 'N'`.

## 4. Canonical Project Routing Index
- `local/state/active_run.md` — Active sprint state card (`<= 60` lines).
- `memory/negative_results.md` — Active `DO NOT RE-EXPLORE` hard negative constraints (`HNC-01`–`HNC-08`).
- `memory/decisions/ADR-001_osha_ita_evaluation_contract.md` — Pre-registered econometric and falsification contract (`H1`–`H5`).
- `scripts/01_fetch_and_clean_osha_ita.py` — Deterministic OSHA ITA scraper, SHA-256 logger, HNC DuckDB pipeline, and empirical prior exporter.
- `workbench_exports/outbound/2026-12-24_steer-osha-ita-run01.md` — Run-01 Co-Scientist Workbench steering brief.
