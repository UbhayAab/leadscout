from __future__ import annotations

import re
from pathlib import Path

import yaml


PROFILE_ROOT = Path("profiles")
EXAMPLE_PROFILE = {
    "name": "Alex Example", "email": "alex@example.com", "signature": "Alex Example",
    "links": {"linkedin": "https://example.com/alex"}, "resume_path": "resume.pdf",
    "target_titles": ["Product Manager", "Product Lead"], "seniority": ["mid", "senior"],
    "locations": ["Remote", "United States"], "remote_rules": {"remote_only": True},
    "salary_notes": "Fictional profile. Add private compensation preferences here.",
    "keywords": ["product", "SaaS"], "exclude": [],
}


def profile_dir(name: str, root: Path | str = PROFILE_ROOT) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,49}", name):
        raise ValueError("Profile name must use letters, numbers, hyphens or underscores")
    return Path(root) / name


def init_profile(name: str, root: Path | str = PROFILE_ROOT) -> Path:
    path = profile_dir(name, root)
    if path.exists() and any(path.iterdir()):
        raise FileExistsError(f"Profile already exists: {path}")
    (path / "templates").mkdir(parents=True, exist_ok=True)
    (path / "data").mkdir(exist_ok=True)
    doc = dict(EXAMPLE_PROFILE)
    doc["name"] = name.replace("-", " ").replace("_", " ").title()
    doc["email"] = ""
    doc["signature"] = doc["name"]
    (path / "profile.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    (path / "templates" / "job.j2").write_text("Hi {{ person }},\n\n{{ personalized_line }}\n\n{{ company_question }}\n\nI would welcome the chance to share how my experience could help.\n\n{{ signature }}\n", encoding="utf-8")
    (path / "templates" / "sales.j2").write_text("Hi {{ person }},\n\n{{ personalized_line }}\n\nIf useful, I can share a short overview.\n\n{{ signature }}\n\n{{ opt_out_line }}", encoding="utf-8")
    (path / "services.md").write_text("Describe your services here. This file is private to the profile.\n", encoding="utf-8")
    (path / "campaigns").mkdir(exist_ok=True)
    (path / "campaigns" / "job.yaml").write_text(yaml.safe_dump({
        "name": f"{name}-job", "campaign_type": "job", "output_dir": "../data/job",
        "sources": [{"type": "seed_csv", "path": "../data/jobs.csv", "name": "linkedin_export"},
            {"type": "ats", "boards": []},
            {"type": "hn_hiring"}, {"type": "yc_directory"}, {"type": "remoteok"},
            {"type": "weworkremotely"}, {"type": "jobicy"},
            {"type": "funding_rss", "urls": []}],
        "limits": {"max_companies": 100, "rate_limit_seconds": 1.0}, "scoring": {"row_mode": "person"},
    }, sort_keys=False), encoding="utf-8")
    (path / "campaigns" / "sales.yaml").write_text(yaml.safe_dump({
        "name": f"{name}-sales", "campaign_type": "sales", "output_dir": "../data/sales",
        "sources": [{"type": "seed_csv", "path": "../data/companies.csv"}],
        "limits": {"max_companies": 100, "rate_limit_seconds": 1.0}, "scoring": {"row_mode": "person"},
    }, sort_keys=False), encoding="utf-8")
    (path / "data" / "jobs.csv").write_text("company,website,title,description,location\n", encoding="utf-8")
    (path / "data" / "companies.csv").write_text("name,website,country,sector\n", encoding="utf-8")
    return path


def load_profile(name: str, root: Path | str = PROFILE_ROOT) -> tuple[Path, dict]:
    path = profile_dir(name, root)
    profile_file = path / "profile.yaml"
    if not profile_file.exists():
        raise FileNotFoundError(f"Profile does not exist: {name}. Run leadscout init {name}")
    return path, yaml.safe_load(profile_file.read_text(encoding="utf-8")) or {}
