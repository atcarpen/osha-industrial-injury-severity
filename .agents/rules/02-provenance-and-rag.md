---
trigger: model_decision
description: "Apply whenever searching local reference papers or memory cards, querying CSV/Parquet datasets, ingesting PDFs, or auditing Co-Scientist Workbench citations, literature tables, and numerical claims."
---
# Scientific Provenance & Zero-Trust Verification Protocol (OSHA ITA — v2)

## 1. Deterministic Tabular & Literature Routing
1. **Tabular Matrices (`data/processed/*.csv`, `data/raw/`, `literature_matrix.csv`):** NEVER embed raw rows into vector search. Query deterministically via DuckDB/Python scripts following `HNC-01`–`HNC-08` in `memory/negative_results.md`, verifying row counts and null fractions before citing aggregates.
2. **Primary Literature Verification:** Always verify bibliographic identifiers and full-text entailment directly against CrossRef, OpenAlex, PubMed, Europe PMC, and official federal regulatory sources (`osha.gov`, `bls.gov`, `federalregister.gov`).

## 2. Two-Stage Provenance Verification Gate
Every inbound Workbench run in `workbench_exports/runs/` MUST pass a two-stage audit before entering `memory/` or manuscripts:
- **Stage 1 — Bibliographic & Identifier Validation:** Verify DOIs, PMIDs, authors, journals, and publication years via live CrossRef/OpenAlex/PubMed metadata checks.
- **Stage 2 — Full-Text Entailment & Quantitative Table Audit:**
  - Verify direction, magnitude, sector/NAICS scope, and statistical specification against primary full texts (or official abstracts where paywalled) and deterministic DuckDB stdout logs.
  - **Co-Citation Independence Check:** Whenever a quantitative claim underpins a headline mechanism, verify independent primary empirical sources rather than secondary blogs or misattributed citations.

## 3. Six-Tier Claim-Support Verdict Rubric (`audit_report.json`)
Classify every `claim_id` in `provenance_ledger.json` into exactly one verdict conforming to `reference/schemas/workbench_run_schema.json`:
1. `verified`: Identifier resolves and primary full text, table, or local DuckDB stdout directly entails the claimed direction, magnitude, and sector scope (`settling_passage` required).
2. `contradicted`: Cited primary source resolves and directly refutes or reverses the claimed direction, ranking, or measurement (`settling_passage` required; record immediately in `memory/negative_results.md`).
3. `not_found`: Cited paper resolves, but the claimed statistic, outcome, or mechanism never appears in the checked text (including wrong-paper misattributions). `settling_passage` MUST be `null`; backed strictly by a versioned `search_record`. Quarantine from synthesis.
4. `unsupported_leap`: Cited paper resolves and reports an adjacent finding (`settling_passage` required), but the claim extrapolates beyond the study's industry scope, population, or causal design. Quarantine from synthesis.
5. `unverified_identifier`: Secondary or unpinned citation (e.g., commercial blog, missing DOI, or CrossRef HTTP 404 preprint; `settling_passage: null`; `search_record` required).
6. `fabricated_citation`: Non-existent bibliographic reference absent from CrossRef, PubMed, OpenAlex, and publisher indexes (`settling_passage: null`; `search_record` required; record immediately in `memory/negative_results.md`).

### Zero-Trust Verbatim Passage vs. Versioned Search Record Invariant
A resolving DOI only proves a paper exists, and an auditor summary still asks readers to trust the auditor. Every verdict in `audit_report.json` (and companion `AUDIT_VERDICTS_*.md`) MUST enforce:
- **Passage-Backed Verdicts (`verified`, `contradicted`, `unsupported_leap`):** Non-empty verbatim primary-source **`settling_passage`** (exact character-for-character substring, never paraphrased) + exact **`source_locus`** (DOI/PMID/PMCID/docket + section/table/key), with optional `search_record`.
- **Search-Backed Verdicts (`not_found`, `unverified_identifier`, `fabricated_citation`):** **`settling_passage: null`** paired with a mandatory **`search_record`** logging: `source_id`, **`fulltext_version`**, **`sections_checked`**, **`terms_checked`** (exact query strings -> hit counts), and **`closest_passage`** + **`closest_passage_locus`** found verbatim in the cited source.
