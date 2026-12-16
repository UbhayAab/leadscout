from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .fetch import FetchBlocked, PoliteFetcher
from .io import stable_id


PAGE_HINTS = ("about", "contact", "team", "people", "leadership", "founder", "executive", "management",
              "board", "press", "service", "solution", "career", "company")
ATS_HOSTS = {"greenhouse.io": "greenhouse", "lever.co": "lever", "ashbyhq.com": "ashby",
             "workable.com": "workable", "smartrecruiters.com": "smartrecruiters", "recruitee.com": "recruitee"}


def _same_site(url: str, domain: str) -> bool:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    return host == domain or host.endswith("." + domain)


def _yc_profile_url(url: str) -> bool:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower().removeprefix("www.")
    return parsed.scheme == "https" and host == "ycombinator.com" and bool(re.fullmatch(r"/companies/[^/]+/?", parsed.path))


def _plain_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True))


def _page_kind(url: str, title: str = "") -> str:
    if _yc_profile_url(url):
        return "founder"
    value = (url + " " + title).lower()
    for hint in PAGE_HINTS:
        if hint in value:
            return hint
    return "homepage"


def _structured_addresses(soup: BeautifulSoup) -> list[str]:
    values = [node.get_text(" ", strip=True) for node in soup.select("address,[itemprop=address]")]
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            import json
            payload = json.loads(script.string or script.get_text())
        except (ValueError, TypeError):
            continue
        stack = [payload]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                address = item.get("address")
                if isinstance(address, str):
                    values.append(address)
                elif isinstance(address, dict):
                    line = ", ".join(str(address.get(k, "")).strip() for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode", "addressCountry") if address.get(k))
                    if line:
                        values.append(line)
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return list(dict.fromkeys(v for v in values if v and len(v) <= 500))


def _render_html(url: str, timeout: int) -> str:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Install leadscout[render] to enable optional browser rendering") from exc
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
            return page.content()
        finally:
            browser.close()


def crawl_companies(companies: list[dict], config: dict, *, fetcher: PoliteFetcher | None = None,
                    render_js: bool | None = None, completed: set[str] | None = None, checkpoint=None) -> list[dict]:
    limits = config["limits"]
    fetcher = fetcher or PoliteFetcher(user_agent=config.get("user_agent", "Leadscout/0.1 public research"),
        timeout=limits["timeout_seconds"], delay=limits["rate_limit_seconds"])
    max_pages = int(limits["max_pages_per_site"])
    use_render = config.get("render_js", False) if render_js is None else render_js
    records = []
    completed = completed or set()
    for company in companies:
        if not company.get("website") or not company.get("domain"):
            continue
        if company["company_id"] in completed:
            continue
        company_rows = []
        home = company["website"].rstrip("/") + "/"
        queue = [home]
        directory_url = company.get("directory_url", "")
        if _yc_profile_url(directory_url):
            queue.append(directory_url)
        seen = set()
        while queue and len(seen) < max_pages:
            url = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            try:
                response = fetcher.get(url)
                html = response.text
                if use_render and _page_kind(url) in {"homepage", "career", "team", "about"}:
                    try:
                        html = _render_html(response.url, limits["timeout_seconds"])
                    except RuntimeError:
                        raise
                    except Exception:
                        pass
                soup = BeautifulSoup(html, "html.parser")
                title = soup.title.get_text(" ", strip=True) if soup.title else ""
                yc_profile = _yc_profile_url(response.url)
                text = _plain_text(html)
                ats_detected = sorted({platform for a in soup.select("a[href]") for host, platform in ATS_HOSTS.items()
                    if (urlparse(urljoin(response.url, a.get("href", ""))).hostname or "").lower().endswith(host)})
                blocks = [n.get_text(" ", strip=True) for n in soup.select(
                    "h1,h2,h3,h4,article,[itemtype*=Person],[class*=team],[class*=person],[class*=member],"
                    "[class*=founder],[class*=leadership],[class*=executive],[class*=profile]")]
                if yc_profile:
                    blocks.extend(n.get_text(" ", strip=True) for n in soup.select("p,li")
                                  if n.get_text(" ", strip=True))
                schema_people = _schema_people(soup)
                blocks.extend(" ".join(str(person.get(k) or "") for k in ("name", "jobTitle", "email"))
                              for person in schema_people)
                job_listings = _schema_job_postings(soup, response.url)
                company_rows.append({"page_id": stable_id(company["company_id"], response.url), "company_id": company["company_id"],
                    "domain": company["domain"], "url": response.url, "status": response.status,
                    "kind": "founder" if yc_profile else _page_kind(response.url, title), "title": title, "text": text,
                    "text_chars": len(text), "links": [{"url": urljoin(response.url, a.get("href", "")), "text": a.get_text(" ", strip=True)} for a in soup.select("a[href]")],
                    "people_blocks": blocks, "schema_people": schema_people, "job_listings": job_listings,
                    "addresses": _structured_addresses(soup),
                    "ats_detected": ats_detected, "source": "yc_public_profile" if yc_profile else "public_site"})
                links = []
                for anchor in soup.select("a[href]"):
                    href = urljoin(response.url, anchor.get("href", "")).split("#", 1)[0]
                    label = anchor.get_text(" ", strip=True)
                    if href.startswith(("http://", "https://")) and _same_site(href, company["domain"]) and any(h in (href + " " + label).lower() for h in PAGE_HINTS):
                        if href not in seen and href not in queue:
                            links.append(href)
                queue.extend(links)
            except (FetchBlocked, OSError, TimeoutError, ValueError) as exc:
                company_rows.append({"page_id": stable_id(company["company_id"], url), "company_id": company["company_id"],
                    "domain": company["domain"], "url": url, "status": 0, "kind": _page_kind(url),
                    "title": "", "text": "", "text_chars": 0, "error": type(exc).__name__, "source": "public_site"})
        records.extend(company_rows)
        if checkpoint:
            checkpoint(company["company_id"], company_rows)
    return records


def _schema_people(soup: BeautifulSoup) -> list[dict]:
    import json
    found = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            value = json.loads(script.string or script.get_text())
        except (ValueError, TypeError):
            continue
        stack = [value]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                kind = item.get("@type", [])
                if isinstance(kind, str):
                    kind = [kind]
                if "Person" in kind and item.get("name"):
                    found.append({"name": str(item["name"]).strip(),
                        "jobTitle": str(item.get("jobTitle") or "").strip(),
                        "email": str(item.get("email") or "").strip()})
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return found


def _schema_job_postings(soup: BeautifulSoup, page_url: str) -> list[dict]:
    import json
    found = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            payload = json.loads(script.string or script.get_text())
        except (ValueError, TypeError):
            continue
        stack = [payload]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                kind = item.get("@type", [])
                if isinstance(kind, str):
                    kind = [kind]
                if "JobPosting" in kind and item.get("title"):
                    location = item.get("jobLocation") or item.get("jobLocationType") or ""
                    if isinstance(location, list):
                        location = location[0] if location else ""
                    if isinstance(location, dict):
                        address = location.get("address") or {}
                        if isinstance(address, str):
                            location_text = address
                        else:
                            location_text = ", ".join(str(address.get(key) or "") for key in
                                ("addressLocality", "addressRegion", "addressCountry") if address.get(key))
                        location = location_text or location.get("name", "")
                    found.append({"title": str(item["title"]).strip(),
                        "description": BeautifulSoup(str(item.get("description") or ""), "html.parser").get_text(" ", strip=True)[:12000],
                        "location": str(location), "url": item.get("url") or item.get("sameAs") or page_url,
                        "source": "schema_org_jobposting"})
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    unique = {}
    for row in found:
        unique.setdefault((row["url"], row["title"]), row)
    return list(unique.values())
