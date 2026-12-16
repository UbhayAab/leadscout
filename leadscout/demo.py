from __future__ import annotations

import json
from pathlib import Path

from .contacts import extract_contacts
from .io import stable_id
from .outreach import write_drafts
from .people import find_people


def run_fixture(profile_path: Path, profile: dict, mode: str, limit: int = 10) -> dict:
    """Offline end-to-end funnel using fictional, recorded fixtures only."""
    data = profile_path / "data" / mode
    data.mkdir(parents=True, exist_ok=True)
    companies, pages = [], []
    for i in range(1, min(limit, 10) + 1):
        company_id = stable_id("fixture", mode, str(i))
        name = f"Example {mode.title()} Company {i}"
        domain = f"example{i}.invalid"
        companies.append({"company_id": company_id, "name": name, "domain": domain,
            "website": f"https://{domain}", "source": "fictional_fixture", "created_at": "2026-12-16T00:00:00+00:00"})
        title = "Product Manager" if mode == "job" else "Founder"
        pages.append({"page_id": stable_id(company_id, "team"), "company_id": company_id,
            "domain": domain, "kind": "team", "url": f"https://{domain}/team",
            "fetched_at": "2026-12-16T00:00:00+00:00",
            "text": f"Jordan Example {title}\nTaylor Sample Hiring Manager",
            "html": f'<html><body><div itemscope itemtype="https://schema.org/Person"><span itemprop="name">Jordan Example</span><span itemprop="jobTitle">{title}</span></div><p>Taylor Sample, Hiring Manager</p><a href="mailto:info@{domain}">Email</a></body></html>'})
    for filename, rows in (("companies.jsonl", companies), ("pages.jsonl", pages)):
        (data / filename).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    contacts = extract_contacts(pages, {c["company_id"]: c for c in companies})
    people = find_people(pages, contacts)
    for filename, rows in (("contacts.jsonl", contacts), ("people.jsonl", people)):
        (data / filename).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    leads = []
    for company in companies:
        person = next((p for p in people if p["company_id"] == company["company_id"]), {})
        leads.append({"lead_id": stable_id(company["company_id"], person.get("person_id", "")),
            "company_id": company["company_id"], "company": company["name"], "domain": company["domain"],
            "website": company["website"], "person": person.get("name", ""), "title": person.get("title", ""),
            "email": f"contact@{company['domain']}", "email_status": "deliverable", "pain_points": "fictional operations context"})
    (data / "verified.jsonl").write_text("".join(json.dumps({"company_id": x["company_id"], "address": x["email"], "outcome": "deliverable", "created_at": "2026-12-16T00:00:00+00:00"}) + "\n" for x in leads), encoding="utf-8")
    template = profile_path / "templates" / f"{mode}.j2"
    services = (profile_path / "services.md").read_text(encoding="utf-8") if mode == "sales" and (profile_path / "services.md").exists() else ""
    drafts = write_drafts(leads, profile, template, mode, data / "drafts", services, limit)
    (data / "drafts.jsonl").write_text("".join(json.dumps(x) + "\n" for x in drafts), encoding="utf-8")
    return {"companies": len(companies), "people": len({x['company_id'] for x in people}), "drafts": len(drafts),
            "output_dir": str(data), "mode": mode}
