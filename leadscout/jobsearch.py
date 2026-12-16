from __future__ import annotations

import re


PRIORITY = ("hiring manager", "team lead", "engineering lead", "product lead", "founder", "co-founder",
            "recruiter", "talent acquisition", "human resources", "people partner", "director", "head of")
TEAM_PATTERNS = (re.compile(r"(?i)\b(?:team of|employees?:|staff of|company size:?\s*)(\d{1,6})\b"),
                 re.compile(r"(?i)\b(\d{1,6})\s*(?:employees|team members|people)\b"))


def select_outreach_people(people: list[dict], *, per_company: int = 2) -> list[dict]:
    """Choose up to N distinct public contacts per employer by role relevance."""
    grouped = {}
    for person in people:
        grouped.setdefault(person.get("company_id", ""), []).append(person)
    selected = []
    for company_id, rows in grouped.items():
        def rank(row):
            title = str(row.get("title", "")).casefold()
            tier = next((i for i, marker in enumerate(PRIORITY) if marker in title), len(PRIORITY))
            return tier, str(row.get("name", "")).casefold()
        selected.extend(sorted(rows, key=rank)[:per_company])
    return selected


def infer_team_size(text: str) -> dict:
    """Return a numeric team-size signal only when the page states a count."""
    for pattern in TEAM_PATTERNS:
        match = pattern.search(text or "")
        if match:
            count = int(match.group(1))
            if 1 <= count <= 1_000_000:
                return {"employee_count": count, "evidence": match.group(0), "method": "public_text_pattern"}
    return {"employee_count": None, "evidence": "", "method": "not_observed"}


def company_question(company: str, title: str, insight: str = "") -> str:
    subject = insight.split(";")[0].strip() if insight else (title or "the role")
    return f"For the {title or 'open'} role at {company}, what would you most like the person to improve first around {subject}?"


def readylist(rows: list[dict], *, per_company: int = 2) -> list[dict]:
    """Only return positively verified people, grouped under a company cap."""
    return select_outreach_people([row for row in rows if row.get("email_status") == "deliverable" and row.get("email")],
                                  per_company=per_company)
