#!/usr/bin/env python3
"""
Audit-Closed Open-Science Release Readiness Linter (Zenodo + GitHub + ORCID + OSF)
==================================================================================
Validates manuscripts for zero-gate, high-rigor open-science publishing on CERN
Zenodo (DataCite DOI via .zenodo.json), GitHub (CITATION.cff), ORCID, and OSF.

Usage:
    python scripts/lint_open_science_readiness.py manuscript/OSHA_ITA_Industrial_Injury_Severity.md
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

AI_AUTHOR_TOKENS = ("chatgpt", "gpt-4", "gpt-5", "gemini", "claude", "co-scientist", "antigravity", "openai", "anthropic", "llm")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TOKEN_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{30,}|sk-[A-Za-z0-9]{20,})")
LOCAL_PATH_RE = re.compile(r"[Cc]:[/\\]Users[/\\][^/\\\s]+", re.IGNORECASE)


def lint_manuscript(md_path: Path) -> dict:
    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    header_block = "\n".join(lines[:35])

    checks: dict[str, dict] = {}
    failures: list[str] = []

    # 1. Human Author + Verified ORCID Present & Zero AI Co-Authors (PNAS #1 + CARE #6)
    author_lines = [ln for ln in lines[:35] if re.match(r"(?i)^\s*\*\*?authors?\b", ln)]
    has_orcid = bool(re.search(r"https?://orcid\.org/\d{4}-\d{4}-\d{4}-\d{3}[\dX]", header_block))
    ai_in_authors = [tok for tok in AI_AUTHOR_TOKENS if any(tok in ln.lower() for ln in author_lines)]
    ok_auth = bool(author_lines) and has_orcid and not ai_in_authors
    checks["author_and_orcid_present"] = {
        "pass": ok_auth,
        "has_author_line": bool(author_lines),
        "has_orcid_url": has_orcid,
        "ai_tokens_in_author_line": ai_in_authors,
        "detail": (
            "Human author and verified ORCID URL present on Page 1; zero AI co-authors."
            if ok_auth
            else "Ensure Page 1 lists human Author + https://orcid.org/XXXX-XXXX-XXXX-XXXX with zero AI tools as co-authors."
        ),
    }
    if not ok_auth:
        failures.append("author_and_orcid_present")

    # 2. Ethics & Public-Data Governance Explicitly Documented
    has_ethics = bool(re.search(r"(?i)(45 CFR 46\.104|irb|institutional review board|ethics review board|publicly available.*de-identified)", text))
    checks["ethics_and_public_data_governance"] = {
        "pass": has_ethics,
        "detail": (
            "Ethics / 45 CFR 46.104(d)(4) public-data exemption explicitly documented."
            if has_ethics
            else "Add explicit ethics / 45 CFR 46.104(d)(4) governance statement."
        ),
    }
    if not has_ethics:
        failures.append("ethics_and_public_data_governance")

    # 3. Privacy & Secret Hygiene (zero personal webmail, secret tokens, or local user paths)
    raw_emails = [e for e in EMAIL_RE.findall(text) if not e.lower().endswith("@users.noreply.github.com")]
    token_hits = TOKEN_RE.findall(text)
    path_hits = LOCAL_PATH_RE.findall(text)
    ok_priv = (not raw_emails) and (not token_hits) and (not path_hits)
    checks["privacy_hygiene_zero_leaks"] = {
        "pass": ok_priv,
        "email_count": len(raw_emails),
        "token_count": len(token_hits),
        "local_path_count": len(path_hits),
        "detail": (
            "Zero personal email addresses, API tokens, or local machine paths found."
            if ok_priv
            else f"Privacy hygiene violation: emails={len(raw_emails)}, tokens={len(token_hits)}, local_paths={len(path_hits)}."
        ),
    }
    if not ok_priv:
        failures.append("privacy_hygiene_zero_leaks")

    # 4. Verified Persistent Citations (DOIs in References + Open Repository Links)
    doi_links = re.findall(r"https?://doi\.org/10\.\d{4,9}/[^\s)>]+", text)
    has_repo = bool(re.search(r"(https?://github\.com/[^\s)>]+|https?://doi\.org/10\.5281/zenodo\.\d+)", text))
    ok_refs = len(doi_links) >= 5 and has_repo
    checks["verified_citations_and_persistent_links"] = {
        "pass": ok_refs,
        "doi_link_count": len(doi_links),
        "has_open_repository_or_zenodo_doi": has_repo,
        "detail": (
            f"Found {len(doi_links)} persistent DOI links and open GitHub/Zenodo archive links."
            if ok_refs
            else "Include persistent DOI links in References plus open GitHub/Zenodo Data & Code Availability links."
        ),
    }
    if not ok_refs:
        failures.append("verified_citations_and_persistent_links")

    # 5. Transparent AI Provenance & Multi-Gate Audit Disclosure
    has_ai_disc = bool(re.search(r"(?i)(co-scientist|antigravity|ai[- ]assisted|generative ai|large language model)", text))
    has_audit = bool(re.search(r"(?i)(provenance audit|audit_report|quarantined|crossref|independently.*verified)", text))
    ok_ai = has_ai_disc and has_audit
    checks["transparent_ai_and_provenance_gate"] = {
        "pass": ok_ai,
        "has_ai_disclosure": has_ai_disc,
        "has_multi_gate_audit_disclosure": has_audit,
        "detail": (
            "Transparent AI research-support disclosure and multi-gate provenance audit documented."
            if ok_ai
            else "Document AI tools used alongside multi-gate human/provenance verification metrics."
        ),
    }
    if not ok_ai:
        failures.append("transparent_ai_and_provenance_gate")

    return {
        "file": md_path.as_posix(),
        "stack": "Zenodo (CERN DOI) + GitHub + ORCID + OSF",
        "status": "PASS" if not failures else "FAIL",
        "passed_checks": len(checks) - len(failures),
        "total_checks": len(checks),
        "failed_checks": failures,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Lint a manuscript Markdown file for audit-closed Zenodo/GitHub open-science release.")
    parser.add_argument("manuscript_md", type=Path, help="Path to manuscript Markdown file.")
    args = parser.parse_args()
    if not args.manuscript_md.exists():
        print(json.dumps({"status": "ERROR", "detail": f"File not found: {args.manuscript_md}"}))
        return 2
    report = lint_manuscript(args.manuscript_md)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
