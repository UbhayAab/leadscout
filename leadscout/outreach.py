from __future__ import annotations

import email
import hashlib
import imaplib
import json
import os
import random
import re
import smtplib
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

from jinja2 import Environment, StrictUndefined
from .jobsearch import company_question, readylist

DELIVERY_STATUSES = {"deliverable", "catch_all"}
DEFAULT_CAP = 20
DEFAULT_COMPANY_CAP = 2


def connect_ledger(path: Path | str) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
      CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY, profile TEXT NOT NULL, campaign TEXT NOT NULL,
        company_id TEXT NOT NULL, recipient TEXT NOT NULL, status TEXT NOT NULL,
        sent_at TEXT, message_id TEXT, in_reply_to TEXT, references_header TEXT,
        thread_id TEXT, reply_at TEXT, bounced_at TEXT, followup_sent_at TEXT,
        subject TEXT, body TEXT, kind TEXT NOT NULL DEFAULT 'initial');
      CREATE TABLE IF NOT EXISTS suppressions(profile TEXT NOT NULL, email TEXT NOT NULL,
        reason TEXT NOT NULL, added_at TEXT NOT NULL, PRIMARY KEY(profile,email));
    """)
    db.commit()
    return db


def personalize(row: dict, mode: str, services: str = "") -> str:
    company = row.get("company") or "your team"
    title = row.get("title") or row.get("role") or ""
    if mode == "job":
        return f"I noticed {company} is hiring for {title or 'a role'}; the team focus caught my eye."
    focus = (row.get("pain_points") or row.get("sector") or "your work").split(";")[0].strip()
    service = next((s.strip() for s in services.splitlines() if s.strip() and not s.startswith("#")), "")
    if service:
        return f"I noticed {company} is focused on {focus}; {service.rstrip('.')} may be relevant."
    return f"I noticed {company} is focused on {focus}; I thought this might be useful to compare notes."


def render_draft(row: dict, profile: dict, template_path: Path, mode: str, services: str = "") -> dict:
    env = Environment(undefined=StrictUndefined, autoescape=False)
    template = env.from_string(template_path.read_text(encoding="utf-8"))
    context = {**row, **profile,
        "person": row.get("person") or "there",
        "personalized_line": personalize(row, mode, services),
        "company_question": company_question(row.get("company", "your team"), row.get("title", ""), row.get("pain_points", "")) if mode == "job" else "",
        "signature": profile.get("signature", profile.get("name", "")),
        "opt_out_line": "If you prefer no further email, reply with 'no thanks'." if mode == "sales" else ""}
    return {"lead_id": row.get("lead_id") or row.get("company_id"), "company_id": row.get("company_id"),
        "company": row.get("company"), "person": context["person"], "source_url": row.get("source_url", ""),
        "email": row.get("email", ""),
        "email_status": row.get("email_status", "unknown"), "subject": f"{company_subject(row, mode)}",
        "body": template.render(**context), "mode": mode,
        "created_at": datetime.now(timezone.utc).isoformat()}


def company_subject(row, mode):
    return (f"Question about {row.get('company', 'your team')}" if mode == "job" else
            f"Idea for {row.get('company', 'your team')}")


def write_drafts(rows: list[dict], profile: dict, template_path: Path, mode: str, output: Path,
                 services: str = "", limit: int = 10, per_company: int | None = None) -> list[dict]:
    per_company = per_company if per_company is not None else (2 if mode == "job" else 1)
    rows = readylist(rows, per_company=per_company)
    company_counts = {}
    drafts = []
    for row in rows:
        company_id = row.get("company_id") or row.get("lead_id")
        if company_id not in company_counts and len(company_counts) >= limit:
            break
        if company_counts.get(company_id, 0) >= per_company:
            continue
        company_counts[company_id] = company_counts.get(company_id, 0) + 1
        drafts.append(render_draft(row, profile, template_path, mode, services))
        if len(company_counts) >= limit and company_counts.get(company_id, 0) >= per_company:
            break
    output.mkdir(parents=True, exist_ok=True)
    for draft in drafts:
        safe_id = hashlib.sha256(str(draft["lead_id"]).encode()).hexdigest()[:12]
        (output / f"{safe_id}.json").write_text(json.dumps(draft, indent=2), encoding="utf-8")
    (output.parent / "drafts.jsonl").write_text("".join(json.dumps(draft) + "\n" for draft in drafts), encoding="utf-8")
    return drafts


def queue_send(db: sqlite3.Connection, profile: str, campaign: str, drafts: list[dict], *,
               allow_catch_all: bool = False, daily_cap: int = DEFAULT_CAP,
               per_company_cap: int = DEFAULT_COMPANY_CAP, verified_addresses: set[str] | None = None,
               now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    day_start = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    sent_today = db.execute("SELECT (SELECT count(*) FROM messages WHERE profile=? AND sent_at>=?) + "
        "(SELECT count(*) FROM messages WHERE profile=? AND followup_sent_at>=?)",
        (profile, day_start, profile, day_start)).fetchone()[0]
    accepted = []
    for row in drafts:
        address = row.get("email", "").strip().lower()
        status = row.get("email_status")
        if (not address or verified_addresses is None or address not in verified_addresses
                or status not in DELIVERY_STATUSES or (status == "catch_all" and not allow_catch_all)):
            continue
        if sent_today + len(accepted) >= daily_cap:
            break
        if db.execute("SELECT 1 FROM suppressions WHERE profile=? AND email=?", (profile, address)).fetchone():
            continue
        # Unique address is a hard dedupe across this profile's campaigns.
        if db.execute("SELECT 1 FROM messages WHERE profile=? AND recipient=?", (profile, address)).fetchone():
            continue
        company_sent = db.execute("SELECT (SELECT count(*) FROM messages WHERE profile=? AND company_id=? AND sent_at IS NOT NULL) + "
            "(SELECT count(*) FROM messages WHERE profile=? AND company_id=? AND followup_sent_at IS NOT NULL)",
            (profile, row.get("company_id", ""), profile, row.get("company_id", ""))).fetchone()[0]
        company_queued = sum(1 for item in accepted if item.get("company_id") == row.get("company_id"))
        if company_sent + company_queued >= per_company_cap:
            continue
        accepted.append(row)
    return accepted


def _smtp_send(message: EmailMessage, host: str, port: int, user: str, password: str, *, ssl: bool = True):
    factory = smtplib.SMTP_SSL if ssl else smtplib.SMTP
    with factory(host, port, timeout=30) as client:
        if not ssl:
            client.starttls()
        client.login(user, password)
        return client.send_message(message)


def _plain_body(message) -> str:
    parts = message.walk() if message.is_multipart() else [message]
    output = []
    for part in parts:
        if part.get_content_type() != "text/plain" or part.get_filename():
            continue
        payload = part.get_payload(decode=True)
        if payload is not None:
            try:
                output.append(payload.decode(part.get_content_charset() or "utf-8", errors="replace"))
            except LookupError:
                output.append(payload.decode("utf-8", errors="replace"))
        elif isinstance(part.get_payload(), str):
            output.append(part.get_payload())
    return "\n".join(output)


def send_drafts(db: sqlite3.Connection, profile_name: str, profile: dict, campaign: str,
                drafts: list[dict], *, live: bool, allow_catch_all: bool = False,
                daily_cap: int = DEFAULT_CAP, per_company_cap: int = DEFAULT_COMPANY_CAP,
                verified_addresses: set[str] | None = None,
                smtp_send=_smtp_send, inbox_check=None, sleeper=time.sleep, spacing=(1.0, 3.0), now=None) -> dict:
    if not live:
        raise PermissionError("Sending is disabled. Pass --live after reviewing drafts.")
    host = os.environ.get("LEADSCOUT_SMTP_HOST", "")
    user = os.environ.get("LEADSCOUT_SMTP_USER", profile.get("email", ""))
    password = os.environ.get("LEADSCOUT_SMTP_PASSWORD", "")
    port = int(os.environ.get("LEADSCOUT_SMTP_PORT", "465"))
    ssl = os.environ.get("LEADSCOUT_SMTP_SSL", "1").lower() not in {"0", "false", "no"}
    if not host or not user or not password:
        raise ValueError("Set LEADSCOUT_SMTP_HOST, LEADSCOUT_SMTP_USER and LEADSCOUT_SMTP_PASSWORD")
    if not os.environ.get("LEADSCOUT_IMAP_HOST") or not os.environ.get("LEADSCOUT_IMAP_USER") or not os.environ.get("LEADSCOUT_IMAP_PASSWORD"):
        raise ValueError("Configure LEADSCOUT_IMAP_HOST, LEADSCOUT_IMAP_USER and LEADSCOUT_IMAP_PASSWORD for bounce and reply checks")
    inbox_check = inbox_check or check_inbox
    batch = queue_send(db, profile_name, campaign, drafts, allow_catch_all=allow_catch_all,
                       daily_cap=daily_cap, per_company_cap=per_company_cap,
                       verified_addresses=verified_addresses, now=now)
    sent = bounces = 0
    results = []
    for row in batch:
        address = row["email"].strip().lower()
        if db.execute("SELECT 1 FROM suppressions WHERE profile=? AND email=?", (profile_name,address)).fetchone():
            continue
        msg = EmailMessage()
        msg["From"] = user
        msg["To"] = address
        msg["Subject"] = row.get("subject", "Hello")
        message_id = make_msgid()
        msg["Message-ID"] = message_id
        if row.get("in_reply_to"):
            msg["In-Reply-To"] = row["in_reply_to"]
            msg["References"] = row.get("references_header") or row["in_reply_to"]
        msg.set_content(row.get("body", ""))
        try:
            smtp_send(msg, host, port, user, password, ssl=ssl)
            stamp = (now or datetime.now(timezone.utc)).isoformat()
            db.execute("""INSERT INTO messages(profile,campaign,company_id,recipient,status,sent_at,message_id,
              in_reply_to,references_header,thread_id,subject,body) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
              (profile_name,campaign,row.get("company_id", ""),address,"sent",stamp,message_id,
               row.get("in_reply_to"),row.get("references_header"),row.get("thread_id") or message_id,
               msg["Subject"],row.get("body", "")))
            db.commit()
            sent += 1
            results.append({"email": address, "status": "sent", "message_id": message_id})
        except (OSError, smtplib.SMTPException) as exc:
            bounces += 1
            results.append({"email": address, "status": "failed", "error": str(exc)[:200]})
        # Read DSNs after every message so the current send tranche can stop on
        # mailbox-confirmed bounces as well as immediate SMTP rejections.
        inbox_check(db, profile_name)
        current_bounced = db.execute("SELECT count(*) FROM messages WHERE profile=? AND bounced_at IS NOT NULL AND recipient IN (%s)" %
            (",".join("?" for _ in [x["email"].lower() for x in results if x.get("email")]) or "NULL"),
            [profile_name, *[x["email"].lower() for x in results if x.get("email")]]).fetchone()[0]
        bounces = max(bounces, current_bounced)
        # Current-run breaker: >5% or at least 3 failed deliveries.
        attempted = sent + bounces
        if bounces >= 3 or (attempted and bounces / attempted > 0.05):
            results.append({"status": "breaker_tripped", "attempted": attempted, "bounces": bounces})
            break
        if sent + bounces < len(batch):
            sleeper(random.uniform(*spacing))
    return {"sent": sent, "bounces": bounces, "breaker_tripped": bounces >= 3 or bool(sent+bounces and bounces/(sent+bounces) > .05),
            "results": results}


def due_followups(db: sqlite3.Connection, *, days: int = 4, now=None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=days)).isoformat()
    rows = db.execute("""SELECT m.* FROM messages m WHERE m.status='sent' AND m.reply_at IS NULL
      AND m.bounced_at IS NULL AND m.followup_sent_at IS NULL AND m.sent_at<=? AND NOT EXISTS
      (SELECT 1 FROM suppressions s WHERE s.profile=m.profile AND s.email=m.recipient)""", (cutoff,)).fetchall()
    return [dict(row) for row in rows]


def send_followups(db: sqlite3.Connection, rows: list[dict], profile: dict, *, live: bool,
                   daily_cap: int = DEFAULT_CAP, per_company_cap: int = DEFAULT_COMPANY_CAP,
                   smtp_send=_smtp_send, inbox_check=None, sleeper=time.sleep, spacing=(1.0, 3.0), now=None) -> dict:
    if not live:
        raise PermissionError("Sending is disabled. Pass --live after reviewing due follow-ups.")
    host = os.environ.get("LEADSCOUT_SMTP_HOST", "")
    user = os.environ.get("LEADSCOUT_SMTP_USER", profile.get("email", ""))
    password = os.environ.get("LEADSCOUT_SMTP_PASSWORD", "")
    port = int(os.environ.get("LEADSCOUT_SMTP_PORT", "465"))
    ssl = os.environ.get("LEADSCOUT_SMTP_SSL", "1").lower() not in {"0", "false", "no"}
    if not host or not user or not password:
        raise ValueError("Set LEADSCOUT_SMTP_HOST, LEADSCOUT_SMTP_USER and LEADSCOUT_SMTP_PASSWORD")
    if not os.environ.get("LEADSCOUT_IMAP_HOST") or not os.environ.get("LEADSCOUT_IMAP_USER") or not os.environ.get("LEADSCOUT_IMAP_PASSWORD"):
        raise ValueError("Configure LEADSCOUT_IMAP_HOST, LEADSCOUT_IMAP_USER and LEADSCOUT_IMAP_PASSWORD for bounce and reply checks")
    inbox_check = inbox_check or check_inbox
    now = now or datetime.now(timezone.utc)
    sent = 0
    bounces = 0
    attempted_ids = []
    for index, row in enumerate(rows):
        inbox_check(db, row["profile"])
        # Re-read reply and suppression state immediately before each delivery.
        current = db.execute("SELECT reply_at,bounced_at,followup_sent_at FROM messages WHERE id=?", (row["id"],)).fetchone()
        if not current or any(current) or db.execute("SELECT 1 FROM suppressions WHERE profile=? AND email=?", (row["profile"], row["recipient"])).fetchone():
            continue
        day_start = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        daily = db.execute("SELECT count(*) FROM messages WHERE profile=? AND (sent_at>=? OR followup_sent_at>=?)",
                           (row["profile"], day_start, day_start)).fetchone()[0]
        company_total = db.execute("SELECT (SELECT count(*) FROM messages WHERE profile=? AND company_id=? AND sent_at IS NOT NULL) + "
            "(SELECT count(*) FROM messages WHERE profile=? AND company_id=? AND followup_sent_at IS NOT NULL)",
            (row["profile"], row["company_id"], row["profile"], row["company_id"])).fetchone()[0]
        if daily >= daily_cap or company_total >= per_company_cap:
            continue
        msg = EmailMessage()
        msg["From"] = user
        msg["To"] = row["recipient"]
        msg["Subject"] = "Re: " + row["subject"].removeprefix("Re: ")
        msg["Message-ID"] = make_msgid()
        msg["In-Reply-To"] = row["message_id"]
        msg["References"] = (row.get("references_header") or "").strip() + " " + row["message_id"]
        msg.set_content(f"Just following up on my note below.\n\n{row['body']}")
        try:
            smtp_send(msg, host, port, user, password, ssl=ssl)
            stamp = now.isoformat()
            db.execute("UPDATE messages SET followup_sent_at=? WHERE id=?", (stamp, row["id"]))
            sent += 1
            attempted_ids.append(row["id"])
            db.commit()
        except (OSError, smtplib.SMTPException):
            bounces += 1
        inbox_check(db, row["profile"])
        dsn_bounces = db.execute("SELECT count(*) FROM messages WHERE profile=? AND id IN (%s) AND bounced_at IS NOT NULL" %
            (",".join("?" for _ in attempted_ids) or "NULL"), [row["profile"], *attempted_ids]).fetchone()[0]
        bounces = max(bounces, dsn_bounces)
        attempted = sent + bounces
        if bounces >= 3 or (attempted and bounces / attempted > .05):
            return {"sent": sent, "bounces": bounces, "breaker_tripped": True, "threaded": sent > 0}
        if index + 1 < len(rows):
            sleeper(random.uniform(*spacing))
    return {"sent": sent, "bounces": bounces, "breaker_tripped": False, "threaded": sent > 0}


def mark_followup(db: sqlite3.Connection, row_id: int, at=None):
    db.execute("UPDATE messages SET followup_sent_at=? WHERE id=? AND followup_sent_at IS NULL",
               ((at or datetime.now(timezone.utc)).isoformat(), row_id))
    db.commit()


def check_inbox(db: sqlite3.Connection, profile: str) -> dict:
    host = os.environ.get("LEADSCOUT_IMAP_HOST", "")
    user = os.environ.get("LEADSCOUT_IMAP_USER", profile)
    password = os.environ.get("LEADSCOUT_IMAP_PASSWORD", "")
    if not host or not user or not password:
        raise ValueError("Set LEADSCOUT_IMAP_HOST, LEADSCOUT_IMAP_USER and LEADSCOUT_IMAP_PASSWORD")
    client = imaplib.IMAP4_SSL(host, int(os.environ.get("LEADSCOUT_IMAP_PORT", "993")))
    replies = bounces = 0
    try:
        client.login(user, password)
        client.select("INBOX")
        _, ids = client.search(None, "ALL")
        for msg_id in ids[0].split():
            _, payload = client.fetch(msg_id, "(RFC822)")
            raw = next(part[1] for part in payload if isinstance(part, tuple))
            msg = email.message_from_bytes(raw)
            subject = msg.get("Subject", "").lower()
            in_reply_to = msg.get("In-Reply-To", "").strip("<>")
            references = msg.get("References", "").split()
            stamp = datetime.now(timezone.utc).isoformat()
            if "delivery status notification" in subject or "undeliverable" in subject or msg.get_content_type() == "multipart/report":
                original = msg.get("X-Original-Message-ID", "").strip("<>")
                cur = db.execute("UPDATE messages SET status='bounced',bounced_at=? WHERE profile=? AND message_id LIKE ? AND bounced_at IS NULL",
                                 (stamp, profile, f"%{original}%"))
                bounces += cur.rowcount
            else:
                ids_to_find = [in_reply_to, *[ref.strip("<>") for ref in references]]
                matched = None
                for mid in ids_to_find:
                    matched = db.execute("SELECT id FROM messages WHERE profile=? AND message_id LIKE ?", (profile, f"%{mid}%")).fetchone()
                    if matched:
                        break
                if matched:
                    db.execute("UPDATE messages SET reply_at=? WHERE id=?", (stamp, matched["id"]))
                    reply_text = _plain_body(msg)
                    reply_text = "\n".join(line for line in reply_text.splitlines() if not line.lstrip().startswith(">"))
                    if re.search(r"\b(unsubscribe|remove me|stop emailing|stop contacting|no further emails|no thanks)\b",
                                 reply_text, re.I):
                        recipient = db.execute("SELECT recipient FROM messages WHERE id=?", (matched["id"],)).fetchone()["recipient"]
                        db.execute("INSERT OR IGNORE INTO suppressions(profile,email,reason,added_at) VALUES(?,?,?,?)",
                                   (profile, recipient, "recipient opt-out reply", stamp))
                    replies += 1
        db.commit()
        return {"replies": replies, "bounces": bounces}
    finally:
        try:
            client.logout()
        except Exception:
            pass
