"""The crawl's inputs: one `Source` per entry of sources/seeds.yaml, and the `Origin` of each document found."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

VIA = ("live", "wayback", "manual")


@dataclass(frozen=True)
class Source:
    """One entry of sources/seeds.yaml."""

    id: str
    publisher: str
    scheme: str
    region: str
    countries: list[str]
    doc_type: str
    url: str | None = None
    via: str = "live"
    follow: str | None = None
    save_page: bool = False
    title: str | None = None  # for the seed document itself, when its own title is unusable
    notes: str | None = None


@dataclass(frozen=True)
class Origin:
    """How a document was found: `via` (live, wayback, manual), the page that linked to it and the link's label."""

    via: str
    discovered_from: str | None = None
    link_text: str = ""


def load_sources(path: Path) -> list[Source]:
    sources = [Source(**entry) for entry in yaml.safe_load(path.read_text())["sources"]]
    ids = [s.id for s in sources]
    if duplicates := {i for i in ids if ids.count(i) > 1}:
        raise SystemExit(f"duplicate source ids in {path}: {sorted(duplicates)}")
    for source in sources:
        if source.via not in VIA:
            raise SystemExit(f"{source.id}: via must be live, wayback or manual")
        if source.via != "manual" and not source.url:
            raise SystemExit(f"{source.id}: url is required unless via is manual")
        if source.follow:
            re.compile(source.follow)
    return sources
