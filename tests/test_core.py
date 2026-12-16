from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from leadscout.config import load_campaign, normalize_domain
from leadscout.contacts import _email_candidates, _role, extract_contacts
from leadscout.crawl import crawl_companies
from leadscout.discovery import company_row, discover, parse_ats_board
from leadscout.enrich import enrich_companies, keyword_insights
from leadscout.fetch import FetchBlocked, PoliteFetcher, Response
from leadscout.io import read_jsonl, stable_id, write_jsonl
from leadscout.people import find_people, infer_email
from leadscout.pipeline import run_all, score_lead, stage_export, stage_score, stage_verify
from leadscout.team_size import size_signals
from leadscout.verify import classify_address, verify_address, verify_contacts


ROOT = Path(__file__).parent
HTML = (ROOT / "fixtures" / "company.html").read_text(encoding="utf-8")


class FakeFetcher:
    def __init__(self, pages=None, denied=()):
        self.pages = pages or {}
        self.denied = set(denied)
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        if url in self.denied:
            raise FetchBlocked("blocked by robots")
        body = self.pages.get(url)
        if body is None:
            body = self.pages.get("default", HTML)
        return Response(url, 200, {"content-type": "text/html"}, body)


class FakeSMTP:
    def __init__(self, *args, rcpts=None, **kwargs):
        self.commands = []
        self.rcpts = list(rcpts or [250, 550])
    def connect(self, host, port): self.commands.append(("connect", host, port))
    def ehlo(self, name): self.commands.append(("ehlo", name))
    def mail(self, sender): self.commands.append(("mail", sender)); return 250, b"ok"
    def rcpt(self, address):
        self.commands.append(("rcpt", address))
        return self.rcpts.pop(0), b"reply"
    def quit(self): self.commands.append(("quit",)); return 221, b"bye"
    def close(self): self.commands.append(("close",))


def sample_config(tmp_path, sources=None):
    campaign = tmp_path / "sample.yaml"
    campaign.write_text("name: sample\noutput_dir: output\nlimits:\n  max_companies: 4\n  max_pages_per_site: 3\n  max_probes_per_domain: 1\n  timeout_seconds: 2\n  rate_limit_seconds: 0\n  smtp_rate_limit_seconds: 0\nenrich:\n  provider: none\n", encoding="utf-8")
    config = load_campaign(campaign)
    config["sources"] = sources or []
    return config


@pytest.mark.parametrize(("value", "expected"), [
    ("example.com", "example.com"), ("https://www.example.com/path", "example.com"),
    ("http://Sub.Example.com:8000/a", "sub.example.com"), ("", ""),
    ("www.example.org", "example.org"), ("example.co.uk", "example.co.uk"),
])
def test_normalize_domain(value, expected):
    assert normalize_domain(value) == expected


@pytest.mark.parametrize("parts", [("a",), ("A",), ("a", "b"), ("domain", "name"), ("", ""), ("mixed", "CASE"), ("id", "1")])
def test_stable_id_is_stable(parts):
    assert stable_id(*parts) == stable_id(*parts)
    assert len(stable_id(*parts)) == 20


def test_write_jsonl_replaces_file_atomically_and_reads(tmp_path):
    path = tmp_path / "rows.jsonl"
    assert write_jsonl(path, [{"id": "a", "v": 1}], merge_key="id") == 1
    assert read_jsonl(path) == [{"id": "a", "v": 1}]


def test_write_jsonl_merge_is_idempotent(tmp_path):
    path = tmp_path / "rows.jsonl"
    rows = [{"id": "a", "v": 1}, {"id": "b", "v": 2}]
    write_jsonl(path, rows, merge_key="id")
    write_jsonl(path, rows, merge_key="id")
    assert len(read_jsonl(path)) == 2


def test_write_jsonl_merge_updates_same_id(tmp_path):
    path = tmp_path / "rows.jsonl"
    write_jsonl(path, [{"id": "a", "v": 1}], merge_key="id")
    write_jsonl(path, [{"id": "a", "v": 2}], merge_key="id")
    assert read_jsonl(path)[0]["v"] == 2


def test_load_campaign_sets_caps_and_resolves_output(tmp_path):
    config = sample_config(tmp_path)
    assert config["limits"]["max_companies"] == 4
    assert Path(config["output_dir"]).name == "output"


def test_load_campaign_rejects_missing_name(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text("limits: {}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_campaign(p)


def test_company_row_stable_by_domain():
    first = company_row("Example", "https://www.example.com/a", "fixture")
    second = company_row("Other", "example.com", "fixture")
    assert first["company_id"] == second["company_id"]


def test_seed_csv_discovery_deduplicates(tmp_path):
    (tmp_path / "seed.csv").write_text("name,domain\nExample A,example.com\nExample B,www.example.com\n", encoding="utf-8")
    config = sample_config(tmp_path, [{"type": "seed_csv", "path": "seed.csv"}])
    rows = discover(config, fetcher=FakeFetcher())
    assert len(rows) == 1
    assert rows[0]["domain"] == "example.com"


def test_seed_csv_obeys_company_cap(tmp_path):
    (tmp_path / "seed.csv").write_text("name,domain\nA,a.example\nB,b.example\nC,c.example\n", encoding="utf-8")
    config = sample_config(tmp_path, [{"type": "seed_csv", "path": "seed.csv"}])
    assert len(discover(config, limit=2, fetcher=FakeFetcher())) == 2


def test_source_company_cap_leaves_room_for_later_sources(tmp_path):
    (tmp_path / "seed.csv").write_text("name,domain\nA,a.example\nB,b.example\nC,c.example\n", encoding="utf-8")
    config = sample_config(tmp_path, [
        {"type": "seed_csv", "path": "seed.csv", "max_companies": 2},
        {"type": "seed_csv", "path": "seed.csv"},
    ])
    rows = discover(config, fetcher=FakeFetcher())
    assert len(rows) == 3
    assert {row["domain"] for row in rows} == {"a.example", "b.example", "c.example"}


def test_search_results_csv_import(tmp_path):
    (tmp_path / "search.csv").write_text("company,url\nExample,https://example.com\n", encoding="utf-8")
    config = sample_config(tmp_path, [{"type": "search_csv", "path": "search.csv"}])
    assert discover(config, fetcher=FakeFetcher())[0]["name"] == "Example"


def test_yc_directory_public_json_payload():
    payload = '<script type="application/json">{"companies":[{"name":"Example","website":"https://example.com","batch":"S24"}]}</script>'
    config = {"name": "sample", "limits": {"max_companies": 10}, "sources": [{"type": "yc_directory", "url": "https://example.com/yc"}]}
    rows = discover(config, fetcher=FakeFetcher({"https://example.com/yc": payload}))
    assert rows[0]["domain"] == "example.com" and rows[0]["source"] == "yc_directory"


def test_yc_api_filters_public_location_metadata():
    url = "https://directory.example/companies.json"
    body = json.dumps([
        {"name": "Example India", "website": "https://india.example", "url": "https://yc.example/i",
         "all_locations": "Bengaluru, India", "regions": ["India"]},
        {"name": "Example Global", "website": "https://global.example", "all_locations": "San Francisco, United States"},
    ])
    config = {"name": "sample", "limits": {"max_companies": 10}, "sources": [{
        "type": "yc_api", "url": url, "country": "IN", "location_any": ["india"]}]}
    rows = discover(config, fetcher=FakeFetcher({url: body}))
    assert [row["domain"] for row in rows] == ["india.example"]
    assert rows[0]["country"] == "IN" and rows[0]["source"] == "yc_api"


def test_hn_hiring_public_import():
    body = json.dumps({"hits": [
        {"comment_text": "Example https://example.com/about hiring in Dubai", "url": "https://news.ycombinator.com/item?id=1"},
        {"comment_text": "Other https://other.example/jobs hiring in London", "url": "https://news.ycombinator.com/item?id=2"},
    ]})
    url = "https://example.com/hn"
    config = {"name": "sample", "limits": {"max_companies": 10}, "sources": [{
        "type": "hn_hiring", "url": url, "location_any": ["dubai"], "country": "AE"}]}
    rows = discover(config, fetcher=FakeFetcher({url: body}))
    assert [row["domain"] for row in rows] == ["example.com"]
    assert rows[0]["country"] == "AE"


def test_public_ats_adapter_reads_configured_board():
    url = "https://boards-api.greenhouse.io/v1/boards/example/jobs?content=true"
    body = json.dumps({"jobs": [{"company": {"name": "Example"}, "company_url": "https://example.com", "absolute_url": "https://boards.greenhouse.io/example/1"}]})
    config = {"name": "sample", "limits": {"max_companies": 10}, "sources": [{"type": "ats", "boards": [{"platform": "greenhouse", "slug": "example"}]}]}
    rows = discover(config, fetcher=FakeFetcher({url: body}))
    assert rows[0]["domain"] == "example.com"


def test_public_funding_rss_adapter():
    url = "https://example.com/feed.xml"
    body = '<rss><channel><item><title>Example raises a round</title><link>https://example.com/story</link><description>&lt;a href="https://company.example"&gt;Company&lt;/a&gt;</description></item></channel></rss>'
    config = {"name": "sample", "limits": {"max_companies": 10}, "sources": [{"type": "funding_rss", "urls": [url]}]}
    rows = discover(config, fetcher=FakeFetcher({url: body}))
    assert rows[0]["domain"] == "company.example"


def test_configured_css_directory_adapter():
    url = "https://directory.example/public"
    html = '<div class="entry"><span class="name">Example</span><a href="https://example.com">site</a></div>'
    config = {"name": "sample", "limits": {"max_companies": 10}, "sources": [{"type": "directory", "url": url,
        "item_selector": ".entry", "name_selector": ".name", "link_selector": "a", "link_is_company_site": True}]}
    rows = discover(config, fetcher=FakeFetcher({url: html}))
    assert rows[0]["domain"] == "example.com" and rows[0]["name"] == "Example"


def test_public_logged_out_profile_adapter():
    url = "https://public.example/profile"
    html = '<html><head><title>Example profile</title></head><body><a href="https://example.com">website</a></body></html>'
    config = {"name": "sample", "limits": {"max_companies": 10}, "sources": [{"type": "public_profile_pages", "urls": [url]}]}
    rows = discover(config, fetcher=FakeFetcher({url: html}))
    assert rows[0]["domain"] == "example.com" and rows[0]["source"] == "public_profile_pages"


@pytest.mark.parametrize("platform,payload,field", [
    ("greenhouse", {"jobs": [{"company": {"name": "Example"}, "company_url": "https://example.com", "absolute_url": "https://boards.greenhouse.io/x/1"}]}, "greenhouse"),
    ("lever", [{"company": "Example", "companyWebsite": "https://example.com", "hostedUrl": "https://jobs.lever.co/x/1"}], "lever"),
    ("ashby", {"jobs": [{"companyName": "Example", "companyWebsite": "https://example.com", "jobUrl": "https://jobs.ashbyhq.com/x/1"}]}, "ashby"),
    ("workable", {"jobs": [{"company": "Example", "companyWebsite": "https://example.com", "url": "https://apply.workable.com/x/j/1"}]}, "workable"),
    ("smartrecruiters", {"content": [{"company": {"name": "Example", "url": "https://example.com"}, "postingUrl": "https://jobs.smartrecruiters.com/x/1"}]}, "smartrecruiters"),
    ("recruitee", {"offers": [{"company": "Example", "company_url": "https://example.com", "careers_url": "https://x.recruitee.com/o/a"}]}, "recruitee"),
])
def test_parse_public_ats_boards(platform, payload, field):
    rows = parse_ats_board(platform, "x", payload, company="Example")
    assert rows and rows[0]["domain"] == "example.com"
    assert rows[0]["board"] == field


def test_parse_ats_board_does_not_guess_company_domain():
    assert parse_ats_board("greenhouse", "x", {"jobs": [{"title": "Role"}]}) == []


def test_robots_fetcher_denies_disallowed_url(monkeypatch):
    fetcher = PoliteFetcher(delay=0)
    fetcher._robots["https://example.com"] = type("Rules", (), {"can_fetch": lambda self, agent, url: False})()
    with pytest.raises(FetchBlocked):
        fetcher.get("https://example.com/private")


def test_robots_fetcher_allows_explicitly_allowed_url():
    fetcher = PoliteFetcher(delay=0)
    fetcher._robots["https://example.com"] = type("Rules", (), {"can_fetch": lambda self, agent, url: True})()
    assert fetcher.robots_allowed("https://example.com/about") is True


def test_fetcher_uses_configured_agent():
    fetcher = PoliteFetcher(user_agent="TestScout/1", delay=0)
    assert fetcher.user_agent == "TestScout/1"


def test_crawl_fetches_home_and_relevant_link_with_cap():
    company = company_row("Example", "example.com", "fixture")
    fetcher = FakeFetcher({"default": HTML, "https://example.com/about": HTML})
    config = {"limits": {"max_pages_per_site": 2, "timeout_seconds": 2, "rate_limit_seconds": 0}}
    pages = crawl_companies([company], config, fetcher=fetcher)
    assert len(pages) == 2
    assert {p["kind"] for p in pages} >= {"homepage", "about"}


def test_crawl_records_detected_ats_platforms():
    html = '<a href="https://jobs.ashbyhq.com/example">Careers</a>'
    company = company_row("Example", "example.com", "fixture")
    config = {"limits": {"max_pages_per_site": 1, "timeout_seconds": 2, "rate_limit_seconds": 0}}
    pages = crawl_companies([company], config, fetcher=FakeFetcher({"default": html}))
    assert pages[0]["ats_detected"] == ["ashby"]


def test_crawl_extracts_schema_person_and_jobposting():
    html = '''<html><body><h2>Meet Morgan Example, Founder</h2><script type="application/ld+json">
    {"@context":"https://schema.org","@graph":[
      {"@type":"Person","name":"Morgan Example","jobTitle":"Founder","email":"morgan@example.com"},
      {"@type":"JobPosting","title":"Product Engineer","description":"Build reliable products",
       "jobLocation":{"address":{"addressLocality":"Remote"}},"url":"https://example.com/jobs/1"}]}
    </script></body></html>'''
    company = company_row("Example", "example.com", "fixture")
    config = {"limits": {"max_pages_per_site": 1, "timeout_seconds": 2, "rate_limit_seconds": 0}}
    page = crawl_companies([company], config, fetcher=FakeFetcher({"default": html}))[0]
    assert page["schema_people"][0]["name"] == "Morgan Example"
    assert page["job_listings"][0]["title"] == "Product Engineer"
    assert page["job_listings"][0]["location"] == "Remote"


def test_crawl_reads_public_yc_profile_for_founders():
    company = company_row("Example", "example.com", "yc_api")
    company["directory_url"] = "https://www.ycombinator.com/companies/example"
    profile = '<html><body><h2>Leadership</h2><p>Jordan Example, Founder</p></body></html>'
    fetcher = FakeFetcher({"https://www.ycombinator.com/companies/example": profile, "default": "<html><body>Home</body></html>"})
    config = {"limits": {"max_pages_per_site": 2, "timeout_seconds": 2, "rate_limit_seconds": 0}}
    pages = crawl_companies([company], config, fetcher=fetcher)
    founder_page = next(page for page in pages if page["source"] == "yc_public_profile")
    people = find_people(pages)
    assert founder_page["kind"] == "founder"
    assert any(person["name"] == "Jordan Example" for person in people)
    assert "https://www.ycombinator.com/companies/example" in fetcher.calls


def test_crawl_extracts_structured_addresses():
    phone_link = "tel:+" + "1" + "202" + "555" + "0123"
    html = '<address>1 Example Road, Sample City</address><a href="' + phone_link + '">Call</a>'
    company = company_row("Example", "example.com", "fixture")
    config = {"limits": {"max_pages_per_site": 1, "timeout_seconds": 2, "rate_limit_seconds": 0}}
    page = crawl_companies([company], config, fetcher=FakeFetcher({"default": html}))[0]
    assert page["addresses"] == ["1 Example Road, Sample City"]
    assert page["links"][0]["url"].startswith("tel:")


def test_crawl_robots_failure_is_recorded():
    company = company_row("Example", "example.com", "fixture")
    config = {"limits": {"max_pages_per_site": 1, "timeout_seconds": 2, "rate_limit_seconds": 0}}
    pages = crawl_companies([company], config, fetcher=FakeFetcher(denied={"https://example.com/"}))
    assert pages[0]["status"] == 0
    assert pages[0]["error"] == "FetchBlocked"


def test_crawl_can_resume_completed_company_without_fetch():
    company = company_row("Example", "example.com", "fixture")
    fetcher = FakeFetcher()
    config = {"limits": {"max_pages_per_site": 1, "timeout_seconds": 2, "rate_limit_seconds": 0}}
    assert crawl_companies([company], config, fetcher=fetcher, completed={company["company_id"]}) == []
    assert fetcher.calls == []


def test_email_parser_extracts_obfuscated_example():
    values = _email_candidates("contact [at] example [dot] com")
    assert "contact" + chr(64) + "example.com" in values


def test_email_parser_normalizes_direct_address():
    address = "team" + chr(64) + "example.com"
    assert address in _email_candidates(address.upper())


@pytest.mark.parametrize("local", ["info", "sales", "support", "hello", "contact", "careers", "enquiries"])
def test_role_inbox_classification(local):
    assert _role(local + chr(64) + "example.com")


def test_non_role_address_not_tagged():
    assert not _role("alex.example" + chr(64) + "example.com")


def test_contacts_extract_email_social_and_whatsapp():
    company = company_row("Example", "example.com", "fixture")
    pages = [{"company_id": company["company_id"], "domain": company["domain"], "url": company["website"],
        "status": 200, "text": "team [at] example [dot] com WhatsApp " + "https://wa.me/" + "120" + "255" + "50123",
        "links": [{"url": "https://www.linkedin.com/company/example"}]}]
    rows = extract_contacts(pages)
    assert {row["type"] for row in rows} >= {"email", "social", "whatsapp"}


def test_contacts_extracts_fictional_phone_number():
    number = "+" + "1" + " 202 " + "555 " + "0123"
    row = {"company_id": "c", "domain": "example.com", "url": "https://example.com", "status": 200, "text": "Call " + number}
    assert any(x["type"] == "phone" for x in extract_contacts([row]))


def test_contacts_merge_deduplicates_same_email():
    email = "info" + chr(64) + "example.com"
    page = {"company_id": "c", "domain": "example.com", "url": "https://example.com", "status": 200, "text": email}
    assert len(extract_contacts([page, page])) == 1


def test_people_finds_public_founder_title_from_card():
    pages = [{"company_id": "c", "domain": "example.com", "kind": "team", "url": "https://example.com/team",
        "text": "Alex Example Founder", "people_blocks": ["Alex Example Founder"]}]
    people = find_people(pages)
    assert len(people) == 1
    assert people[0]["title"].lower() == "founder"


def test_people_public_email_and_learned_pattern_have_confidence():
    page = {"company_id": "c", "domain": "example.com", "kind": "team", "url": "https://example.com/team",
        "text": "Morgan Example Founder morgan.example@example.com",
        "people_blocks": ["Morgan Example Founder morgan.example@example.com"]}
    person = find_people([page])[0]
    assert person["known_emails"] == ["morgan.example@example.com"]
    assert person["candidate_emails"][0]["inferred"] is False
    assert person["candidate_emails"][0]["confidence"] == 0.99
    assert person["candidate_emails"][0]["pattern"] == "first.last"
    guessed = infer_email("Jordan Person", ["morgan.example@example.com"], pattern_hint="first.last")
    assert guessed[0]["email"] == "jordan.person@example.com"
    assert guessed[0]["confidence"] == 0.84
    assert infer_email("Casey Example", [], default_domain="example.com")[0]["email"] == "casey.example@example.com"


def test_people_ignores_non_people_page():
    assert find_people([{"company_id": "c", "kind": "contact", "text": "Alex Example Founder"}]) == []


def test_people_infers_patterns_only_from_known_domain():
    email = "alex.example" + chr(64) + "example.com"
    result = infer_email("Alex Example", [email])
    assert result and all(x["email"].endswith("@example.com") for x in result)
    assert all(x["verification"] == "unverified_pattern" for x in result)


def test_people_does_not_infer_without_known_domain():
    assert infer_email("Alex Example", []) == []


def test_team_size_parses_range_with_evidence():
    signal = size_signals([{"company_id": "c", "url": "https://example.com/about", "text": "Our team has 11-25 employees."}], "c")
    assert signal[0]["min"] == 11 and signal[0]["max"] == 25
    assert signal[0]["confidence"] == "unverified_signal"


def test_team_size_deduplicates_repeated_signals():
    page = {"company_id": "c", "url": "https://example.com", "text": "Team size 12; team size 12"}
    assert len(size_signals([page], "c")) == 1


def test_team_size_ignores_other_company_pages():
    assert size_signals([{"company_id": "other", "text": "Team size 12"}], "c") == []


@pytest.mark.parametrize("address,role,disposable", [
    ("info" + chr(64) + "example.com", True, False),
    ("alex" + chr(64) + "example.com", False, False),
    ("admin" + chr(64) + "mailinator.com", True, True),
])
def test_verify_address_flags(address, role, disposable):
    result = classify_address(address)
    assert result["role_inbox"] is role
    assert result["disposable"] is disposable


def test_verify_address_stops_after_rcpt_and_quit():
    instances = []
    def factory(**kwargs):
        item = FakeSMTP(rcpts=[[250], [550]][len(instances)]); instances.append(item); return item
    class Record:
        preference = 10
        exchange = "mx.example.com."
    class Resolver:
        def resolve(self, *a, **k): return [Record()]
    result = verify_address("person" + chr(64) + "example.com", resolver=Resolver(), smtp_factory=factory,
        timeout=1, delay=0, random_local="randomprobe",)
    assert result["outcome"] == "deliverable"
    assert [entry[0] for entry in instances[0].commands] == ["connect", "ehlo", "mail", "rcpt", "quit"]
    assert [entry[0] for entry in instances[1].commands] == ["connect", "ehlo", "mail", "rcpt", "quit"]


@pytest.mark.parametrize(("rcpts", "expected"), [([250, 250], "catch_all"), ([550], "invalid"), ([250, 550], "deliverable")])
def test_verify_outcome_mapping(rcpts, expected):
    class Record:
        preference = 1
        exchange = "mx.example.com."
    class Resolver:
        def resolve(self, *a, **k): return [Record()]
    instances = []
    def factory(**kwargs):
        item = FakeSMTP(rcpts=[rcpts[len(instances)] if len(rcpts) > len(instances) else 250]); instances.append(item); return item
    result = verify_address("person" + chr(64) + "example.com", resolver=Resolver(), smtp_factory=factory,
        delay=0, random_local="randomprobe")
    assert result["outcome"] == expected


def test_verify_address_mx_failure_is_unknown():
    class BadResolver:
        def resolve(self, *a, **k): raise OSError("fixture")
    result = verify_address("person" + chr(64) + "example.com", resolver=BadResolver(), delay=0)
    assert result["outcome"] == "unknown"
    assert result["mx"] == []


def test_verify_address_disposable_skips_dns():
    result = verify_address("x" + chr(64) + "mailinator.com", resolver=object(), delay=0)
    assert result["outcome"] == "unknown"
    assert "disposable_domain_list" in result["evidence"]


def test_verify_contacts_domain_cache_and_cap(tmp_path):
    calls = []
    def checker(address, **kwargs):
        calls.append(address)
        return {"address": address, "domain": address.split("@")[-1], "outcome": "unknown", "evidence": []}
    config = {"limits": {"max_probes_per_domain": 1}}
    items = [{"company_id": "c", "contact_id": "1", "type": "email", "value": "a" + chr(64) + "example.com"},
             {"company_id": "c", "contact_id": "2", "type": "email", "value": "b" + chr(64) + "example.com"}]
    cache = tmp_path / ".cache" / "verification.json"
    first = verify_contacts(items, config, cache, checker=checker)
    assert len(calls) == 1
    assert first[1]["evidence"] == ["campaign_probe_cap"]
    second = verify_contacts(items[:1], config, cache, checker=checker)
    assert len(calls) == 1 and second[0]["outcome"] == "unknown"


def test_verify_prioritizes_person_email_over_company_inbox(tmp_path):
    config = sample_config(tmp_path)
    out = Path(config["output_dir"])
    out.mkdir(parents=True)
    write_jsonl(out / "contacts.jsonl", [{"company_id": "c", "contact_id": "role", "type": "email",
        "value": "info@example.com", "role_inbox": True}])
    write_jsonl(out / "people.jsonl", [{"person_id": "p", "company_id": "c", "name": "Morgan Example",
        "candidate_emails": [{"email": "morgan.example@example.com", "inferred": True,
            "pattern": "first.last", "confidence": 0.76}]}])
    checked = []
    def checker(address, **kwargs):
        checked.append(address)
        return {"address": address, "domain": "example.com", "outcome": "catch_all", "evidence": ["fixture"]}
    stage_verify(config, out, checker=checker)
    assert checked == ["morgan.example@example.com"]
    assert read_jsonl(out / "people.jsonl")[0]["email_status"] == "catch_all"
    assert read_jsonl(out / "verified.jsonl")[0]["person_id"] == "p"


def test_rejected_person_email_exports_as_invalid_with_confidence(tmp_path):
    config = sample_config(tmp_path)
    config["scoring"] = {"row_mode": "person"}
    out = Path(config["output_dir"])
    out.mkdir(parents=True)
    email = "morgan.example" + chr(64) + "example.com"
    write_jsonl(out / "companies.jsonl", [{"company_id": "c", "name": "Example", "domain": "example.com", "website": "https://example.com"}])
    write_jsonl(out / "contacts.jsonl", [])
    write_jsonl(out / "people.jsonl", [{"person_id": "p", "company_id": "c", "name": "Morgan Example", "title": "Founder",
        "candidate_emails": [{"email": email, "inferred": True, "pattern": "first.last", "confidence": 0.76}]}])
    def checker(address, **kwargs): return {"address": address, "domain": "example.com", "outcome": "rejected", "evidence": ["fixture"]}
    stage_verify(config, out, checker=checker)
    person = read_jsonl(out / "people.jsonl")[0]
    assert person["best_email"] == email and person["email_status"] == "invalid"
    stage_export(config, out)
    with (out / "leads.csv").open(encoding="utf-8", newline="") as stream:
        row = next(csv.DictReader(stream))
    assert row["email"] == email and row["email_status"] == "invalid"
    assert row["email_confidence"] == "0.76" and row["email_pattern"] == "first.last"


def test_keyword_insights_match_and_keep_method():
    company = {"company_id": "c", "name": "Example"}
    pages = [{"company_id": "c", "url": "https://example.com", "text": "We are automating logistics operations."}]
    result = keyword_insights(company, pages, "logistics")
    assert "operations" in result["likely_pain_points"]
    assert result["method"] == "deterministic_keyword_fallback"


def test_enrich_none_provider_uses_keyword_fallback(tmp_path):
    config = {"_campaign_dir": str(tmp_path), "enrich": {"provider": "none"}}
    rows = enrich_companies([{"company_id": "c", "name": "Example", "domain": "example.com"}], [], config)
    assert rows[0]["method"] == "deterministic_keyword_fallback"


def test_score_uses_configurable_weights():
    company = {"website": "https://example.com", "target_match": True}
    score, reasons = score_lead(company, contacts=[{"type": "email"}], weights={"website": 2, "public_contact": 3, "target_match": 4})
    assert score == 9
    assert "campaign_target_match" in reasons


def test_score_caps_at_100():
    score, _ = score_lead({"website": "https://example.com", "target_match": True},
        {"title": "Founder"}, [{"type": "email"}], {"outcome": "deliverable"}, {"likely_pain_points": ["growth"]},
        {k: 99 for k in ("website", "public_contact", "verified_email", "catch_all", "decision_maker", "insights", "target_match")})
    assert score == 100


def test_export_csv_has_header_and_company_row(tmp_path):
    config = sample_config(tmp_path)
    out = Path(config["output_dir"])
    out.mkdir(parents=True)
    write_jsonl(out / "companies.jsonl", [{"company_id": "1", "name": "Example", "domain": "example.com", "website": "https://example.com"}])
    count = stage_export(config, out)
    with (out / "leads.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert count == 1 and rows[0]["company"] == "Example"


def test_inferred_person_email_is_verified_and_exported_as_unverified_pattern(tmp_path):
    config = sample_config(tmp_path)
    config["scoring"] = {"row_mode": "person", "weights": {"website": 1}}
    out = Path(config["output_dir"])
    out.mkdir(parents=True)
    email = "alex.example" + chr(64) + "example.com"
    write_jsonl(out / "companies.jsonl", [{"company_id": "c", "name": "Example", "domain": "example.com", "website": "https://example.com"}])
    write_jsonl(out / "contacts.jsonl", [])
    write_jsonl(out / "people.jsonl", [{"person_id": "p", "company_id": "c", "name": "Alex Example", "title": "Founder",
        "candidate_emails": [{"email": email, "inferred": True, "pattern": "first.last", "verification": "unverified_pattern"}]}])
    def checker(address, **kwargs): return {"address": address, "domain": "example.com", "outcome": "unknown", "evidence": ["fixture"]}
    stage_verify(config, out, checker=checker)
    assert read_jsonl(out / "verified.jsonl")[0]["inferred"] is True
    stage_score(config, out)
    row = read_jsonl(out / "scored.jsonl")[0]
    assert row["email"] == email and row["email_inferred"] is True
    assert row["email_status"] == "unknown"


def test_run_pipeline_with_recorded_pages_and_fake_verifier(tmp_path):
    (tmp_path / "seeds.csv").write_text("name,domain,country,sector\nExample,example.com,IN,software\n", encoding="utf-8")
    config = sample_config(tmp_path, [{"type": "seed_csv", "path": "seeds.csv"}])
    # Discovery and crawl use a local fake transport; verification receives no emails from the fixture.
    fetcher = FakeFetcher()
    def checker(address, **kwargs): return {"address": address, "domain": address.split("@")[-1], "outcome": "unknown", "evidence": ["fixture"]}
    counts = run_all(config, output=tmp_path / "external-output", fetcher=fetcher, checker=checker)
    assert counts["companies"] == 1 and counts["pages"] >= 1 and counts["leads"] == 1
    assert (tmp_path / "external-output" / "leads.csv").exists()


def test_parse_ats_empty_payload_is_safe():
    assert parse_ats_board("lever", "x", []) == []


@pytest.mark.parametrize("platform", ["greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee"])
def test_ats_platform_without_company_website_does_not_guess(platform):
    assert parse_ats_board(platform, "x", {"jobs": []} if platform != "lever" else []) == []


def test_discovery_unknown_source_is_reported_without_crash(tmp_path):
    config = sample_config(tmp_path, [{"type": "unknown", "name": "fixture"}])
    rows = discover(config, fetcher=FakeFetcher())
    assert rows[0]["source_error"] == "ValueError"
