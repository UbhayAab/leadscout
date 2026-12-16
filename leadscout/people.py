from __future__ import annotations

import re

from bs4 import BeautifulSoup

from .contacts import EMAIL_RE
from .io import stable_id


TITLE_RE = re.compile(r"(?i)\b(Chief Executive Officer|CEO|Founder|Co-Founder|Owner|Managing Director|Director|President|Chief Operating Officer|COO|Chief Technology Officer|CTO|Chief Marketing Officer|CMO|Head of [A-Z][\w &-]+|Vice President|VP [A-Z][\w &-]+)\b")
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
                name = candidates[-1].group(0).strip()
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
