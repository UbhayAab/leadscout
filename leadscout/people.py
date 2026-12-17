from __future__ import annotations

import re

from bs4 import BeautifulSoup

from .contacts import EMAIL_RE
from .io import stable_id


TITLE_RE = re.compile(r"(?i)\b(Chief Executive Officer|CEO|Founder|Co-Founder|Co Founder|Owner|Managing Director|Director|President|Chief Operating Officer|COO|Chief Technology Officer|CTO|Chief Marketing Officer|CMO|Chief People Officer|Head of [A-Z][\w &-]+|Vice President|VP [A-Z][\w &-]+|Hiring Manager|Recruiter|Talent Acquisition|People Partner|Team Lead|Engineering Lead|Product Lead|Human Resources)\b")
NAME_RE = re.compile(r"\b[A-Z][a-z]{1,30}(?:[-'][A-Z][a-z]{1,30})?(?:\s+[A-Z][a-z]{1,30}(?:[-'][A-Z][a-z]{1,30})?){1,3}\b")
PERSON_PAGES = {"about", "team", "people", "leadership", "founder", "executive", "management", "board", "press", "homepage"}
EMAIL_PATTERNS = ("first.last", "firstlast", "flast", "firstl", "first")
ROLE_WORDS = {"active", "founder", "founders", "cofounder", "cofounders", "entrepreneur", "entrepreneurs",
    "tech", "technology", "team", "member", "members", "leadership", "people", "person", "profile",
    "about", "contact", "careers", "career", "jobs", "job", "home", "homepage", "menu", "navigation",
    "linkedin", "twitter", "instagram", "facebook", "read", "more", "learn", "view", "all", "our", "meet",
    "executive", "executives", "ceo", "cto", "cfo", "coo", "director", "directors", "manager", "managers",
    "president", "owner", "owners", "recruiter", "recruiters", "hiring", "talent", "acquisition", "partner",
    "partners", "engineering", "product", "marketing", "human", "resources", "hr", "staff", "company", "team",
    "co-founder", "head", "of",
    "former", "watch", "video", "batch", "activist", "hedge", "fund", "play", "episode", "news", "article",
    "co", "dr", "doctor", "mr", "mrs", "ms", "prof", "professor", "sir", "madam", "found", "raised",
    "engineer", "engineers", "engineering", "berkeley", "university", "college", "school", "graduate", "student",
    "hands", "ex", "curriculum", "advisor", "advisory", "academy", "te", "kaagaz",
    "chief", "officer", "strategy", "collective", "built", "robotics", "llc", "inc", "limited", "corporation"}
CHROME_PHRASES = re.compile(r"(?i)\b(?:active\s+founders?|tech\s+entrepreneurs?|founder\s+tech\s+entrepreneurs?|meet\s+the\s+team|our\s+team|leadership\s+team)\b")


def _known_emails(contacts: list[dict], company_id: str) -> list[str]:
    return [r["value"].lower() for r in contacts if r.get("company_id") == company_id
            and r.get("type") == "email" and "@" in r.get("value", "")]


def _tokens(name: str) -> list[str]:
    return [t.casefold() for t in re.findall(r"[A-Za-z]+", name)]


def clean_person_name(value: str) -> str:
    """Remove role labels and common page chrome before requiring a plausible full name."""
    name = CHROME_PHRASES.sub(" ", str(value or ""))
    tokens = re.findall(r"[A-Za-z][A-Za-z'-]*", name)
    # Strip navigation and role words at the edges and reject them anywhere else.
    while tokens and tokens[0].casefold().strip("'-") in ROLE_WORDS:
        tokens.pop(0)
    while tokens and tokens[-1].casefold().strip("'-") in ROLE_WORDS:
        tokens.pop()
    if len(tokens) >= 3 and tokens[0].casefold().strip("'-") == tokens[-1].casefold().strip("'-"):
        tokens.pop()
    deduped = []
    for token in tokens:
        if token.casefold().strip("'-") not in {item.casefold().strip("'-") for item in deduped}:
            deduped.append(token)
    tokens = deduped
    if len(tokens) < 2 or len(tokens) > 4:
        return ""
    if any(len(token.strip("'-")) < 2 or token.casefold().strip("'-") in ROLE_WORDS for token in tokens):
        return ""
    return " ".join(token[0].upper() + token[1:] for token in tokens)


def normalized_person_name(value: str) -> str:
    return " ".join(_tokens(clean_person_name(value)))


def _person_rank(row: dict) -> tuple:
    title = str(row.get("title") or "").strip()
    title_quality = int(bool(title) and title.casefold() not in {"team member", "person", "founder"})
    return (int(bool(row.get("known_emails"))), title_quality, len(title),
            int(row.get("source_kind") == "schema_org_person"), -len(row.get("source_url") or ""))


def _merge_person(found: dict, row: dict) -> None:
    key = (row["domain"] or row["company_id"], normalized_person_name(row["name"]))
    current = found.get(key)
    if current is None:
        found[key] = row
        return
    preferred, other = (row, current) if _person_rank(row) > _person_rank(current) else (current, row)
    preferred["known_emails"] = list(dict.fromkeys(current.get("known_emails", []) + row.get("known_emails", [])))
    candidates = {candidate.get("email", "").casefold(): candidate for candidate in
                  current.get("candidate_emails", []) + row.get("candidate_emails", []) if candidate.get("email")}
    preferred["candidate_emails"] = sorted(candidates.values(), key=lambda candidate:
        (bool(candidate.get("inferred")), -float(candidate.get("confidence") or 0), candidate.get("email", "")))
    preferred["candidate_email_count"] = len(preferred["candidate_emails"])
    if not preferred.get("title") or preferred["title"] == "Team member":
        preferred["title"] = other.get("title") or "Team member"
    found[key] = preferred


def _pattern_local(name: str, local: str) -> str | None:
    tokens = _tokens(name)
    if len(tokens) < 2:
        return None
    first, last = tokens[0], tokens[-1]
    expected = {first + "." + last: "first.last", first + last: "firstlast",
                first[0] + last: "flast", first + last[0]: "firstl", first: "first"}
    return expected.get(local.casefold())


def infer_email(name: str, known_addresses: list[str], pattern_hint: str | None = None,
                *, default_domain: str = "") -> list[dict]:
    tokens = _tokens(name)
    if len(tokens) < 2:
        return []
    first, last = tokens[0], tokens[-1]
    domains = sorted({address.rsplit("@", 1)[1].lower() for address in known_addresses if "@" in address}
                     | ({default_domain.lower()} if default_domain and "." in default_domain else set()))
    observed = []
    for address in known_addresses:
        local = address.rsplit("@", 1)[0]
        pattern = _pattern_local(name, local)
        if pattern:
            observed.append(pattern)
    preferred = pattern_hint or next((p for p in EMAIL_PATTERNS if p in observed), None)
    forms = {"first.last": (f"{first}.{last}", 0.34), "firstlast": (first + last, 0.3),
             "flast": (first[0] + last, 0.27), "firstl": (first + last[0], 0.24),
             "first": (first, 0.2)}
    order = ([preferred] if preferred else []) + [p for p in EMAIL_PATTERNS if p != preferred]
    return [{"email": f"{forms[p][0]}@{domain}", "inferred": True, "pattern": p,
             "confidence": 0.84 if pattern_hint == p else (0.76 if p == preferred else forms[p][1]),
             "verification": "unverified_pattern"}
            for domain in domains for p in order]


def _person_record(page: dict, name: str, title: str, source_kind: str, public_emails: list[str], contacts: list[dict]) -> dict:
    company_id = page["company_id"]
    name = clean_person_name(re.sub(r"\s+", " ", name).strip(" ,|-"))
    name_emails = list(dict.fromkeys(email.lower() for email in public_emails
        if _pattern_local(name, email.rsplit("@", 1)[0])))
    if not name_emails:
        name_tokens = _tokens(name)
        name_emails = [email.lower() for email in public_emails if any(
            len(token) > 2 and token in email.rsplit("@", 1)[0].casefold() for token in name_tokens)]
    known_addresses = _known_emails(contacts, company_id)
    # A public person address is evidence too, including when no other company mailbox exists.
    known_addresses.extend(email for email in name_emails if email not in known_addresses)
    candidates = []
    for email in dict.fromkeys(name_emails):
        candidates.append({"email": email, "inferred": False, "pattern": _pattern_local(name, email.rsplit("@", 1)[0]) or "publicly_listed",
                           "confidence": 0.99, "verification": "publicly_listed"})
    existing = {row["email"] for row in candidates}
    candidates.extend(row for row in infer_email(name, known_addresses, default_domain=page.get("domain", ""))
                      if row["email"] not in existing)
    key = (company_id, name.casefold())
    return {"person_id": stable_id(*key), "company_id": company_id, "domain": page.get("domain"),
            "name": name, "title": title or "Team member", "source_url": page.get("url"),
            "source_kind": source_kind, "known_emails": name_emails, "candidate_emails": candidates,
            "candidate_email_count": len(candidates)}


def _names_near_titles(block: str):
    for title_match in TITLE_RE.finditer(block):
        left = block[max(0, title_match.start() - 90):title_match.start()]
        right = block[title_match.end():min(len(block), title_match.end() + 90)]
        candidates = []
        for text, offset in ((left, max(0, title_match.start() - 90)), (right, title_match.end())):
            for name_match in NAME_RE.finditer(text):
                if len(_tokens(name_match.group(0))) < 2:
                    continue
                absolute_start = offset + name_match.start()
                absolute_end = offset + name_match.end()
                distance = min(abs(absolute_start - title_match.start()), abs(absolute_end - title_match.end()))
                candidates.append((distance, name_match.group(0)))
        if candidates:
            yield min(candidates, key=lambda row: (row[0], len(_tokens(row[1])), len(row[1])))[1], title_match.group(1)


def find_people(pages: list[dict], contacts: list[dict] | None = None) -> list[dict]:
    contacts = contacts or []
    found: dict[tuple[str, str], dict] = {}
    for page in pages:
        if page.get("kind") not in PERSON_PAGES or not page.get("text"):
            continue
        public_emails = [match.group(1).lower() for match in EMAIL_RE.finditer(page.get("text", ""))]
        schema_people = page.get("schema_people", [])
        if not schema_people and page.get("html"):
            import json
            for script in BeautifulSoup(page["html"], "html.parser").select('script[type="application/ld+json"]'):
                try:
                    payload = json.loads(script.string or script.get_text())
                except (ValueError, TypeError):
                    continue
                stack = [payload]
                while stack:
                    obj = stack.pop()
                    if isinstance(obj, dict):
                        kind = obj.get("@type", [])
                        if isinstance(kind, str):
                            kind = [kind]
                        if "Person" in kind and obj.get("name"):
                            schema_people.append({"name": obj["name"], "jobTitle": obj.get("jobTitle", ""), "email": obj.get("email", "")})
                        stack.extend(obj.values())
                    elif isinstance(obj, list):
                        stack.extend(obj)
        for person in schema_people:
            if not isinstance(person, dict) or not person.get("name"):
                continue
            name, title = clean_person_name(str(person["name"]).strip()), str(person.get("jobTitle") or "Team member").strip()
            if not name:
                continue
            email = str(person.get("email") or "").strip().lower()
            emails = ([email] if email and EMAIL_RE.fullmatch(email) else []) + public_emails
            row = _person_record(page, name, title, "schema_org_person", emails, contacts)
            _merge_person(found, row)
        blocks = list(page.get("people_blocks") or [])
        if (page.get("source") == "yc_public_profile" and page.get("text")
                and not any(next(_names_near_titles(block), None) for block in blocks)):
            # YC founder cards often render as plain paragraphs rather than marked-up team blocks.
            blocks.append(page["text"])
        elif not blocks:
            blocks = [page["text"]]
        for block in blocks:
            if isinstance(block, dict):
                continue
            block = str(block)
            block_emails = [match.group(1).lower() for match in EMAIL_RE.finditer(block)]
            for name, title in _names_near_titles(block):
                if len(name) > 80:
                    continue
                name = clean_person_name(name)
                if not name:
                    continue
                row = _person_record(page, name, title, "public_page", block_emails + public_emails, contacts)
                _merge_person(found, row)
    people = list(found.values())
    # Learn the domain format from publicly listed person emails, then apply it to
    # other names at that same company. A generic inbox never teaches this pattern.
    pattern_counts = {}
    company_addresses = {}
    for person in people:
        address_rows = _known_emails(contacts, person["company_id"]) + person.get("known_emails", [])
        company_addresses.setdefault(person["company_id"], set()).update(address_rows)
        for address in person.get("known_emails", []):
            pattern = _pattern_local(person["name"], address.rsplit("@", 1)[0])
            if pattern:
                domain = address.rsplit("@", 1)[1].casefold()
                pattern_counts.setdefault((person["company_id"], domain), {}).setdefault(pattern, 0)
                pattern_counts[(person["company_id"], domain)][pattern] += 1
    for person in people:
        learned = {}
        for (company_id, domain), counts in pattern_counts.items():
            if company_id == person["company_id"]:
                learned[domain] = max(counts, key=lambda p: (counts[p], -EMAIL_PATTERNS.index(p)))
        if learned:
            person["learned_email_pattern"] = next(iter(learned.values())) if len(set(learned.values())) == 1 else "mixed"
            candidates = list(person.get("candidate_emails", []))
            existing = {row["email"] for row in candidates}
            for domain, pattern in learned.items():
                for row in infer_email(person["name"], [f"source@{domain}"], pattern):
                    if row["email"] not in existing:
                        candidates.append(row)
                        existing.add(row["email"])
            direct = [row for row in candidates if not row.get("inferred")]
            inferred = [row for row in candidates if row.get("inferred")]
            inferred.sort(key=lambda row: (-float(row.get("confidence") or 0), row.get("email", "")))
            person["candidate_emails"] = direct + inferred
            person["candidate_email_count"] = len(person["candidate_emails"])
    return people
