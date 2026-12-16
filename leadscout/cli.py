from __future__ import annotations

import argparse
import json
from pathlib import Path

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
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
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
