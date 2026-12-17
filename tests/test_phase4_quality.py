from __future__ import annotations

from pathlib import Path

from leadscout.config import load_campaign
from leadscout.io import read_jsonl, write_jsonl
from leadscout.people import clean_person_name, find_people
from leadscout.pipeline import score_lead, stage_people, stage_verify
from leadscout.relevance import (rank_small_business_companies, region_conflicts,
                                 region_evidence, small_business_signals)
from leadscout.verify import verify_address


def test_name_validator_drops_role_and_page_chrome_candidates():
    page = {"company_id": "c", "domain": "example.in", "kind": "team", "url": "https://example.in/team",
            "text": "Active Founders Arjun Mohan Founder Tech Entrepreneur", "people_blocks": [
                "Active Founders Arjun Mohan Founder", "Founder Tech Entrepreneur"]}
    people = find_people([page])
    assert [row["name"] for row in people] == ["Arjun Mohan"]


def test_name_cleaner_strips_titles_repeats_and_page_chrome():
    assert clean_person_name("Dr Aditi Neelakantan") == "Aditi Neelakantan"
    assert clean_person_name("Aayush Rai Aayush") == "Aayush Rai"
    assert clean_person_name("Deep Kalra Former") == "Deep Kalra"
    assert clean_person_name("Watch Video") == ""
    assert clean_person_name("Piggy Batch") == ""
    assert clean_person_name("Berkeley Engineer Devin Miller") == "Devin Miller"
    assert clean_person_name("Chief Strategy Officer Tony") == ""
    assert clean_person_name("Orange Collective") == ""
    assert clean_person_name("Built Robotics Ryan Sutton-Gee") == "Ryan Sutton-Gee"
    assert clean_person_name("Joginder Tanikella Hands") == "Joginder Tanikella"
    assert clean_person_name("Ex Head") == ""
    assert clean_person_name("Brian Johnsrud Curriculum Advisor") == "Brian Johnsrud"
    assert clean_person_name("Khan Academy") == ""
    assert clean_person_name("Te Shankar Ram") == "Shankar Ram"
    assert clean_person_name("Mohammed Roshan Founder Roshni") == ""


def test_people_stage_replaces_stale_junk_rows(tmp_path):
    campaign = tmp_path / "campaign.yaml"
    campaign.write_text("name: phase4\n", encoding="utf-8")
    config = load_campaign(campaign)
    out = Path(config["output_dir"])
    out.mkdir(parents=True)
    write_jsonl(out / "companies.jsonl", [{"company_id": "c", "domain": "example.in"}])
    write_jsonl(out / "pages.jsonl", [{"company_id": "c", "domain": "example.in", "kind": "team",
        "url": "https://example.in/team", "text": "Arjun Mohan Founder", "people_blocks": ["Arjun Mohan Founder"]}])
    write_jsonl(out / "contacts.jsonl", [])
    write_jsonl(out / "people.jsonl", [{"person_id": "old", "company_id": "c", "name": "Watch Video"}])
    assert stage_people(config, out) == 1
    assert [row["name"] for row in read_jsonl(out / "people.jsonl")] == ["Arjun Mohan"]


def test_people_dedupe_by_domain_normalized_name_and_keep_better_title_source():
    pages = [
        {"company_id": "c", "domain": "example.in", "kind": "team", "url": "https://example.in/team",
         "text": "Arjun Mohan Founder", "people_blocks": ["Arjun Mohan Founder"]},
        {"company_id": "c", "domain": "example.in", "kind": "leadership", "url": "https://example.in/about",
         "text": "Arjun Mohan Chief Executive Officer", "people_blocks": ["Arjun Mohan Chief Executive Officer"]},
    ]
    people = find_people(pages)
    assert len(people) == 1
    assert people[0]["name"] == "Arjun Mohan"
    assert "Chief Executive Officer" in people[0]["title"]
    assert people[0]["source_url"] == "https://example.in/about"


def test_uae_region_evidence_uses_location_phone_page_and_domain():
    company = {"country": "AE", "domain": "example.ae", "location": "Dubai, United Arab Emirates",
               "source_url": "https://yc.example/companies/one", "website": "https://example.ae"}
    pages = [{"company_id": "c", "url": "https://example.ae/contact", "text": "Call +971 50 123 4567. Based in Dubai."}]
    kinds = {row["kind"] for row in region_evidence(company, pages)}
    assert {"source_geography", "cctld", "page_geography", "phone_prefix"} <= kinds


def test_campaign_label_alone_is_not_region_evidence():
    assert region_evidence({"country": "AE", "domain": "infeedo.ai", "source_url": "https://yc.example"}) == []


def test_region_conflicts_capture_foreign_source_location_and_downscore():
    company = {"country": "AE", "location": "Bengaluru, India", "region_conflicts": [{"kind": "foreign_source_geography"}]}
    assert region_conflicts(company)[0]["kind"] == "foreign_source_geography"
    score, reasons = score_lead(company)
    assert score == 0 and "region_conflict" in reasons


def test_small_business_signals_and_large_penalty_are_explainable():
    company = {"company_id": "c", "country": "IN"}
    pages = [{"company_id": "c", "url": "https://example.in/about", "text": "Udyam registered. Team of 11-25 employees. Acme Pvt Ltd."}]
    result = small_business_signals(company, pages)
    assert result["small_business_match"] is True
    assert {row["kind"] for row in result["evidence"]} >= {"msme_registration", "small_employee_count", "private_limited"}
    score, reasons = score_lead({**company, "business_size_signals": {"large_company_signals": [{"kind": "large_funding_stage"}]}})
    assert score == 0 and "large_company_signal" in reasons


def test_customer_segment_and_customer_team_sizes_do_not_prove_small_company_size():
    signals = small_business_signals({"company_id": "c"}, [{"company_id": "c", "url": "https://example.in", "text":
        "We serve startups and SMEs. Plans for small businesses. Teams of 4-100 members are welcome."}])
    assert signals["small_business_evidence_present"] is False
    assert signals["small_business_match"] is False


def test_generic_msme_customer_mention_is_not_registration_evidence():
    signals = small_business_signals({"company_id": "c"}, [{"company_id": "c", "url": "https://example.in", "text":
        "Payment services for MSMEs across India."}])
    assert any(row["kind"] == "msme_mention" for row in signals["evidence"])
    assert not any(row["kind"] == "msme_registration" for row in signals["evidence"])
    assert signals["small_business_evidence_present"] is False


def test_yc_team_size_metadata_text_is_classified_as_small_or_large():
    small = small_business_signals({"company_id": "c"}, [{"company_id": "c", "url": "https://www.ycombinator.com/companies/x", "text": "Team Size: 30 Status: Active"}])
    large = small_business_signals({"company_id": "c"}, [{"company_id": "c", "url": "https://www.ycombinator.com/companies/x", "text": "Team Size: 350 Status: Active"}])
    assert small["small_business_match"] is True
    assert any(row["kind"] == "small_employee_count" for row in small["evidence"])
    assert large["small_business_match"] is False
    assert any(row["kind"] == "large_employee_count" for row in large["evidence"])


def test_india_company_selection_prefers_supported_small_operating_companies():
    rows = [
        {"name": "large", "business_size_signals": {"small_business_evidence_present": False,
            "small_business_match": False, "large_company_signals": [{"kind": "large_employee_count"}]}},
        {"name": "small inactive", "business_size_signals": {"small_business_evidence_present": True,
            "small_business_match": False, "non_operating_signals": [{"kind": "non_operating_status"}]}},
        {"name": "small active", "region_evidence": [{"kind": "source_geography"}], "business_size_signals": {
            "small_business_evidence_present": True, "small_business_match": True}},
    ]
    assert [row["name"] for row in rank_small_business_companies(rows, 2)] == ["small active", "small inactive"]


def test_verify_retries_temporary_greylist_once(monkeypatch):
    import leadscout.verify as verify
    monkeypatch.setattr(verify, "_mx_hosts", lambda domain, resolver=None: ["mx.example"])
    monkeypatch.setattr(verify, "_global_pace", lambda delay: None)
    monkeypatch.setattr(verify.time, "sleep", lambda delay: None)
    replies = iter([(451, "greylisted"), (250, "accepted"), (550, "unknown recipient")])
    monkeypatch.setattr(verify, "_probe_once", lambda *args, **kwargs: next(replies))
    result = verify_address("person@example.com", greylist_retry_seconds=0)
    assert result["outcome"] == "deliverable"
    assert result["greylist_retried"] is True
    assert "greylist_retry_rcpt:250" in result["evidence"]


def test_verify_reports_greylist_after_single_retry(monkeypatch):
    import leadscout.verify as verify
    monkeypatch.setattr(verify, "_mx_hosts", lambda domain, resolver=None: ["mx.example"])
    monkeypatch.setattr(verify, "_global_pace", lambda delay: None)
    monkeypatch.setattr(verify.time, "sleep", lambda delay: None)
    replies = iter([(451, "try later"), (451, "try later")])
    monkeypatch.setattr(verify, "_probe_once", lambda *args, **kwargs: next(replies))
    result = verify_address("person@example.com", greylist_retry_seconds=0)
    assert result["outcome"] == "unknown"
    assert result["unknown_reason"] == "greylist_after_retry"


def test_person_email_unknown_reason_distinguishes_no_pattern_and_mx_timeout(tmp_path):
    campaign = tmp_path / "campaign.yaml"
    campaign.write_text("name: phase4\nlimits:\n  max_probes_per_domain: 4\n  smtp_rate_limit_seconds: 0\n", encoding="utf-8")
    config = load_campaign(campaign)
    out = Path(config["output_dir"])
    out.mkdir(parents=True)
    write_jsonl(out / "contacts.jsonl", [{"company_id": "c", "contact_id": "mail", "type": "email", "value": "alex@example.com"}])
    write_jsonl(out / "people.jsonl", [
        {"person_id": "p1", "company_id": "c", "name": "Alex Example", "candidate_emails": []},
        {"person_id": "p2", "company_id": "c", "name": "Sam Example", "candidate_emails": [
            {"email": "sam@example.com", "inferred": True, "confidence": .4, "pattern": "first"}]},
    ])

    def checker(address, **kwargs):
        return {"address": address, "domain": "example.com", "outcome": "unknown", "evidence": ["mx_lookup_failed:Timeout"], "unknown_reason": "mx_timeout"}

    stage_verify(config, out, checker=checker)
    people = {row["person_id"]: row for row in read_jsonl(out / "people.jsonl")}
    assert people["p1"]["email_status_reason"] == "no_pattern"
    assert people["p2"]["email_status_reason"] == "mx_timeout"
