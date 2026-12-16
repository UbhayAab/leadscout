from __future__ import annotations

import argparse
import json
from pathlib import Path
import csv

from .profiles import init_profile, load_profile
from .demo import run_fixture
from .funnel import render_report
from .outreach import connect_ledger, due_followups, send_drafts, send_followups, check_inbox
from .io import read_jsonl

from .config import load_campaign
from .pipeline import (FILES, output_dir, run_all, stage_contacts, stage_crawl, stage_discover,
                       stage_enrich, stage_export, stage_people, stage_score, stage_verify)
from .io import read_jsonl


def _parser():
    parser = argparse.ArgumentParser(prog="leadscout", description="Discover and research B2B companies from public sources")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in (*FILES, "score", "export", "run"):
        p = sub.add_parser(command)
        p.add_argument("campaign", help="Path to a YAML campaign config")
        p.add_argument("--max-companies", type=int)
        p.add_argument("--output-dir")
        p.add_argument("--seed-csv", help="Import a public seed CSV before configured campaign sources")
        if command in {"crawl", "run"}:
            p.add_argument("--render-js", action="store_true", help="Opt in to Playwright rendering for public pages")
    init = sub.add_parser("init", help="Create an isolated private user profile")
    init.add_argument("name")
    for command in ("dry-run", "draft", "send", "follow-up", "inbox", "report", "suppress"):
        p = sub.add_parser(command)
        p.add_argument("name")
        if command in {"dry-run", "draft", "send", "follow-up"}:
            p.add_argument("--mode", choices=("job", "sales"), default="job")
        if command == "dry-run":
            p.add_argument("--max-companies", type=int, default=10)
        if command == "send":
            p.add_argument("--live", action="store_true", help="Required to send email")
            p.add_argument("--allow-catch-all", action="store_true")
            p.add_argument("--daily-cap", type=int, default=20)
        if command == "follow-up":
            p.add_argument("--live", action="store_true", help="Required to send email")
            p.add_argument("--after-days", type=int, default=4)
        if command == "suppress":
            p.add_argument("email")
            p.add_argument("--reason", default="manual suppression")
    profile_run = sub.add_parser("run-profile", aliases=["profile-run"])
    profile_run.add_argument("name")
    profile_run.add_argument("--mode", choices=("job", "sales"), default="job")
    profile_run.add_argument("--max-companies", type=int)
    profile_run.add_argument("--output-dir")
    profile_run.add_argument("--render-js", action="store_true")
    profile_run.add_argument("--llm-judge", choices=("openai", "anthropic"), help="Optional paid relevance judge, after deterministic filters")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    if args.command == "init":
        print(init_profile(args.name))
        return
    if args.command == "report":
        path, _ = load_profile(args.name)
        data = path / "data"
        report = render_report(data, data / "ledger.sqlite", args.name)
        (data / "report.md").write_text(report, encoding="utf-8")
        print(report, end="")
        return
    if args.command == "suppress":
        path, _ = load_profile(args.name)
        db = connect_ledger(path / "data" / "ledger.sqlite")
        db.execute("INSERT OR IGNORE INTO suppressions(profile,email,reason,added_at) VALUES(?,?,?,datetime('now'))",
                   (args.name, args.email.strip().lower(), args.reason))
        db.commit()
        print(json.dumps({"suppressed": args.email.strip().lower()}))
        return
    if args.command == "dry-run":
        path, profile = load_profile(args.name)
        print(json.dumps(run_fixture(path, profile, args.mode, args.max_companies), indent=2))
        return
    if args.command in {"run-profile", "profile-run"}:
        path, profile = load_profile(args.name)
        config = load_campaign(path / "campaigns" / f"{args.mode}.yaml")
        config["_profile"] = profile
        if args.llm_judge:
            from .llm_judge import build_judge
            config["_llm_judge"] = build_judge(args.llm_judge)
        result = run_all(config, output=args.output_dir, max_companies=args.max_companies, render_js=args.render_js)
        print(json.dumps(result, indent=2, sort_keys=True))
        return
    if args.command == "draft":
        path, profile = load_profile(args.name)
        rows = read_jsonl(path / "data" / args.mode / "scored.jsonl")
        template = path / "templates" / f"{args.mode}.j2"
        from .outreach import write_drafts
        services = (path / "services.md").read_text(encoding="utf-8") if args.mode == "sales" and (path / "services.md").exists() else ""
        drafts = write_drafts(rows, profile, template, args.mode, path / "data" / args.mode / "drafts", services)
        print(json.dumps({"drafts": len(drafts), "output": str(path / "data" / args.mode / "drafts")}, indent=2))
        return
    if args.command == "send":
        path, profile = load_profile(args.name)
        draft_dir = path / "data" / args.mode / "drafts"
        drafts = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(draft_dir.glob("*.json"))]
        db = connect_ledger(path / "data" / "ledger.sqlite")
        verified = {row.get("address", row.get("value", "")).strip().lower() for row in read_jsonl(path / "data" / args.mode / "verified.jsonl")
                    if row.get("outcome") == "deliverable" or (args.allow_catch_all and row.get("outcome") == "catch_all")}
        result = send_drafts(db, args.name, profile, args.mode, drafts, live=args.live,
                             allow_catch_all=args.allow_catch_all, daily_cap=args.daily_cap,
                             verified_addresses=verified)
        print(json.dumps(result, indent=2))
        return
    if args.command == "follow-up":
        path, profile = load_profile(args.name)
        db = connect_ledger(path / "data" / "ledger.sqlite")
        check_inbox(db, args.name)
        rows = due_followups(db, days=args.after_days)
        print(json.dumps(send_followups(db, rows, profile, live=args.live), indent=2))
        return
    if args.command == "inbox":
        path, _ = load_profile(args.name)
        db = connect_ledger(path / "data" / "ledger.sqlite")
        print(json.dumps(check_inbox(db, args.name), indent=2))
        return
    config = load_campaign(args.campaign)
    if args.seed_csv:
        config.setdefault("sources", []).insert(0, {"type": "seed_csv", "path": str(Path(args.seed_csv).expanduser().resolve()), "name": "cli_seed_import"})
    out = output_dir(config, args.output_dir)
    cap = args.max_companies
    if cap is not None:
        config["limits"]["max_companies"] = min(int(config["limits"]["max_companies"]), cap)
    if args.command == "run":
        result = run_all(config, output=out, max_companies=cap, render_js=getattr(args, "render_js", False))
    elif args.command == "discover":
        result = {"companies": stage_discover(config, out, limit=cap)}
    elif args.command == "crawl":
        result = {"pages": stage_crawl(config, out, limit=cap, render_js=args.render_js)}
    elif args.command == "contacts":
        result = {"contacts": stage_contacts(config, out)}
    elif args.command == "people":
        result = {"people": stage_people(config, out)}
    elif args.command == "verify":
        result = {"verified": stage_verify(config, out)}
    elif args.command == "enrich":
        result = {"insights": stage_enrich(config, out)}
    elif args.command == "score":
        result = {"scored_rows": stage_score(config, out)}
    else:
        result = {"leads": stage_export(config, out)}
    result["output_dir"] = str(out)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
