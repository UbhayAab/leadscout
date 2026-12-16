from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import pytest

from leadscout.demo import run_fixture
from leadscout.funnel import role_matches, render_report
from leadscout.outreach import (connect_ledger, due_followups, send_drafts,
                               send_followups, write_drafts, check_inbox)
from leadscout.profiles import init_profile, load_profile
from leadscout.people import find_people


@pytest.fixture
def profile(tmp_path):
    path = init_profile("tester", tmp_path / "profiles")
    doc = {"name": "Taylor Tester", "email": "sender@example.invalid", "signature": "Taylor"}
    return path, doc


@pytest.mark.parametrize("i", range(60))
def test_role_filter_deterministic_keyword_matches(i):
    p = {"target_titles": [f"Role {i}"], "keywords": ["remote"], "locations": ["anywhere"], "remote_rules": {"remote_only": True}}
    good = {"title": f"Role {i}", "description": "remote opportunity", "location": "Anywhere"}
    assert role_matches(good, p)[0]
    assert not role_matches({**good, "title": "Other"}, p)[0]


def test_llm_judge_excludes_private_profile_fields(monkeypatch):
    import sys
    from types import SimpleNamespace
    from leadscout.llm_judge import build_judge
    seen = []
    completion = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"match": true}'))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: (seen.append(kwargs) or completion))))
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=lambda: client))
    monkeypatch.setenv("LEADSCOUT_LLM_JUDGE_MODEL", "fixture-model")
    judge = build_judge("openai")
    assert judge({"title": "Product Manager", "description": "Remote"},
        {"target_titles": ["Product Manager"], "email": "private@example.invalid", "salary_notes": "private", "signature": "Hidden"})
    request = str(seen[0])
    assert "private@example.invalid" not in request and "salary_notes" not in request and "Hidden" not in request


@pytest.mark.parametrize("index", range(12))
def test_profile_name_validation(index, tmp_path):
    invalid = ["../escape", "a/b", "two words", "", ".hidden", "x" * 60]
    with pytest.raises(ValueError):
        init_profile(invalid[index % len(invalid)], tmp_path / "profiles")


@pytest.mark.parametrize("mode", ["job", "sales"])
def test_fixture_funnel_produces_people_and_drafts(mode, tmp_path):
    path = init_profile("sample", tmp_path / "profiles")
    profile_doc = {"name": "Example", "email": "person@example.invalid", "signature": "Example"}
    result = run_fixture(path, profile_doc, mode, 10)
    assert result["companies"] == 10
    assert result["people"] >= 4
    assert result["drafts"] == 10


def _draft(i, company=None, status="deliverable"):
    return {"lead_id": f"lead-{i}", "company_id": company or f"company-{i}", "company": "Example Co",
            "person": "Jordan Example", "email": f"person{i}@example.invalid", "email_status": status,
            "subject": "Hello", "body": "A reviewed fictional note", "mode": "sales"}


def _env(monkeypatch):
    monkeypatch.setenv("LEADSCOUT_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("LEADSCOUT_SMTP_USER", "sender@example.invalid")
    monkeypatch.setenv("LEADSCOUT_SMTP_PASSWORD", "stub-only")
    monkeypatch.setenv("LEADSCOUT_IMAP_HOST", "127.0.0.1")
    monkeypatch.setenv("LEADSCOUT_IMAP_USER", "sender@example.invalid")
    monkeypatch.setenv("LEADSCOUT_IMAP_PASSWORD", "stub-only")


def _no_inbox(*args):
    return {"replies": 0, "bounces": 0}


def test_send_requires_live(tmp_path):
    db = connect_ledger(tmp_path / "ledger.db")
    with pytest.raises(PermissionError):
        send_drafts(db, "p", {}, "sales", [_draft(1)], live=False)


def test_send_daily_cap_enforced(tmp_path, monkeypatch):
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    sent = []
    result = send_drafts(db, "p", {"email": "sender@example.invalid"}, "sales",
        [_draft(i) for i in range(5)], live=True, daily_cap=2,
        verified_addresses={f"person{i}@example.invalid" for i in range(5)},
        smtp_send=lambda msg,*a,**k: sent.append(msg), inbox_check=_no_inbox, sleeper=lambda _: None)
    assert result["sent"] == 2
    assert len(sent) == 2


def test_send_ledger_dedupes_across_runs(tmp_path, monkeypatch):
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    delivered = []
    kwargs = dict(live=True, verified_addresses={"person1@example.invalid"},
                  smtp_send=lambda msg,*a,**k: delivered.append(msg), inbox_check=_no_inbox, sleeper=lambda _: None)
    send_drafts(db, "p", {"email": "sender@example.invalid"}, "job", [_draft(1)], **kwargs)
    second = send_drafts(db, "p", {"email": "sender@example.invalid"}, "sales", [_draft(1)], **kwargs)
    assert len(delivered) == 1
    assert second["sent"] == 0


def test_catch_all_requires_explicit_flag(tmp_path, monkeypatch):
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    sent = []
    drafts = [_draft(1, status="catch_all")]
    blocked = send_drafts(db, "p", {}, "job", drafts, live=True, verified_addresses={"person1@example.invalid"},
                          smtp_send=lambda m,*a,**k: sent.append(m), inbox_check=_no_inbox, sleeper=lambda _: None)
    assert blocked["sent"] == 0
    allowed = send_drafts(db, "p", {}, "job", drafts, live=True, allow_catch_all=True,
                          verified_addresses={"person1@example.invalid"},
                          smtp_send=lambda m,*a,**k: sent.append(m), inbox_check=_no_inbox, sleeper=lambda _: None)
    assert allowed["sent"] == 1


def test_suppression_blocks_send(tmp_path, monkeypatch):
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    db.execute("INSERT INTO suppressions VALUES(?,?,?,?)", ("p", "person1@example.invalid", "opt-out", "today"))
    db.commit()
    result = send_drafts(db, "p", {}, "sales", [_draft(1)], live=True, verified_addresses={"person1@example.invalid"},
                         smtp_send=lambda *a,**k: pytest.fail("suppressed recipient reached SMTP"), inbox_check=_no_inbox, sleeper=lambda _: None)
    assert result["sent"] == 0


def test_company_cap_enforced(tmp_path, monkeypatch):
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    drafts = [_draft(i, company="one-company") for i in range(4)]
    result = send_drafts(db, "p", {}, "sales", drafts, live=True, per_company_cap=2,
                         verified_addresses={f"person{i}@example.invalid" for i in range(4)},
                         smtp_send=lambda *a,**k: None, inbox_check=_no_inbox, sleeper=lambda _: None)
    assert result["sent"] == 2


def test_bounce_breaker_stops_when_current_run_exceeds_five_percent(tmp_path, monkeypatch):
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    attempts = []
    def fail(*args, **kwargs):
        attempts.append(1)
        raise OSError("550 rejected by local fake SMTP")
    result = send_drafts(db, "p", {}, "sales", [_draft(i) for i in range(8)], live=True,
                         verified_addresses={f"person{i}@example.invalid" for i in range(8)},
                         smtp_send=fail, inbox_check=_no_inbox, sleeper=lambda _: None)
    assert len(attempts) == 1
    assert result["breaker_tripped"] is True


def test_followup_uses_original_thread_headers(tmp_path, monkeypatch):
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    sent = []
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    send_drafts(db, "p", {}, "sales", [_draft(1)], live=True, verified_addresses={"person1@example.invalid"}, now=now,
                smtp_send=lambda msg,*a,**k: sent.append(msg), inbox_check=_no_inbox, sleeper=lambda _: None)
    db.execute("UPDATE messages SET sent_at=?", ((now-timedelta(days=5)).isoformat(),))
    db.commit()
    due = due_followups(db, days=4, now=now)
    result = send_followups(db, due, {"email": "sender@example.invalid"}, live=True,
                            smtp_send=lambda msg,*a,**k: sent.append(msg), inbox_check=_no_inbox,
                            sleeper=lambda _: None, now=now)
    assert result == {"sent": 1, "bounces": 0, "breaker_tripped": False, "threaded": True}
    assert sent[1]["In-Reply-To"] == sent[0]["Message-ID"]
    assert sent[1]["References"].endswith(sent[0]["Message-ID"])


def test_followup_skips_replied_rows(tmp_path, monkeypatch):
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    send_drafts(db, "p", {}, "sales", [_draft(1)], live=True, verified_addresses={"person1@example.invalid"}, now=now, inbox_check=_no_inbox, smtp_send=lambda *a,**k: None)
    db.execute("UPDATE messages SET sent_at=?, reply_at=?", ((now-timedelta(days=7)).isoformat(), now.isoformat()))
    db.commit()
    assert due_followups(db, now=now) == []


def test_imap_reply_records_optout_suppression(tmp_path, monkeypatch):
    import email
    import leadscout.outreach as outreach
    _env(monkeypatch)
    db = connect_ledger(tmp_path / "ledger.db")
    db.execute("INSERT INTO messages(profile,campaign,company_id,recipient,status,sent_at,message_id,subject,body) VALUES(?,?,?,?,?,?,?,?,?)",
        ("p", "sales", "c1", "person@example.invalid", "sent", "2026-12-15T00:00:00+00:00", "<original@example.invalid>", "Hello", "Body"))
    db.commit()
    reply = email.message.EmailMessage()
    reply["From"] = "person@example.invalid"
    reply["Subject"] = "Re: Hello"
    reply["In-Reply-To"] = "<original@example.invalid>"
    reply.set_content("Please unsubscribe me.\n> old quoted message")
    raw = reply.as_bytes()

    class FakeImap:
        def __init__(self, *args): pass
        def login(self, *args): return "OK", []
        def select(self, *args): return "OK", []
        def search(self, *args): return "OK", [b"1"]
        def fetch(self, *args): return "OK", [(b"1 (RFC822)", raw)]
        def logout(self): return "BYE", []

    monkeypatch.setattr(outreach.imaplib, "IMAP4_SSL", FakeImap)
    assert check_inbox(db, "p") == {"replies": 1, "bounces": 0}
    assert db.execute("SELECT email FROM suppressions WHERE profile='p'").fetchone()["email"] == "person@example.invalid"


def test_sales_template_has_optout_and_personal_line(profile):
    path, profile_doc = profile
    from leadscout.outreach import render_draft
    result = render_draft(_draft(1), profile_doc, path / "templates" / "sales.j2", "sales", "CRM consulting")
    assert "no further email" in result["body"]
    assert "noticed" in result["body"]


def test_schema_person_does_not_claim_generic_company_inbox():
    page = {"company_id": "c1", "domain": "example.invalid", "kind": "team",
        "url": "https://example.invalid/team", "text": "Morgan Example Founder",
        "html": '<script type="application/ld+json">{"@type":"Person","name":"Morgan Example","jobTitle":"Founder"}</script><a>info@example.invalid</a>'}
    contacts = [{"company_id": "c1", "type": "email", "value": "info@example.invalid"}]
    person = find_people([page], contacts)[0]
    assert person["known_emails"] == []
    assert all(candidate["verification"] == "unverified_pattern" for candidate in person["candidate_emails"])


def test_profile_folders_are_private_and_isolated(tmp_path):
    one = init_profile("one", tmp_path / "profiles")
    two = init_profile("two", tmp_path / "profiles")
    assert (one / "profile.yaml").exists() and (one / "templates").is_dir() and (one / "data").is_dir()
    assert (one / "profile.yaml").read_text() != (two / "profile.yaml").read_text()
    assert load_profile("one", tmp_path / "profiles")[0] == one


def test_report_contains_today_and_seven_day_funnel(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "companies.jsonl").write_text(json.dumps({"company_id": "c1", "created_at": "2026-12-16T01:00:00+00:00"}) + "\n")
    report = render_report(data, tmp_path / "ledger.db", "demo", now=datetime(2026,12,16,12,tzinfo=timezone.utc))
    assert "Today" in report and "7 days" in report and "Companies Found" in report
