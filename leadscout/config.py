from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml


def load_campaign(path: str | Path) -> dict[str, Any]:
    source = Path(path).expanduser().resolve()
    data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not data.get("name"):
        raise ValueError("Campaign config must be a mapping with a name")
    data["_config_path"] = str(source)
    data["_campaign_dir"] = str(source.parent)
    data.setdefault("output_dir", source.parent / "output")
    data["output_dir"] = str((source.parent / data["output_dir"]).resolve()) if not Path(data["output_dir"]).is_absolute() else str(Path(data["output_dir"]))
    limits = data.setdefault("limits", {})
    limits.setdefault("max_companies", 100)
    limits.setdefault("max_pages_per_site", 10)
    limits.setdefault("max_probes_per_domain", 5)
    limits.setdefault("timeout_seconds", 15)
    limits.setdefault("rate_limit_seconds", 1.0)
    return data


def normalize_domain(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    candidate = value if "://" in value else "https://" + value
    return (urlparse(candidate).hostname or "").lower().removeprefix("www.").rstrip(".")


def campaign_path(config: dict, value: str | Path) -> Path:
    p = Path(value)
    if p.is_absolute():
        return p
    return Path(config["_campaign_dir"]) / p
