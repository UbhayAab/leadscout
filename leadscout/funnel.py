from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .outreach import connect_ledger

IST = timezone(timedelta(hours=5, minutes=30))


def role_matches(job: dict, profile: dict, judge=None) -> tuple[bool, list[str]]:
    text = " ".join(str(job.get(k, "")) for k in ("title", "description", "location", "workplace_type")).casefold()
    titles = [x.casefold() for x in profile.get("target_titles", [])]
    keywords = [x.casefold() for x in profile.get("keywords", [])]
    excluded = [x.casefold() for x in profile.get("exclude", [])]
    location_rules = [x.casefold() for x in profile.get("locations", [])]
    if any(word and word in text for word in excluded):
        return False, ["excluded_term"]
    title_text = " ".join(str(job.get(k, "")) for k in ("title", "description")).casefold()
    title_ok = not titles or any(t in title_text for t in titles)
    keyword_ok = not keywords or any(k in text for k in keywords)
    loc = str(job.get("location", "")).casefold()
    location_ok = not location_rules or any(x in loc for x in location_rules)
    remote_only = profile.get("remote_rules", {}).get("remote_only", False)
    remote_ok = not remote_only or bool(re.search(r"remote|anywhere", text))
    reasons = [key for key, ok in (("title", title_ok), ("keyword", keyword_ok), ("location", location_ok), ("remote", remote_ok)) if ok]
    deterministic = title_ok and keyword_ok and location_ok and remote_ok
    if not deterministic:
        return False, reasons
    if judge is not None and not judge(job, profile):
        return False, [*reasons, "optional_judge_rejected"]
    return True, reasons


def import_csv(path: Path | str) -> list[dict]:
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def funnel_counts(data_dir: Path | str, ledger_path: Path | str, profile: str, *, now=None) -> dict:
    root = Path(data_dir)
    now = now or datetime.now(timezone.utc)
    cutoffs = {"today": now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0),
               "7_days": now - timedelta(days=7)}
    stages = ("companies_found", "crawled", "with_people", "verified", "drafted", "sent", "replied", "bounced")
    events: dict[str, dict[str, datetime]] = {key: {} for key in stages}
    def record(stage, key, stamp):
        try:
            at = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else now
        except (ValueError, AttributeError):
            at = now
        events[stage][str(key)] = min(events[stage].get(str(key), at), at)
    files = {"companies_found": "companies.jsonl", "crawled": "pages.jsonl", "with_people": "people.jsonl",
             "verified": "verified.jsonl", "drafted": "drafts.jsonl"}
    for stage, filename in files.items():
        for path in (root.rglob(filename) if root.exists() else []):
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if stage == "crawled" and row.get("status", 200) == 0:
                    continue
                key = row.get("company_id") or row.get("lead_id") or row.get("person_id")
                if stage == "verified" and row.get("outcome") != "deliverable":
                    continue
                record(stage, key, row.get("created_at") or row.get("checked_at") or row.get("fetched_at"))
    db = connect_ledger(ledger_path)
    for row in db.execute("SELECT company_id,id,sent_at,reply_at,bounced_at FROM messages WHERE profile=?", (profile,)):
        if row["sent_at"]:
            record("sent", row["company_id"], row["sent_at"])
        if row["reply_at"]:
            record("replied", row["company_id"], row["reply_at"])
        if row["bounced_at"]:
            record("bounced", row["company_id"], row["bounced_at"])
    db.close()
    report = {}
    for period, cutoff in cutoffs.items():
        counts = {stage: sum(cutoff <= stamp <= now for stamp in values.values()) for stage, values in events.items()}
        conversions = {}
        pairs = list(zip(stages[:-1], stages[1:-1])) + [("sent", "bounced")]
        for before, after in pairs:
            conversions[f"{before}_to_{after}"] = round(counts[after] / counts[before], 4) if counts[before] else None
        report[period] = {"counts": counts, "conversion": conversions}
    report["stages"] = list(stages)
    return report


def render_report(data_dir: Path | str, ledger_path: Path | str, profile: str, *, now=None) -> str:
    report = funnel_counts(data_dir, ledger_path, profile, now=now)
    stages = report["stages"]
    lines = [f"# Leadscout funnel: {profile}", "", "| Stage | Today | 7 days |", "|---|---:|---:|"]
    for stage in stages:
        lines.append(f"| {stage.replace('_', ' ').title()} | {report['today']['counts'][stage]} | {report['7_days']['counts'][stage]} |")
    lines.extend(["", "## Conversion", "", "| Transition | Today | 7 days |", "|---|---:|---:|"])
    pairs = list(zip(stages[:-1], stages[1:-1])) + [("sent", "bounced")]
    for before, after in pairs:
        key = f"{before}_to_{after}"
        fmt = lambda v: "n/a" if v is None else f"{v:.1%}"
        lines.append(f"| {before.replace('_', ' ')} to {after.replace('_', ' ')} | {fmt(report['today']['conversion'][key])} | {fmt(report['7_days']['conversion'][key])} |")
    return "\n".join(lines) + "\n"
