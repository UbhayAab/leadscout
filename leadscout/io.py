from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Iterable, Iterator


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def write_jsonl(path: Path, rows: Iterable[dict], *, merge_key: str | None = None) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    prior = read_jsonl(path) if merge_key else []
    merged = {str(row.get(merge_key)): row for row in prior} if merge_key else {}
    output = list(rows)
    if merge_key:
        for row in output:
            merged[str(row.get(merge_key))] = row
        output = list(merged.values())
    fd, name = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            for row in output:
                stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return len(output)


def stable_id(*parts: object, length: int = 20) -> str:
    raw = "\x1f".join(str(p or "").strip().casefold() for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def iter_jsonl(path: Path) -> Iterator[dict]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)
