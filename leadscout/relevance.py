from __future__ import annotations

import re
from urllib.parse import urlparse


REGIONS = {
    "AE": ("united arab emirates", "uae", "dubai", "abu dhabi", "sharjah", "ajman", "ras al khaimah", "fujairah", "umm al quwain"),
    "IN": ("india", "bengaluru", "bangalore", "mumbai", "delhi", "gurugram", "gurgaon", "hyderabad", "chennai", "pune", "kolkata", "ahmedabad", "noida"),
}
PHONE_PREFIX = {"AE": ("+971", "00971"), "IN": ("+91", "0091", "091")}
COUNTRY_NAMES = {"AE": ("united arab emirates", "uae"), "IN": ("india", "indian")}
FOREIGN_TERMS = {"AE": ("india", "indian", "united states", "usa", "united kingdom", "uk", "singapore"),
                 "IN": ("united arab emirates", "uae", "united states", "usa", "united kingdom", "uk", "singapore")}
FOREIGN_PHONE_PREFIX = {"AE": ("+91", "0091", "+1", "001", "+44", "0044", "+65", "0065"),
                        "IN": ("+971", "00971", "+1", "001", "+44", "0044", "+65", "0065")}

_PHONE_RE = re.compile(r"(?<!\w)(?:\+\d{1,3}|00\d{1,3})[\s().-]*\d[\d\s().-]{5,}\d")


def region_evidence(company: dict, pages: list[dict] | None = None) -> list[dict]:
    """Return auditable positive geography signals without trusting campaign country labels."""
    country = str(company.get("country") or "").upper()
    aliases = REGIONS.get(country, ())
    if not aliases:
        return []
    evidence = []

    def add(kind: str, text: str, source: str):
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        if text:
            item = {"kind": kind, "evidence": text[:180], "source_url": source or company.get("source_url", "")}
            if item not in evidence:
                evidence.append(item)

    # YC metadata and configured source geography are evidence only when the source record
    # itself contains a country or city signal. The campaign's country field alone is not.
    source_text = " ".join(str(company.get(k) or "") for k in ("location", "regions", "all_locations", "tags", "country_metadata", "region_source_text"))
    for alias in aliases:
        match = re.search(rf"(?i)(?<![\w]){re.escape(alias)}(?![\w])", source_text)
        if match:
            add("source_geography", match.group(0), company.get("source_url", ""))
    domain = str(company.get("domain") or "").lower()
    suffix = {"AE": (".ae", ".دبي"), "IN": (".in",)}.get(country, ())
    if any(domain.endswith(item) for item in suffix):
        add("cctld", domain.rsplit(".", 1)[-1], company.get("website", ""))

    for page in pages or []:
        text = " ".join([str(page.get("text") or ""), " ".join(map(str, page.get("addresses") or []))])
        for alias in aliases:
            match = re.search(rf"(?i)(?<![\w]){re.escape(alias)}(?![\w])", text)
            if match:
                add("page_geography", match.group(0), page.get("url", ""))
        for phone in _PHONE_RE.findall(text):
            compact = re.sub(r"[\s().-]", "", phone)
            if compact.startswith(PHONE_PREFIX.get(country, ())):
                add("phone_prefix", compact[:6], page.get("url", ""))
    return evidence


def region_conflicts(company: dict, pages: list[dict] | None = None) -> list[dict]:
    """Record explicit foreign source geography and structured contact signals for down-scoring."""
    country = str(company.get("country") or "").upper()
    if country not in FOREIGN_TERMS:
        return []
    conflicts = []

    def add(kind: str, text: str, source: str):
        item = {"kind": kind, "evidence": re.sub(r"\s+", " ", text).strip()[:160],
                "source_url": source or company.get("source_url", "")}
        if item["evidence"] and item not in conflicts:
            conflicts.append(item)

    source_text = " ".join(str(company.get(k) or "") for k in ("location", "regions", "all_locations", "tags", "region_source_text"))
    for term in FOREIGN_TERMS[country]:
        match = re.search(rf"(?i)(?<![\w]){re.escape(term)}(?![\w])", source_text)
        if match:
            add("foreign_source_geography", match.group(0), company.get("source_url", ""))
    for page in pages or []:
        for address in page.get("addresses") or []:
            for term in FOREIGN_TERMS[country]:
                match = re.search(rf"(?i)(?<![\w]){re.escape(term)}(?![\w])", str(address))
                if match:
                    add("foreign_address", match.group(0), page.get("url", ""))
        text = str(page.get("text") or "")
        for phone in _PHONE_RE.findall(text):
            compact = re.sub(r"[\s().-]", "", phone)
            if compact.startswith(FOREIGN_PHONE_PREFIX[country]):
                add("foreign_phone_prefix", compact[:7], page.get("url", ""))
    return conflicts


SIZE_SIGNAL_PATTERNS = (
    ("msme_registration", re.compile(r"(?i)\b(?:udyam\s+(?:registration|certificate|registered|number|no\.? )|(?:msme|micro,?\s+small\s+and\s+medium\s+enterprise)\s+(?:registration|registered|certificate|certified)|registered\s+as\s+(?:an?\s+)?(?:msme|micro,?\s+small\s+and\s+medium\s+enterprise))\b")),
    ("msme_mention", re.compile(r"(?i)\b(?:udyam|msme|micro,?\s+small\s+and\s+medium\s+enterprise)s?\b")),
    ("private_limited", re.compile(r"(?i)\b(?:private\s+limited|pvt\.?\s*ltd\.?|private\s+limited\s+company)\b")),
    ("employee_count", re.compile(r"(?i)\b(?:team\s+size|company\s+size|employee\s+count|staff\s+count|workforce\s+size)\s*[:#]?\s*(\d{1,6})(?:\s*(?:-|to)\s*(\d{1,6}))?\s*(?:employees|people|staff|team members)?\b|\b(?:our\s+team\s+has|we\s+have)\s+(\d{1,6})(?:\s*(?:-|to)\s*(\d{1,6}))?\s*(?:employees|people|staff|team members)\b|\b(\d{1,6})\s*(?:-|to)\s*(\d{1,6})\s*employees\b|\b(\d{1,6})\+?\s+employees\b")),
    ("early_funding_stage", re.compile(r"(?i)\b(?:pre[- ]seed|seed(?:-stage)?|series\s+[ab])\b")),
    ("india_business_directory", re.compile(r"(?i)\b(?:IndiaMART|TradeIndia|Justdial)\b")),
)
LARGE_FUNDING_RE = re.compile(r"(?i)\b(?:series\s+[c-z]|unicorn|\$\s?\d+(?:\.\d+)?\s?(?:billion|bn)|\d+(?:\.\d+)?\s?(?:billion|bn)\s+(?:funding|raised))\b")


def small_business_signals(company: dict, pages: list[dict] | None = None) -> dict:
    """Collect public-page and source signals; this is a lead heuristic, never MSME certification."""
    found = []
    large = []
    non_operating = []
    team_size = company.get("team_size", company.get("employee_count"))
    if isinstance(team_size, (int, float)) or str(team_size or "").isdigit():
        count = int(team_size)
        kind = "small_employee_count" if count <= 50 else "large_employee_count" if count > 200 else "medium_employee_count"
        found.append({"kind": kind, "evidence": f"YC record team size: {count}", "source_url": company.get("source_url", "")})
    funding = str(company.get("funding_stage") or "")
    if funding:
        if re.search(r"(?i)\b(?:series\s+[c-z]|unicorn)\b", funding):
            large.append({"kind": "large_funding_stage", "evidence": funding[:140], "source_url": company.get("source_url", "")})
        elif re.search(r"(?i)\b(?:pre[- ]seed|seed|series\s+[ab])\b", funding):
            found.append({"kind": "early_funding_stage", "evidence": funding[:140], "source_url": company.get("source_url", "")})
    if re.search(r"(?i)\b(?:inactive|acquired|shut\s+down|closed\s+operations)\b", str(company.get("status") or "")):
        non_operating.append({"kind": "non_operating_status", "evidence": str(company.get("status"))[:140], "source_url": company.get("source_url", "")})
    for page in pages or []:
        if page.get("company_id") != company.get("company_id"):
            continue
        text = str(page.get("text") or "")
        status_match = re.search(r"(?i)\bstatus\s*:\s*(inactive|acquired|shut\s+down|closed\s+operations)\b", text)
        if status_match:
            row = {"kind": "non_operating_status", "evidence": status_match.group(0)[:140], "source_url": page.get("url", "")}
            if row not in non_operating:
                non_operating.append(row)
        for kind, pattern in SIZE_SIGNAL_PATTERNS:
            for match in pattern.finditer(text):
                signal_kind = kind
                if kind == "employee_count":
                    nums = [int(value) for value in match.groups() if value]
                    if not nums:
                        continue
                    signal_kind = "small_employee_count" if max(nums) <= 50 else "large_employee_count" if max(nums) > 200 else "medium_employee_count"
                row = {"kind": signal_kind, "evidence": match.group(0)[:140], "source_url": page.get("url", "")}
                if row not in found:
                    found.append(row)
        for match in LARGE_FUNDING_RE.finditer(text):
            row = {"kind": "large_funding_stage", "evidence": match.group(0)[:140], "source_url": page.get("url", "")}
            if row not in large:
                large.append(row)
    source = company.get("source") or ""
    if any(x in source.casefold() for x in ("indiamart", "tradeindia", "justdial")):
        found.append({"kind": "india_business_directory", "evidence": source, "source_url": company.get("source_url", "")})
    small_evidence = any(row["kind"] in {"msme_registration", "small_employee_count", "early_funding_stage", "india_business_directory"} for row in found)
    large_present = bool(large) or any(row["kind"] == "large_employee_count" for row in found)
    return {"evidence": found, "large_company_signals": large, "non_operating_signals": non_operating,
            "small_business_evidence_present": small_evidence and not large_present,
            "small_business_match": small_evidence and not large_present and not bool(non_operating),
            "certification": "not_assessed"}


def rank_small_business_companies(companies: list[dict], limit: int) -> list[dict]:
    """Prefer companies with direct size evidence, operating status, geography, and no scale warnings."""
    def rank(company: dict):
        size = company.get("business_size_signals") or {}
        return (bool(size.get("small_business_evidence_present")), bool(size.get("small_business_match")),
                not bool(size.get("non_operating_signals")), bool(company.get("region_evidence")),
                not bool(size.get("large_company_signals")), company.get("name", "").casefold())
    return sorted(companies, key=rank, reverse=True)[:max(0, int(limit))]
