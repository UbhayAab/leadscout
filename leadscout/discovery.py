from __future__ import annotations

import csv
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .config import campaign_path, normalize_domain
from .fetch import PoliteFetcher
from .io import stable_id


ATS_HOSTS = {
    "greenhouse": "boards-api.greenhouse.io",
    "lever": "api.lever.co",
    "ashby": "api.ashbyhq.com",
    "workable": "www.workable.com",
    "smartrecruiters": "api.smartrecruiters.com",
    "recruitee": None,
}


def company_row(name, website, source, source_url="", **extra):
    domain = normalize_domain(website)
    if not domain:
        return None
    canonical = "https://" + domain
    return {"company_id": stable_id(domain), "name": (name or domain).strip(), "domain": domain,
            "website": canonical, "source": source, "source_url": source_url or canonical, **extra}


def _read_csv(path: Path):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        return list(csv.DictReader(stream))


def parse_ats_board(platform: str, slug: str, payload: object, *, company="", company_website="") -> list[dict]:
    platform = platform.lower()
    rows = []
    if platform == "greenhouse":
        jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
        site = "https://boards.greenhouse.io/" + slug
    elif platform == "lever":
        jobs = payload if isinstance(payload, list) else []
        site = "https://jobs.lever.co/" + slug
    elif platform == "ashby":
        jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
        site = "https://jobs.ashbyhq.com/" + slug
    elif platform in {"workable", "recruitee"}:
        key = "jobs" if platform == "workable" else "offers"
        jobs = payload.get(key, []) if isinstance(payload, dict) else []
        site = f"https://apply.workable.com/{slug}/" if platform == "workable" else f"https://{slug}.recruitee.com/"
    elif platform == "smartrecruiters":
        jobs = payload.get("content", []) if isinstance(payload, dict) else []
        site = f"https://jobs.smartrecruiters.com/{slug}"
    else:
        return []
    if isinstance(jobs, dict):
        jobs = jobs.get("data", [])
    for job in jobs:
        if not isinstance(job, dict):
            continue
        org = job.get("company") or {}
        org_name = (org.get("name") if isinstance(org, dict) else org) or company or slug
        url = job.get("absolute_url") or job.get("hostedUrl") or job.get("url") or job.get("applyUrl") or job.get("careers_url") or site
        website = company_website or job.get("company_url") or job.get("companyWebsite") or (org.get("url") if isinstance(org, dict) else "")
        job_info = {"title": job.get("title") or job.get("text") or "",
                    "description": job.get("content") or job.get("description") or "",
                    "location": job.get("location") or job.get("categories", {}).get("location", "") if isinstance(job.get("categories", {}), dict) else job.get("location", ""),
                    "url": url, "source": f"ats:{platform}"}
        item = company_row(org_name, website, f"ats:{platform}", url, board=platform, board_slug=slug, jobs=[job_info])
        if item:
                existing = next((r for r in rows if r["domain"] == item["domain"]), None)
                if existing:
                    existing.setdefault("jobs", []).append(job_info)
                else:
                    rows.append(item)
    return rows


def _ats_url(platform: str, slug: str) -> str:
    urls = {
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
        "workable": f"https://www.workable.com/api/accounts/{slug}?details=true",
        "smartrecruiters": f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100",
        "recruitee": f"https://{slug}.recruitee.com/api/offers/",
    }
    if platform not in urls:
        raise ValueError(f"Unsupported ATS platform: {platform}")
    return urls[platform]


def _domain_from_links(html: str, base: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for anchor in soup.select("a[href]"):
        href = urljoin(base, anchor["href"])
        host = normalize_domain(href)
        if host and host not in normalize_domain(base) and not any(host.endswith(x) for x in ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com", "recruitee.com")):
            if "." in host:
                return "https://" + host
    return ""


def discover(config: dict, *, limit: int | None = None, fetcher: PoliteFetcher | None = None) -> list[dict]:
    fetcher = fetcher or PoliteFetcher(user_agent=config.get("user_agent", "Leadscout/0.1 public B2B research"),
        timeout=config["limits"].get("timeout_seconds", 15), delay=config["limits"].get("rate_limit_seconds", 1.0),
        max_bytes=config["limits"].get("discovery_max_bytes", 2_000_000))
    cap = limit if limit is not None else int(config["limits"]["max_companies"])
    output: dict[str, dict] = {}
    sources = config.get("sources", [])
    for source in sources:
        prior_keys = set(output)
        kind = source.get("type", "")
        name = source.get("name", kind)
        try:
            if kind in {"seed_csv", "search_csv"}:
                path = campaign_path(config, source["path"])
                for row in _read_csv(path):
                    normalized = {str(k).casefold().strip(): v for k, v in row.items()}
                    site = row.get("website") or row.get("domain") or row.get("url") or ""
                    job_title = normalized.get("title") or normalized.get("job title") or normalized.get("position")
                    jobs = ([{"title": job_title, "description": normalized.get("description", ""),
                              "location": normalized.get("location", ""), "source": kind}] if job_title else [])
                    item = company_row(row.get("name") or row.get("company") or row.get("company name"), site, kind, str(path),
                        jobs=jobs, **{k: v for k, v in row.items() if k not in {"name", "company", "website", "domain", "url"} and v})
                    if item:
                        output.setdefault(item["domain"], item)
            elif kind == "yc_directory":
                url = source.get("url", "https://www.ycombinator.com/companies")
                res = fetcher.get(url)
                # YC's public directory embeds company objects as JSON.
                soup = BeautifulSoup(res.text, "html.parser")
                for script in soup.select("script[type='application/json']"):
                    try:
                        payload = json.loads(script.string or script.get_text())
                    except (json.JSONDecodeError, TypeError):
                        continue
                    for record in _walk_dicts(payload):
                        website = record.get("website") or record.get("url")
                        if record.get("name") and website:
                            item = company_row(record["name"], website, kind, res.url, batch=record.get("batch"), location=record.get("location"))
                            if item:
                                output.setdefault(item["domain"], item)
            elif kind == "yc_api":
                url = source.get("url", "https://yc-oss.github.io/api/companies/all.json")
                payload = json.loads(fetcher.get(url).text)
                records = payload if isinstance(payload, list) else payload.get("companies", [])
                location_any = [str(value).casefold() for value in source.get("location_any", [])]
                location_fields = source.get("location_fields", ["all_locations", "regions"])
                for record in records:
                    if not isinstance(record, dict):
                        continue
                    location_text = " ".join(str(record.get(field) or "") for field in location_fields).casefold()
                    if location_any and not any(term in location_text for term in location_any):
                        continue
                    website = record.get("website")
                    if not record.get("name") or not website:
                        continue
                    item = company_row(record["name"], website, kind, record.get("url") or url,
                        batch=record.get("batch"), location=record.get("all_locations") or "",
                        directory_url=record.get("url") or "", is_hiring=bool(record.get("isHiring")))
                    if source.get("hiring_only") and not item.get("is_hiring"):
                        continue
                    if item:
                        item["country"] = source.get("country", "")
                        item["region_source_text"] = location_text
                        for field in ("team_size", "employee_count", "funding_stage", "total_funding", "status", "description"):
                            if record.get(field) not in (None, "", []):
                                item[field] = record[field]
                        output.setdefault(item["domain"], item)
            elif kind == "hn_hiring":
                url = source.get("url", "https://hn.algolia.com/api/v1/search_by_date?tags=ask_hn&query=%22Who%20is%20hiring%3F%22&hitsPerPage=100")
                payload = json.loads(fetcher.get(url).text)
                for hit in payload.get("hits", []):
                    text = BeautifulSoup(hit.get("comment_text") or "", "html.parser").get_text(" ", strip=True)
                    location_any = [str(value).casefold() for value in source.get("location_any", [])]
                    if location_any and not any(term in text.casefold() for term in location_any):
                        continue
                    for domain in set(re.findall(r"(?<![\w@])(?:https?://)?(?:www\.)?([a-z0-9.-]+\.[a-z]{2,})(?:/[^\s<]*)?", text, re.I)):
                        if any(domain.casefold().endswith(host) for host in
                               ("ycombinator.com", "news.ycombinator.com", "linkedin.com", "github.com", "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com", "recruitee.com")):
                            continue
                        role = re.search(r"(?i)\b(software engineer|product manager|product lead|product designer|designer|data scientist|data analyst|sales manager|account executive|engineering manager|founder|marketing manager|software developer|frontend engineer|backend engineer|full stack engineer|intern|recruiter|customer success manager)\b", text)
                        item = company_row(domain.split(".")[0].replace("-", " ").title(), domain, kind, hit.get("url") or url,
                            jobs=[{"title": role.group(1) if role else "", "description": text,
                                   "location": "Remote" if re.search(r"(?i)\bremote\b", text) else "", "source": kind}],
                            country=source.get("country", ""))
                        if item:
                            output.setdefault(item["domain"], item)
            elif kind == "ats":
                for board in source.get("boards", []):
                    platform, slug = board["platform"].lower(), board["slug"]
                    payload = json.loads(fetcher.get(_ats_url(platform, slug)).text)
                    for item in parse_ats_board(platform, slug, payload, company=board.get("company", ""), company_website=board.get("website", "")):
                        output.setdefault(item["domain"], item)
            elif kind == "funding_rss":
                for feed_url in source.get("urls", []):
                    body = fetcher.get(feed_url).text
                    try:
                        root = ET.fromstring(body)
                    except ET.ParseError:
                        continue
                    for entry in root.findall(".//item") + root.findall(".//{*}entry"):
                        title = _xml_text(entry, "title")
                        link = _xml_text(entry, "link")
                        if not link:
                            link_el = entry.find("{*}link")
                            link = link_el.get("href", "") if link_el is not None else ""
                        description = _xml_text(entry, "description") or _xml_text(entry, "{*}summary")
                        site = _domain_from_links(description, link) or _domain_from_links(title, link)
                        if site:
                            item = company_row(title, site, kind, link, funding_source=feed_url)
                            if item:
                                output.setdefault(item["domain"], item)
            elif kind in {"remoteok", "jobicy", "weworkremotely"}:
                source_urls = {
                    "remoteok": source.get("url", "https://remoteok.com/api"),
                    "jobicy": source.get("url", "https://jobicy.com/api/v2/remote-jobs?count=50"),
                    "weworkremotely": source.get("url", "https://weworkremotely.com/remote-jobs.rss")}
                text = fetcher.get(source_urls[kind]).text
                jobs = []
                if kind == "remoteok":
                    payload = json.loads(text)
                    jobs = [x for x in payload if isinstance(x, dict) and x.get("id")]
                elif kind == "jobicy":
                    jobs = json.loads(text).get("jobs", [])
                else:
                    root = ET.fromstring(text)
                    jobs = [{"title": _xml_text(item, "title"), "url": _xml_text(item, "link"),
                             "description": _xml_text(item, "description"), "company_name": _xml_text(item, "company")}
                            for item in root.findall(".//item")]
                for job in jobs:
                    title_text = job.get("title", "")
                    rss_company, separator, rss_title = title_text.partition(":")
                    company = job.get("company_name") or job.get("company") or job.get("companyName") or (rss_company.strip() if separator else kind)
                    site = job.get("company_url") or job.get("companyUrl") or job.get("company_website") or job.get("companyWebsite")
                    job_info = {"title": job.get("position") or job.get("title") or job.get("jobTitle") or (rss_title.strip() if separator else ""),
                        "description": job.get("description") or job.get("jobDescription", ""),
                        "location": job.get("location") or job.get("jobGeo", "Remote"),
                        "url": job.get("url"), "source": kind,
                        "attribution_url": job.get("url") if kind in {"remoteok", "jobicy", "weworkremotely"} else ""}
                    # WWR's public RSS often omits a company website. Keep the attributed listing
                    # as a job lead, with no invented company domain to crawl or contact.
                    if not site and kind == "weworkremotely":
                        item = {"company_id": stable_id(kind, company), "name": company, "domain": "", "website": "",
                                "source": kind, "source_url": job.get("url") or source_urls[kind], "jobs": [job_info]}
                        output.setdefault(item["company_id"], item)
                        continue
                    item = company_row(company, site, kind, job.get("url") or source_urls[kind], jobs=[job_info],
                        attribution_url=job_info["attribution_url"])
                    if item:
                        prior = output.get(item["domain"])
                        if prior:
                            prior.setdefault("jobs", []).extend(item["jobs"])
                        else:
                            output[item["domain"]] = item
            elif kind == "directory":
                url = source["url"]
                res = fetcher.get(url)
                soup = BeautifulSoup(res.text, "html.parser")
                for node in soup.select(source["item_selector"]):
                    name_node = node.select_one(source.get("name_selector", "")) if source.get("name_selector") else node
                    link_node = node.select_one(source.get("link_selector", "a[href]"))
                    name_text = name_node.get_text(" ", strip=True) if name_node else node.get_text(" ", strip=True)
                    href = urljoin(res.url, link_node.get("href", "")) if link_node else ""
                    site = href if source.get("link_is_company_site", True) else _domain_from_links(str(node), res.url)
                    item = company_row(name_text, site, kind, res.url)
                    if item:
                        output.setdefault(item["domain"], item)
            elif kind == "public_profile_pages":
                for profile_url in source.get("urls", []):
                    # Plain GET only. The adapter never creates an authenticated browser context.
                    res = fetcher.get(profile_url)
                    soup = BeautifulSoup(res.text, "html.parser")
                    title = soup.title.get_text(" ", strip=True) if soup.title else "Public company profile"
                    text = soup.get_text(" ", strip=True)
                    site = _domain_from_links(res.text, res.url)
                    if site:
                        item = company_row(title, site, kind, res.url, public_profile_text=text[:500])
                        if item:
                            output.setdefault(item["domain"], item)
            else:
                raise ValueError(f"Unknown source type: {kind}")
        except Exception as exc:
            output.setdefault(f"source-error-{stable_id(name)}", {"company_id": stable_id(name), "name": name,
                "domain": "", "website": "", "source": kind, "source_error": type(exc).__name__})
        source_cap = source.get("max_companies")
        if source_cap is not None:
            added = [key for key in output if key not in prior_keys]
            for key in added[max(0, int(source_cap)):]:
                del output[key]
        if len(output) >= cap:
            break
    rows = list(output.values())
    for row in rows:
        row.setdefault("campaign", config["name"])
    return rows[:cap]


def _walk_dicts(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _xml_text(node, tag):
    child = node.find(tag)
    if child is None:
        child = node.find("{*}" + tag.strip("{}*"))
    return "" if child is None else " ".join(child.itertext()).strip()
