from __future__ import annotations

import re
from urllib.parse import urlparse

from .io import stable_id


EMAIL_RE = re.compile(r"(?i)(?<![\w.+-])([a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d .()/-]{6,}\d)")
ROLE_PREFIXES = {"info", "sales", "support", "hello", "contact", "office", "admin", "careers", "press", "media", "team", "enquiries", "inquiries", "business"}
SOCIAL_HOSTS = ("linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "youtube.com", "tiktok.com")


def _email_candidates(text: str) -> set[str]:
    values = {m.group(1).strip(".,;:!?)>").lower() for m in EMAIL_RE.finditer(text)}
    obfuscated = re.compile(r"(?i)\b([a-z0-9._+-]+)\s*(?:\[at\]|\(at\)|\sat\s)\s*([a-z0-9.-]+)\s*(?:\[dot\]|\(dot\)|\sdot\s)\s*([a-z]{2,})\b")
    values.update(f"{m.group(1)}@{m.group(2)}.{m.group(3)}".lower() for m in obfuscated.finditer(text))
    return {e for e in values if len(e) <= 254 and len(e.split("@")[0]) <= 64 and not e.startswith(".") and not e.endswith(".")}


def _role(email: str) -> bool:
    local = email.split("@", 1)[0].split("+", 1)[0].lower()
    return local in ROLE_PREFIXES or any(local.startswith(p + ".") for p in ROLE_PREFIXES)


def extract_contacts(pages: list[dict], companies: dict[str, dict] | None = None) -> list[dict]:
    companies = companies or {}
    results = {}
    for page in pages:
        if page.get("status", 0) < 200 or page.get("status", 0) >= 400:
            continue
        content = page.get("text", "")
        source = page.get("url", "")
        company_id = page["company_id"]
        domain = page.get("domain", "")
        link_values = [link.get("url", "") for link in page.get("links", [])]
        mailto_values = [v[7:] for v in link_values if v.lower().startswith("mailto:")]
        for email in _email_candidates(content + " " + source + " " + " ".join(mailto_values)):
            record = {"company_id": company_id, "domain": domain, "type": "email", "value": email,
                      "role_inbox": _role(email), "source_url": source, "evidence": "public_page_text"}
            record["contact_id"] = stable_id(company_id, "email", email)
            results[record["contact_id"]] = record
        for phone in PHONE_RE.findall(content):
            digits = re.sub(r"\D", "", phone)
            if len(digits) < 8 or len(digits) > 16:
                continue
            record = {"company_id": company_id, "domain": domain, "type": "phone", "value": re.sub(r"\s+", " ", phone).strip(),
                      "role_inbox": False, "source_url": source, "evidence": "public_page_text"}
            record["contact_id"] = stable_id(company_id, "phone", digits)
            results[record["contact_id"]] = record
        for value in (link[7:] for link in link_values if link.lower().startswith("tel:")):
            digits = re.sub(r"\D", "", value)
            if 8 <= len(digits) <= 16:
                record = {"company_id": company_id, "domain": domain, "type": "phone", "value": value,
                    "role_inbox": False, "source_url": source, "evidence": "public_tel_link"}
                record["contact_id"] = stable_id(company_id, "phone", digits)
                results[record["contact_id"]] = record
        for address in page.get("addresses", []):
            record = {"company_id": company_id, "domain": domain, "type": "address", "value": address,
                "role_inbox": False, "source_url": source, "evidence": "structured_public_page"}
            record["contact_id"] = stable_id(company_id, "address", address)
            results[record["contact_id"]] = record
        # Keep social links public-page sourced and separate from email/phone fields.
        links = link_values
        links.extend(re.findall(r"https?://[^\s<>\]\[\"']+", content))
        for match in links:
            host = (urlparse(match).hostname or "").lower().removeprefix("www.")
            if any(host == h or host.endswith("." + h) for h in SOCIAL_HOSTS):
                record = {"company_id": company_id, "domain": domain, "type": "social", "value": match.rstrip(".,);"),
                          "role_inbox": False, "source_url": source, "evidence": "public_page_text"}
                record["contact_id"] = stable_id(company_id, "social", record["value"])
                results[record["contact_id"]] = record
        for label, pattern in (("whatsapp", r"(?:wa\.me/|whatsapp\.com/(?:send|channel)/)[^\s<>]+"),):
            values = re.findall(pattern, content + " " + " ".join(links), re.I)
            for value in values:
                record = {"company_id": company_id, "domain": domain, "type": label, "value": value,
                          "role_inbox": False, "source_url": source, "evidence": "public_page_text"}
                record["contact_id"] = stable_id(company_id, label, value)
                results[record["contact_id"]] = record
    return list(results.values())
