from __future__ import annotations

import re


SIZE_PATTERNS = (
    re.compile(r"(?i)\b(?:team|company|organization|employees|staff|people)\D{0,30}(\d{1,6})\s*(?:-|to|\u2013|\u2014)\s*(\d{1,6})\s*(?:employees|people|staff|team members)?\b"),
    re.compile(r"(?i)\b(\d{1,6})\+\s*(?:employees|people|staff|team members)\b"),
    re.compile(r"(?i)\b(?:team size|employees|staff)\D{0,12}(\d{1,6})\b"),
)


def size_signals(pages: list[dict], company_id: str) -> list[dict]:
    found = []
    seen = set()
    for page in pages:
        if page.get("company_id") != company_id:
            continue
        text = page.get("text", "")
        for pattern in SIZE_PATTERNS:
            for match in pattern.finditer(text):
                values = [int(v) for v in match.groups() if v]
                if not values or any(v > 2_000_000 for v in values):
                    continue
                key = tuple(values)
                if key in seen:
                    continue
                seen.add(key)
                found.append({"min": values[0], "max": values[1] if len(values) > 1 else None,
                    "source_url": page.get("url"), "evidence": match.group(0)[:160],
                    "basis": "public_page_text", "confidence": "unverified_signal"})
    return found
