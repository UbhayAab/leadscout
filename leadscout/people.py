from __future__ import annotations

import re

from bs4 import BeautifulSoup

from .contacts import EMAIL_RE
from .io import stable_id


TITLE_RE = re.compile(r"(?i)\b(Chief Executive Officer|CEO|Founder|Co-Founder|Co Founder|Owner|Managing Director|Director|President|Chief Operating Officer|COO|Chief Technology Officer|CTO|Chief Marketing Officer|CMO|Chief People Officer|Head of [A-Z][\w &-]+|Vice President|VP [A-Z][\w &-]+|Hiring Manager|Recruiter|Talent Acquisition|People Partner|Team Lead|Engineering Lead|Product Lead|Human Resources)\b")
NAME_RE = re.compile(r"\b[A-Z][a-z]{1,30}(?:[-'][A-Z][a-z]{1,30})?(?:\s+[A-Z][a-z]{1,30}(?:[-'][A-Z][a-z]{1,30})?){1,3}\b")
PERSON_PAGES = {"about", "team", "people", "leadership", "homepage"}


def _known_emails(contacts: list[dict], company_id: str) -> list[str]:
    return [r["value"] for r in contacts if r.get("company_id") == company_id and r.get("type") == "email"]


def _tokens(name: str) -> list[str]:
    return [t.casefold() for t in re.findall(r"[A-Za-z]+", name)]


def infer_email(name: str, known_addresses: list[str]) -> list[dict]:
    tokens = _tokens(name)
    if len(tokens) < 2:
        return []
    first, last = tokens[0], tokens[-1]
    domains = sorted({address.rsplit("@", 1)[1].lower() for address in known_addresses if "@" in address})
    patterns = [(f"{first}.{last}", "first.last"), (first + last, "firstlast"), (first[0] + last, "flast"),
                (first + last[0], "firstl"), (first, "first")]
    return [{"email": f"{local}@{domain}", "inferred": True, "pattern": label, "verification": "unverified_pattern"}
            for domain in domains for local, label in patterns]


def find_people(pages: list[dict], contacts: list[dict] | None = None) -> list[dict]:
    contacts = contacts or []
    found: dict[tuple[str, str], dict] = {}
    for page in pages:
        if page.get("kind") not in PERSON_PAGES or not page.get("text"):
            continue
        blocks = page.get("people_blocks", [])
        # JSON-LD is often present even when the rendered team page is sparse.
        html = page.get("html", "") or ""
        for script in BeautifulSoup(html, "html.parser").select('script[type="application/ld+json"]'):
            try:
                import json
                payload = json.loads(script.string or script.get_text())
            except (ValueError, TypeError):
                continue
            objects = payload if isinstance(payload, list) else [payload]
            for obj in objects:
                if isinstance(obj, dict) and obj.get("@graph"):
                    objects.extend(x for x in obj["@graph"] if isinstance(x, dict))
            for obj in objects:
                if not isinstance(obj, dict):
                    continue
                kind = obj.get("@type", [])
                if isinstance(kind, str):
                    kind = [kind]
                if "Person" not in kind or not obj.get("name"):
                    continue
                name = str(obj["name"]).strip()
                title = str(obj.get("jobTitle") or "Team member").strip()
                key = (page["company_id"], name.casefold())
                known = _known_emails(contacts, page["company_id"])
                direct = [m.group(1).lower() for m in EMAIL_RE.finditer(html)]
                name_tokens = _tokens(name)
                people_emails = [address for address in direct if any(token in address.partition("@")[0] for token in name_tokens)]
                found[key] = {"person_id": stable_id(*key), "company_id": page["company_id"], "domain": page.get("domain"),
                    "name": name, "title": title, "source_url": page.get("url"), "source_kind": "schema_org_person",
                    "known_emails": [str(obj["email"]).lower()] if obj.get("email") else people_emails,
                    "candidate_emails": infer_email(name, known), "candidate_email_count": len(infer_email(name, known))}
        if not blocks:
            blocks = [page["text"]]
        for block in blocks:
            title_matches = list(TITLE_RE.finditer(block))
            names = list(NAME_RE.finditer(block))
            for tm in title_matches:
                before = block[max(0, tm.start() - 90):tm.start()]
                after = block[tm.end():tm.end() + 90]
                candidates = list(NAME_RE.finditer(before + " " + after))
                if not candidates:
                    continue
                # Prefer a name on the same line, then the nearest adjacent name.
                lines = block.splitlines()
                title_line = next((line for line in lines if tm.group(0).casefold() in line.casefold()), "")
                same_line = list(NAME_RE.finditer(title_line))
                name = (same_line[0].group(0) if same_line else candidates[-1].group(0)).strip()
                if len(_tokens(name)) < 2 or len(name) > 80:
                    continue
                key = (page["company_id"], name.casefold())
                known = _known_emails(contacts, page["company_id"])
                direct = [m.group(1).lower() for m in EMAIL_RE.finditer(block)]
                people_emails = [e for e in direct if any(t in e.split("@")[0] for t in _tokens(name))]
                found[key] = {"person_id": stable_id(*key), "company_id": page["company_id"], "domain": page.get("domain"),
                    "name": name, "title": tm.group(1), "source_url": page.get("url"), "source_kind": "public_page",
                    "known_emails": people_emails, "candidate_emails": infer_email(name, known),
                    "candidate_email_count": len(infer_email(name, known))}
    return list(found.values())
