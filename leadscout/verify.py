from __future__ import annotations

import json
import os
import random
import smtplib
import threading
import time
from pathlib import Path

import dns.resolver

from .io import stable_id


DISPOSABLE_DOMAINS = {"mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com"}
_GLOBAL_LOCK = threading.Lock()
_LAST_PROBE = 0.0


def classify_address(address: str) -> dict:
    local, _, domain = address.strip().lower().partition("@")
    role = local.split("+", 1)[0] in {"info", "sales", "support", "hello", "contact", "office", "admin", "careers", "press", "media", "team", "enquiries", "inquiries"}
    disposable = domain in DISPOSABLE_DOMAINS
    return {"role_inbox": role, "disposable": disposable}


def _mx_hosts(domain: str, resolver=None) -> list[str]:
    resolver = resolver or dns.resolver.Resolver()
    answers = resolver.resolve(domain, "MX", lifetime=6)
    return [str(record.exchange).rstrip(".") for record in sorted(answers, key=lambda r: r.preference)]


def _probe_once(host: str, address: str, *, timeout=8, smtp_factory=smtplib.SMTP) -> tuple[int | None, str]:
    """Probe one recipient. Protocol intentionally ends after RCPT TO and QUIT."""
    client = smtp_factory(timeout=timeout)
    try:
        client.connect(host, 25)
        client.ehlo("leadscout.invalid")
        client.mail("")
        code, message = client.rcpt(address)
        return code, str(message)[:240]
    finally:
        try:
            client.quit()
        except Exception:
            client.close()


def _global_pace(delay: float):
    global _LAST_PROBE
    with _GLOBAL_LOCK:
        wait = _LAST_PROBE + max(0.0, delay) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _LAST_PROBE = time.monotonic()


def verify_address(address: str, *, resolver=None, smtp_factory=smtplib.SMTP, timeout=8, delay=1.0,
                   random_local: str | None = None, greylist_retry_seconds: float = 8.0) -> dict:
    parts = classify_address(address)
    domain = address.rsplit("@", 1)[-1].lower()
    result = {"address": address.lower(), "domain": domain, "outcome": "unknown", "mx": [],
              "evidence": [], **parts}
    if "@" not in address or not domain or "." not in domain:
        result["evidence"].append("invalid_syntax")
        return result
    if parts["disposable"]:
        result["evidence"].append("disposable_domain_list")
        return result
    try:
        hosts = _mx_hosts(domain, resolver)
        result["mx"] = hosts
        result["evidence"].append("mx_found")
    except Exception as exc:
        result["evidence"].append("mx_lookup_failed:" + type(exc).__name__)
        return result
    if not hosts:
        result["evidence"].append("no_mx_hosts")
        return result
    host = hosts[0]
    _global_pace(delay)
    try:
        candidate_code, candidate_text = _probe_once(host, address, timeout=timeout, smtp_factory=smtp_factory)
        result["evidence"].append(f"candidate_rcpt:{candidate_code}")
        result["smtp_reply"] = candidate_text
        if candidate_code in {421, 450, 451, 452}:
            result["evidence"].append(f"greylist_retry_wait_seconds:{greylist_retry_seconds:g}")
            time.sleep(max(0.0, greylist_retry_seconds))
            _global_pace(delay)
            candidate_code, candidate_text = _probe_once(host, address, timeout=timeout, smtp_factory=smtp_factory)
            result["evidence"].append(f"greylist_retry_rcpt:{candidate_code}")
            result["smtp_reply"] = candidate_text
            result["greylist_retried"] = True
        if candidate_code is None or candidate_code >= 400:
            result["outcome"] = "invalid" if candidate_code and candidate_code >= 500 else "unknown"
            if candidate_code in {421, 450, 451, 452}:
                result["unknown_reason"] = "greylist_after_retry"
            return result
        _global_pace(delay)
        random_local = random_local or "ls-" + stable_id(address, time.time_ns())
        random_code, random_text = _probe_once(host, f"{random_local}@{domain}", timeout=timeout, smtp_factory=smtp_factory)
        result["evidence"].append(f"catchall_rcpt:{random_code}")
        result["catchall_reply"] = random_text
        if random_code in {421, 450, 451, 452}:
            result["evidence"].append(f"catchall_greylist_retry_wait_seconds:{greylist_retry_seconds:g}")
            time.sleep(max(0.0, greylist_retry_seconds))
            _global_pace(delay)
            random_code, random_text = _probe_once(host, f"{random_local}@{domain}", timeout=timeout, smtp_factory=smtp_factory)
            result["evidence"].append(f"catchall_greylist_retry_rcpt:{random_code}")
            result["catchall_reply"] = random_text
            result["greylist_retried"] = True
        if random_code and 200 <= random_code < 300:
            result["outcome"] = "catch_all"
        elif 200 <= candidate_code < 300 and random_code and random_code >= 500:
            result["outcome"] = "deliverable"
        else:
            result["outcome"] = "unknown"
            if random_code in {421, 450, 451, 452}:
                result["unknown_reason"] = "greylist_after_retry"
    except (OSError, TimeoutError, smtplib.SMTPException) as exc:
        result["outcome"] = "unknown"
        result["evidence"].append("smtp_probe_failed:" + type(exc).__name__)
        result["unknown_reason"] = "smtp_timeout" if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.casefold() else "smtp_blocked"
    return result


def verify_contacts(contacts: list[dict], config: dict, cache_path: Path, *, checker=verify_address) -> list[dict]:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_root = cache_path.parent / "verification"
    cache_root.mkdir(parents=True, exist_ok=True)
    results = []
    limits = config["limits"]
    domain_counts: dict[str, int] = {}
    max_per_domain = int(limits["max_probes_per_domain"])
    for contact in contacts:
        if contact.get("type") != "email":
            continue
        address = contact["value"].lower()
        domain = address.rsplit("@", 1)[-1]
        flags = classify_address(address)
        domain_cache_path = cache_root / (stable_id(domain, length=32) + ".json")
        try:
            domain_cache = json.loads(domain_cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            domain_cache = {}
        if address in domain_cache:
            result = domain_cache[address]
        elif domain_counts.get(domain, 0) >= max_per_domain:
            result = {"address": address, "domain": domain, "outcome": "unknown", "evidence": ["campaign_probe_cap"], **flags}
        else:
            domain_counts[domain] = domain_counts.get(domain, 0) + 1
            result = checker(address, timeout=limits.get("smtp_timeout_seconds", 8), delay=limits.get("smtp_rate_limit_seconds", 2.0),
                             greylist_retry_seconds=limits.get("greylist_retry_seconds", 8.0))
        if result.get("outcome") == "unknown":
            evidence = " ".join(result.get("evidence", []))
            prior_reason = result.get("unknown_reason")
            if "campaign_probe_cap" in evidence:
                result["unknown_reason"] = "probe_cap"
            elif "mx_lookup_failed:Timeout" in evidence or "mx_lookup_failed:LifetimeTimeout" in evidence:
                result["unknown_reason"] = "mx_timeout"
            elif "mx_lookup_failed:" in evidence:
                result["unknown_reason"] = "mx_lookup_failed"
            elif "greylist" in evidence.casefold():
                result["unknown_reason"] = "greylist_after_retry"
            elif "smtp_probe_failed:TimeoutError" in evidence:
                result["unknown_reason"] = "smtp_timeout"
            elif "smtp_probe_failed" in evidence:
                result["unknown_reason"] = "smtp_blocked"
            elif any(token in evidence for token in ("candidate_rcpt:4", "catchall_rcpt:4")):
                result["unknown_reason"] = "smtp_temporary_failure"
            elif prior_reason not in {"", "smtp_unclassified", "verification_unclassified"}:
                result["unknown_reason"] = prior_reason
            else:
                result["unknown_reason"] = "smtp_unclassified"
        if domain_cache.get(address) != result:
            domain_cache[address] = result
            domain_cache_path.write_text(json.dumps(domain_cache, sort_keys=True, indent=2), encoding="utf-8")
        results.append({"verification_id": stable_id(address), "company_id": contact.get("company_id"),
            "contact_id": contact.get("contact_id"), **result})
    return results
