from __future__ import annotations

import csv
import json
from pathlib import Path

from .contacts import extract_contacts
from .crawl import crawl_companies
from .discovery import discover
from .enrich import enrich_companies
from .io import read_jsonl, stable_id, write_jsonl
from .people import find_people
from .verify import verify_contacts
from .funnel import role_matches
from .jobsearch import infer_team_size
from .relevance import (rank_small_business_companies, region_conflicts, region_evidence,
                        small_business_signals)


FILES = {"discover": "companies.jsonl", "crawl": "pages.jsonl", "contacts": "contacts.jsonl",
         "people": "people.jsonl", "verify": "verified.jsonl", "enrich": "insights.jsonl"}
EMAIL_STATUS_DISPLAY = {"rejected": "invalid"}


def output_dir(config: dict, override: str | Path | None = None) -> Path:
    return Path(override).expanduser().resolve() if override else Path(config["output_dir"])


def stage_discover(config, out, *, limit=None, fetcher=None):
    rows = discover(config, limit=limit, fetcher=fetcher)
    for company in rows:
        company["region_evidence"] = region_evidence(company)
        company["region_conflicts"] = region_conflicts(company)
    if config.get("campaign_type") == "job" and config.get("_profile"):
        profile = config["_profile"]
        filtered = []
        for company in rows:
            jobs = company.get("jobs", [])
            if not jobs:
                if company.get("is_hiring"):
                    filtered.append(company)
                    continue
                company["role_match_status"] = "unknown"
                filtered.append(company)
                continue
            matches = [job for job in jobs if role_matches(job, profile, config.get("_llm_judge"))[0]]
            if matches:
                company["jobs"] = matches
                company["target_match"] = True
                filtered.append(company)
        rows = filtered
    return write_jsonl(out / FILES["discover"], rows)


def stage_crawl(config, out, *, limit=None, fetcher=None, render_js=None):
    companies = read_jsonl(out / FILES["discover"])
    if limit is not None:
        companies = companies[:limit]
    state_path = out / ".cache" / "crawl-complete.json"
    try:
        import json
        completed = set(json.loads(state_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        completed = set()
    path = out / FILES["crawl"]
    def checkpoint(company_id, company_rows):
        write_jsonl(path, company_rows, merge_key="page_id")
        completed.add(company_id)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(sorted(completed)), encoding="utf-8")
    rows = crawl_companies(companies, config, fetcher=fetcher, render_js=render_js, completed=completed, checkpoint=checkpoint)
    count = write_jsonl(path, rows, merge_key="page_id")
    all_pages = read_jsonl(path)
    jobs_by_company = {}
    for page in all_pages:
        for job in page.get("job_listings", []):
            jobs_by_company.setdefault(page.get("company_id"), {}).setdefault((job.get("url"), job.get("title")), job)
    company_path = out / FILES["discover"]
    company_rows = read_jsonl(company_path)
    for company in company_rows:
        discovered = company.get("jobs", [])
        known = {(job.get("url"), job.get("title")) for job in discovered}
        discovered.extend(job for key, job in jobs_by_company.get(company.get("company_id"), {}).items() if key not in known)
        company["jobs"] = discovered
    for company in company_rows:
        company["region_evidence"] = region_evidence(company, [p for p in all_pages if p.get("company_id") == company.get("company_id")])
        company["region_conflicts"] = region_conflicts(company, [p for p in all_pages if p.get("company_id") == company.get("company_id")])
        if config.get("country") == "IN":
            company["business_size_signals"] = small_business_signals(company, all_pages)
    if config.get("country") == "IN":
        target_limit = int(config.get("_target_company_limit", config["limits"]["max_companies"]))
        company_rows = rank_small_business_companies(company_rows, target_limit)
    write_jsonl(company_path, company_rows)
    return count


def stage_contacts(config, out):
    companies = read_jsonl(out / FILES["discover"])
    company_ids = {row["company_id"] for row in companies}
    pages = [row for row in read_jsonl(out / FILES["crawl"]) if row.get("company_id") in company_ids]
    rows = extract_contacts(pages, {r["company_id"]: r for r in companies})
    return write_jsonl(out / FILES["contacts"], rows)


def stage_people(config, out):
    company_ids = {row["company_id"] for row in read_jsonl(out / FILES["discover"])}
    pages = [row for row in read_jsonl(out / FILES["crawl"]) if row.get("company_id") in company_ids]
    rows = find_people(pages, read_jsonl(out / FILES["contacts"]))
    return write_jsonl(out / FILES["people"], rows)


def stage_verify(config, out, *, checker=None):
    kwargs = {"checker": checker} if checker else {}
    contact_rows = [r for r in read_jsonl(out / FILES["contacts"]) if r.get("type") == "email"]
    people = read_jsonl(out / FILES["people"])
    for person in people:
        for candidate in person.get("candidate_emails", []):
            contact_rows.append({"company_id": person.get("company_id"), "contact_id": stable_id(person.get("person_id"), candidate.get("email")),
                "person_id": person.get("person_id"), "type": "email", "value": candidate.get("email", ""),
                "inferred": candidate.get("inferred", True), "confidence": candidate.get("confidence", 0),
                "pattern": candidate.get("pattern", ""), "origin": "person_pattern"})
    by_address = {}
    for contact in contact_rows:
        address = contact.get("value", "").lower()
        if address in by_address:
            prior = by_address[address]
            for key in ("person_id", "confidence", "pattern", "origin"):
                if contact.get(key) is not None and (prior.get(key) is None or key == "confidence" and contact.get(key, 0) > prior.get(key, 0)):
                    prior[key] = contact[key]
            if not contact.get("inferred"):
                prior["inferred"] = False
        else:
            by_address[address] = contact
    contact_rows = list(by_address.values())
    # Spend the bounded SMTP probe budget on person-level candidates before shared inboxes.
    contact_rows.sort(key=lambda row: (not bool(row.get("person_id")),
        bool(row.get("inferred")), -float(row.get("confidence") or 0), row.get("value", "")))
    rows = verify_contacts(contact_rows, config, out / ".cache" / "verification.json", **kwargs)
    contact_by_id = {r["contact_id"]: r for r in contact_rows}
    for row in rows:
        if row.get("outcome") == "rejected":
            row["outcome"] = "invalid"
        source = contact_by_id.get(row.get("contact_id"), {})
        row.update({key: source.get(key) for key in ("person_id", "confidence", "pattern", "origin") if source.get(key) is not None})
        row["inferred"] = bool(source.get("inferred"))
    by_person = {}
    for row in rows:
        if row.get("person_id"):
            by_person.setdefault(row["person_id"], []).append(row)
    status_rank = {"deliverable": 0, "catch_all": 1, "unknown": 2, "rejected": 3, "invalid": 3}
    for person in people:
        choices = sorted(by_person.get(person.get("person_id"), []), key=lambda row: (
            status_rank.get(row.get("outcome"), 4), -float(row.get("confidence") or 0),
            row.get("inferred", True), row.get("address", "")))
        best = choices[0] if choices else None
        person["best_email"] = best.get("address", "") if best else ""
        person["email_status"] = EMAIL_STATUS_DISPLAY.get(best.get("outcome"), best.get("outcome", "unknown")) if best else "unknown"
        person["email_confidence"] = float(best.get("confidence") or 0) if best else 0
        person["email_inferred"] = bool(best.get("inferred")) if best else False
        person["email_pattern"] = best.get("pattern", "") if best else ""
        if person["email_status"] == "unknown":
            person["email_status_reason"] = (best.get("unknown_reason") if best else None) or (
                "no_pattern" if not person.get("candidate_emails") else "verification_unavailable")
    write_jsonl(out / FILES["people"], people, merge_key="person_id")
    return write_jsonl(out / FILES["verify"], rows)


def stage_enrich(config, out):
    rows = enrich_companies(read_jsonl(out / FILES["discover"]), read_jsonl(out / FILES["crawl"]), config)
    by_company = {}
    for page in read_jsonl(out / FILES["crawl"]):
        signal = infer_team_size(page.get("text", ""))
        if signal.get("employee_count") is not None:
            by_company.setdefault(page.get("company_id"), signal)
    for row in rows:
        if row.get("company_id") in by_company:
            row["team_size_signal"] = by_company[row["company_id"]]
    return write_jsonl(out / FILES["enrich"], rows)


def score_lead(company, person=None, contacts=None, verification=None, insight=None, weights=None):
    weights = weights or {"website": 10, "public_contact": 15, "verified_email": 25, "catch_all": 8,
                          "decision_maker": 20, "insights": 10, "target_match": 12}
    contacts = contacts or []
    score = 0
    reasons = []
    if company.get("website"):
        score += weights.get("website", 0); reasons.append("website")
    if contacts:
        score += weights.get("public_contact", 0); reasons.append("public_contact")
    outcome = verification.get("outcome") if verification else ""
    if outcome == "deliverable":
        score += weights.get("verified_email", 0); reasons.append("verified_email")
    elif outcome == "catch_all":
        score += weights.get("catch_all", 0); reasons.append("catch_all_unconfirmed")
    if person and person.get("title"):
        score += weights.get("decision_maker", 0); reasons.append("public_decision_maker")
    if insight and (insight.get("likely_pain_points") or insight.get("service_matches")):
        score += weights.get("insights", 0); reasons.append("context_signals")
    if company.get("target_match"):
        score += weights.get("target_match", 0); reasons.append("campaign_target_match")
    if company.get("region_evidence"):
        score += weights.get("region_evidence", 5); reasons.append("region_evidence")
    elif company.get("country") in {"AE", "IN"}:
        score = max(0, score - weights.get("region_unverified_penalty", 12)); reasons.append("region_unverified")
    if company.get("region_conflicts"):
        score = max(0, score - weights.get("region_conflict_penalty", 15)); reasons.append("region_conflict")
    size = company.get("business_size_signals") or {}
    if size.get("small_business_match"):
        score += weights.get("small_business_match", 8); reasons.append("small_business_evidence")
    if size.get("large_company_signals"):
        score = max(0, score - weights.get("large_company_penalty", 20)); reasons.append("large_company_signal")
    if size.get("non_operating_signals"):
        score = max(0, score - weights.get("non_operating_penalty", 30)); reasons.append("non_operating_company_signal")
    return min(score, 100), reasons


def score_rows(config, out):
    companies = read_jsonl(out / FILES["discover"])
    people = read_jsonl(out / FILES["people"])
    contacts = read_jsonl(out / FILES["contacts"])
    verifies = read_jsonl(out / FILES["verify"])
    insights = read_jsonl(out / FILES["enrich"])
    verify_by_id = {r.get("contact_id"): r for r in verifies}
    verify_by_address = {r.get("address"): r for r in verifies}
    contact_by_company: dict[str, list[dict]] = {}
    for row in contacts:
        contact_by_company.setdefault(row.get("company_id", ""), []).append(row)
    person_by_company: dict[str, list[dict]] = {}
    for row in people:
        person_by_company.setdefault(row.get("company_id", ""), []).append(row)
    insight_by_id = {r.get("company_id"): r for r in insights}
    weights = config.get("scoring", {}).get("weights", {})
    mode = config.get("scoring", {}).get("row_mode", "company")
    rows = []
    for company in companies:
        if mode == "person":
            candidates = person_by_company.get(company["company_id"], []) or [None]
        else:
            candidates = [None]
        for person in candidates:
            matching_contacts = contact_by_company.get(company["company_id"], [])
            if person:
                direct_person_emails = set(person.get("known_emails", []))
                emails = [c for c in matching_contacts if c.get("type") == "email" and c.get("value") in direct_person_emails]
            else:
                emails = [c for c in matching_contacts if c.get("type") == "email"]
            candidate = (person.get("candidate_emails", []) or [None])[0] if person else None
            selected_email = ((person or {}).get("best_email") or (emails[0].get("value", "") if emails else "")
                              or (candidate.get("email", "") if candidate else ""))
            best_verification = next((verify_by_id.get(c.get("contact_id")) for c in emails if verify_by_id.get(c.get("contact_id"))), None)
            if not best_verification and selected_email:
                best_verification = verify_by_address.get(selected_email.lower())
            score, reasons = score_lead(company, person, matching_contacts, best_verification, insight_by_id.get(company["company_id"]), weights)
            rows.append({"lead_id": stable_id(company.get("company_id"), person.get("person_id") if person else "company"),
                "company_id": company.get("company_id"), "company": company.get("name"), "domain": company.get("domain"),
                "website": company.get("website"), "country": company.get("country", ""), "sector": company.get("sector", ""),
                "source_url": company.get("source_url", ""),
                "region_evidence": company.get("region_evidence", []),
                "region_conflicts": company.get("region_conflicts", []),
                "small_business_evidence": (company.get("business_size_signals") or {}).get("evidence", []),
                "small_business_evidence_present": (company.get("business_size_signals") or {}).get("small_business_evidence_present", False),
                "small_business_match": (company.get("business_size_signals") or {}).get("small_business_match", False),
                "large_company_signals": (company.get("business_size_signals") or {}).get("large_company_signals", []),
                "non_operating_signals": (company.get("business_size_signals") or {}).get("non_operating_signals", []),
                "person": person.get("name", "") if person else "", "title": person.get("title", "") if person else "",
                "email": selected_email, "email_inferred": bool(not emails and person and person.get("email_inferred")),
                "email_status": (EMAIL_STATUS_DISPLAY.get(best_verification.get("outcome"), best_verification.get("outcome", "unknown"))
                                 if best_verification else (person.get("email_status", "unknown") if person else "unknown")),
                "email_confidence": person.get("email_confidence", candidate.get("confidence", 0) if candidate else 0) if person else 0,
                "email_pattern": person.get("email_pattern", candidate.get("pattern", "") if candidate else "") if person else "",
                "contact_count": len(matching_contacts), "pain_points": "; ".join(insight_by_id.get(company["company_id"], {}).get("likely_pain_points", [])),
                "score": score, "score_reasons": ";".join(reasons), "source": company.get("source", "")})
    return rows


def stage_score(config, out):
    rows = score_rows(config, out)
    return write_jsonl(out / "scored.jsonl", rows)


def stage_export(config, out):
    stage_score(config, out)
    rows = read_jsonl(out / "scored.jsonl")
    path = out / "leads.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["company_id", "company", "domain", "website", "country", "sector", "region_evidence", "region_conflicts", "small_business_evidence_present", "small_business_match", "small_business_evidence", "large_company_signals", "non_operating_signals", "person", "title", "email", "email_inferred", "email_status", "email_confidence", "email_pattern", "contact_count", "pain_points", "score", "score_reasons", "source", "source_url"]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def run_all(config, *, output: str | Path | None = None, max_companies: int | None = None, render_js=None,
            fetcher=None, checker=None):
    out = output_dir(config, output)
    out.mkdir(parents=True, exist_ok=True)
    target_limit = int(config["limits"]["max_companies"])
    if max_companies is not None:
        target_limit = min(target_limit, int(max_companies))
    config["limits"]["max_companies"] = target_limit
    config["_target_company_limit"] = target_limit
    discovery_limit = max(target_limit, int(config["limits"].get("discovery_pool_size", target_limit))) if config.get("country") == "IN" else target_limit
    counts = {}
    counts["discovery_candidates"] = stage_discover(config, out, limit=discovery_limit, fetcher=fetcher)
    counts["pages"] = stage_crawl(config, out, limit=discovery_limit, fetcher=fetcher, render_js=render_js)
    counts["companies"] = len(read_jsonl(out / FILES["discover"]))
    if config.get("campaign_type") == "job":
        counts["roles"] = sum(len(company.get("jobs", [])) for company in read_jsonl(out / FILES["discover"]))
    counts["contacts"] = stage_contacts(config, out)
    counts["people"] = stage_people(config, out)
    counts["verified"] = stage_verify(config, out, checker=checker)
    counts["insights"] = stage_enrich(config, out)
    counts["leads"] = stage_export(config, out)
    companies = read_jsonl(out / FILES["discover"])
    people = read_jsonl(out / FILES["people"])
    verified = read_jsonl(out / FILES["verify"])
    unknown_by_reason: dict[str, int] = {}
    for row in verified:
        if row.get("outcome") == "unknown":
            reason = row.get("unknown_reason") or "verification_unclassified"
            unknown_by_reason[reason] = unknown_by_reason.get(reason, 0) + 1
    no_pattern_people = sum(1 for row in people if row.get("email_status") == "unknown" and row.get("email_status_reason") == "no_pattern")
    person_unknown_by_reason: dict[str, int] = {}
    for person in people:
        if person.get("email_status") == "unknown":
            reason = person.get("email_status_reason") or "verification_unclassified"
            person_unknown_by_reason[reason] = person_unknown_by_reason.get(reason, 0) + 1
    summary = {"counts": counts.copy(), "company_relevance": {
        "with_region_evidence": sum(bool(c.get("region_evidence")) for c in companies),
        "with_region_conflicts": sum(bool(c.get("region_conflicts")) for c in companies),
        "with_small_business_evidence": sum(bool((c.get("business_size_signals") or {}).get("small_business_evidence_present")) for c in companies),
        "with_size_evidence": sum(any(s.get("kind") in {"small_employee_count", "medium_employee_count", "large_employee_count"}
                                       for s in (c.get("business_size_signals") or {}).get("evidence", [])) for c in companies),
        "small_business_match": sum(bool((c.get("business_size_signals") or {}).get("small_business_match")) for c in companies),
        "large_company_signal": sum(bool((c.get("business_size_signals") or {}).get("large_company_signals")) for c in companies),
        "non_operating_signal": sum(bool((c.get("business_size_signals") or {}).get("non_operating_signals")) for c in companies)},
        "email_status": {status: sum(1 for p in people if p.get("email_status") == status)
                         for status in ("deliverable", "catch_all", "invalid", "unknown")},
        "unknown_reasons": person_unknown_by_reason,
        "unknown_contact_reasons": unknown_by_reason,
        "unknown_without_pattern": no_pattern_people}
    (out / "run_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    counts["run_summary"] = summary
    return counts
