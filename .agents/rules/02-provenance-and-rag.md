---
trigger: model_decision
description: "Apply whenever searching local reference papers or memory cards, querying CSV/Parquet datasets, ingesting PDFs, or auditing Co-Scientist Workbench citations, literature tables, and numerical claims."
---
# Scientific Provenance & Zero-Trust Verification Protocol (OSHA ITA)

## 1. Deterministic Tabular & Literature Routing
1. **Tabular Matrices (`data/processed/*.csv`, `data/raw/`, `literature_matrix.csv`):** NEVER embed raw rows into vector search. Query deterministically via DuckDB/Python scripts following `HNC-01`–`HNC-08` in `memory/negative_results.md`, verifying row counts and null fractions before citing aggregates.
2. **Primary Literature Verification:** Always verify bibliographic identifiers and full-text entailment directly against CrossRef, OpenAlex, PubMed, Europe PMC, and official federal regulatory sources (`osha.gov`, `bls.gov`, `federalregister.gov`).

## 2. Two-Stage Provenance Verification Gate
Every inbound Workbench run in `workbench_exports/runs/` MUST pass a two-stage audit before entering `memory/` or manuscripts:
- **Stage 1 — Bibliographic & Identifier Validation:** Verify DOIs, PMIDs, authors, journals, and publication years via live CrossRef/OpenAlex/PubMed metadata checks.
- **Stage 2 — Full-Text Entailment & Quantitative Table Audit:**
  - Verify direction, magnitude, sector/NAICS scope, and statistical specification against primary full texts (or official abstracts where paywalled) and deterministic DuckDB stdout logs.
  - **Co-Citation Independence Check:** Whenever a quantitative claim underpins a headline mechanism, verify independent primary empirical sources rather than secondary blogs or misattributed citations.

## 3. Four-Tier Claim-Support Verdict Rubric (`audit_report.json`)
Classify every `claim_id` in `provenance_ledger.json` into exactly one verdict conforming to `reference/schemas/workbench_run_schema.json`:
1. `verified`: Identifier resolves, primary full text / table / local DuckDB stdout directly entails the claimed direction, magnitude, and scope.
2. `unverified_identifier`: Secondary or unpinned citation (e.g., commercial blog, missing DOI, or CrossRef HTTP 404 preprint). Quarantine from manuscript promotion unless verified through an authoritative primary source.
3. `unsupported_leap`: Cited paper is real, but its text does not substantiate the specific claim, industry scope, or mechanism attached to it. Quarantine from synthesis.
4. `fabricated_or_refuted`: Non-existent citation or contradicted by primary full text / local empirical stdout. Record immediately in `memory/negative_results.md`.

### Zero-Trust Verbatim Settling Evidence Requirement
A resolving DOI only proves a paper exists, not that it entails the claim, and an auditor summary still asks readers to trust the auditor. Every verdict in `audit_report.json` (and companion `AUDIT_VERDICTS_*.md` ledger) MUST pair `rationale` with:
- **`settling_passage`:** Exact character-for-character verbatim quote from the retrieved primary paper (full text, table row, or official abstract) or deterministic local output—never an auditor paraphrase. For unpinned citations with no retrievable primary text, quote the verbatim unresolvable citation string from `provenance_ledger.json`.
- **`source_locus`:** Persistent identifier (DOI / PMID / PMCID / federal docket / local file path) plus structural section heading, table label, or JSON key path where `settling_passage` appears.
- **`absence_search_proof`:** Whenever a claim fails by omission or scope leap (`unsupported_leap` or `fabricated_or_refuted`), attach deterministic `source_id`, `corpus_scope`, `text_char_length`, and `term_hit_counts` computed over the retrieved primary text so any third party can reproduce the negative check without trusting the auditor.
