"""The two texts each chunk is indexed as: its context line and what the vector model sees.

Changing anything here changes the stored chunks or vectors: bump builder.INDEX_VERSION so the index is rebuilt."""

from __future__ import annotations

import re

from cost_audit.index.chunking import Chunk


def context_line(document: dict, chunk: Chunk) -> str:
    """Document-level facts prepended to every chunk, so a table row like
    '| Card Not Present | 1.40% |' is still findable by scheme, country and title."""
    countries = ", ".join(document["country_hint"]) or "multi-country"
    pages = ""
    if chunk.page_start is not None:
        pages = f"p. {chunk.page_start}" + (f"-{chunk.page_end}" if chunk.page_end != chunk.page_start else "")
    fields = [
        document["title"], document["publisher"], f"{document['scheme']} {document['doc_type']}",
        f"{document['region']} ({countries})",
        f"effective {document['effective_date_hint']}" if document["effective_date_hint"] else "",
        pages, chunk.heading,
    ]
    return " | ".join(f for f in fields if f)


def embedding_text(context: str, text: str) -> str:
    """What the vector model sees: the context line plus the chunk with numeric table
    cells dropped. A grid of '1.40% | 1.65% | 2.15%' drowns the row and column labels
    ('Card Not Present', 'Infinite') and pushes them past e5's 512-token window, so
    rate tables were unreachable by vector search. BM25 still indexes the full text."""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            lines.append(line)
            continue
        cells = [re.sub(r"<br>|<[^>]+>|\*\*", " ", c).strip() for c in stripped.strip("|").split("|")]
        labels = [c for c in cells if c and not re.fullmatch(r":?-+:?", c)
                  and not (re.search(r"\d", c) and len(re.sub(r"[^A-Za-zÀ-ÿ]", "", c)) <= 3)]
        if labels:
            lines.append(" | ".join(labels))
    return f"{context}\n" + "\n".join(lines)
