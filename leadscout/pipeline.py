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


FILES = {"discover": "companies.jsonl", "crawl": "pages.jsonl", "contacts": "contacts.jsonl",
         "people": "people.jsonl", "verify": "verified.jsonl", "enrich": "insights.jsonl"}
EMAIL_STATUS_DISPLAY = {"rejected": "invalid"}


def output_dir(config: dict, override: str | Path | None = None) -> Path:
    return Path(override).expanduser().resolve() if override else Path(config["output_dir"])


def stage_discover(config, out, *, limit=None, fetcher=None):
    rows = discover(config, limit=limit, fetcher=fetcher)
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
    return write_jsonl(out / FILES["discover"], rows, merge_key="company_id")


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
    write_jsonl(company_path, company_rows, merge_key="company_id")
    return count


def stage_contacts(config, out):
    companies = read_jsonl(out / FILES["discover"])
    pages = read_jsonl(out / FILES["crawl"])
    rows = extract_contacts(pages, {r["company_id"]: r for r in companies})
    return write_jsonl(out / FILES["contacts"], rows, merge_key="contact_id")


def stage_people(config, out):
    rows = find_people(read_jsonl(out / FILES["crawl"]), read_jsonl(out / FILES["contacts"]))
    return write_jsonl(out / FILES["people"], rows, merge_key="person_id")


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
    write_jsonl(out / FILES["people"], people, merge_key="person_id")
    return write_jsonl(out / FILES["verify"], rows, merge_key="verification_id")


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
    return write_jsonl(out / FILES["enrich"], rows, merge_key="company_id")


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
    return write_jsonl(out / "scored.jsonl", rows, merge_key="lead_id")


def stage_export(config, out):
    stage_score(config, out)
    rows = read_jsonl(out / "scored.jsonl")
    path = out / "leads.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["company_id", "company", "domain", "website", "country", "sector", "person", "title", "email", "email_inferred", "email_status", "email_confidence", "email_pattern", "contact_count", "pain_points", "score", "score_reasons", "source", "source_url"]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def run_all(config, *, output: str | Path | None = None, max_companies: int | None = None, render_js=None,
            fetcher=None, checker=None):
    out = output_dir(config, output)
    out.mkdir(parents=True, exist_ok=True)
    if max_companies is not None:
        config["limits"]["max_companies"] = min(int(config["limits"]["max_companies"]), int(max_companies))
    counts = {}
    counts["companies"] = stage_discover(config, out, limit=config["limits"]["max_companies"], fetcher=fetcher)
    counts["pages"] = stage_crawl(config, out, limit=config["limits"]["max_companies"], fetcher=fetcher, render_js=render_js)
    if config.get("campaign_type") == "job":
        counts["roles"] = sum(len(company.get("jobs", [])) for company in read_jsonl(out / FILES["discover"]))
    counts["contacts"] = stage_contacts(config, out)
    counts["people"] = stage_people(config, out)
    counts["verified"] = stage_verify(config, out, checker=checker)
    counts["insights"] = stage_enrich(config, out)
    counts["leads"] = stage_export(config, out)
    return counts
