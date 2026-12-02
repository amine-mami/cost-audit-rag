"""Markdown → chunks, and the two texts each chunk is indexed as: its context line and what the vector model sees.

Changing anything here changes the stored chunks or vectors: bump rag.INDEX_VERSION so the index is rebuilt."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

MAX_CHARS = 1400  # ~400-500 e5 tokens of prose; the vector sees tables without their numbers (embedding_text)

PAGE_MARK = re.compile(r"^<!-- page (\d+) -->$")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
TABLE_RULE = re.compile(r"\|?[\s:|-]+\|?")


@dataclass(frozen=True)
class Block:
    kind: str  # heading | table | text
    text: str
    page: int | None
    level: int = 0


@dataclass(frozen=True)
class Chunk:
    text: str
    heading: str
    page_start: int | None
    page_end: int | None


def _blocks(markdown: str) -> Iterator[Block]:
    """Headings, tables (runs of `|` lines) and paragraphs, tagged with their page."""
    page: int | None = None
    lines: list[str] = []
    kind = "text"

    def flush() -> Iterator[Block]:
        if lines:
            yield Block(kind, "\n".join(lines).strip(), page)
            lines.clear()

    for raw in markdown.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if marker := PAGE_MARK.match(stripped):
            yield from flush()
            page = int(marker.group(1))
        elif heading := HEADING.match(stripped):
            yield from flush()
            text = re.sub(r"<[^>]+>|[*_`]+", "", heading.group(2)).strip()  # <mark>, <sup>, bold
            if text:
                yield Block("heading", text, page, len(heading.group(1)))
        elif not stripped or re.fullmatch(r"#+", stripped):
            yield from flush()
        else:
            line_kind = "table" if stripped.startswith("|") else "text"
            if lines and line_kind != kind:
                yield from flush()
            kind = line_kind
            lines.append(line)
    yield from flush()


def _header_size(rows: list[str]) -> int:
    """Rows that head a table: the column row and its rule, or three when markdownify emits an empty header
    row and the real column names are the next row."""
    if len(rows) > 1 and TABLE_RULE.fullmatch(rows[1]):
        return 3 if not re.sub(r"[|\s]", "", rows[0]) and len(rows) > 2 else 2
    return 1


def _split_table(table: str, limit: int) -> list[str]:
    """Row groups under `limit`, each repeating the header so rates keep their columns."""
    rows = table.splitlines()
    size = _header_size(rows)
    header, body = rows[:size], rows[size:]
    header_chars = sum(len(r) + 1 for r in header)
    pieces, group = [], []
    chars = header_chars
    for row in body:
        if group and chars + len(row) + 1 > limit:
            pieces.append("\n".join(header + group))
            group, chars = [], header_chars
        group.append(row)
        chars += len(row) + 1
    if group or not pieces:
        pieces.append("\n".join(header + group))
    return pieces


def _split_text(text: str, limit: int) -> list[str]:
    """Paragraph pieces under `limit`, cut at sentence ends, else at spaces."""
    pieces, rest = [], text
    while len(rest) > limit:
        window = rest[:limit]
        cut = max(window.rfind(". "), window.rfind("\n"))
        if cut < limit // 2:
            cut = window.rfind(" ")
        cut = cut + 1 if cut > 0 else limit
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        pieces.append(rest)
    return pieces


def _pieces(block: Block, limit: int) -> list[str]:
    if block.kind == "table":
        return _split_table(block.text, limit) if len(block.text) > limit else [block.text]
    return _split_text(block.text, limit)


class _Packer:
    """Greedy packing: the chunk being filled, the heading path in force, and the chunks finished so far."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.chunks: list[Chunk] = []
        self.path: list[tuple[int, str]] = []  # (level, text) of the headings above the current block
        self.parts: list[str] = []
        self.pages: list[int] = []
        self.heading = ""  # the path where the chunk being filled starts
        self.previous_heading_level = 0  # level of the previous block when it was a heading

    @property
    def size(self) -> int:
        return sum(len(part) + 2 for part in self.parts)

    def flush(self) -> None:
        if self.parts:
            self.chunks.append(
                Chunk("\n\n".join(self.parts), self.heading, min(self.pages, default=None), max(self.pages, default=None))
            )
            self.parts.clear()
            self.pages.clear()

    def add_heading(self, block: Block) -> None:
        """A heading starts a new chunk once the current one holds a quarter of `limit`; otherwise it stays
        inline, so short sections don't become one-line chunks."""
        if self.size >= self.limit // 4:
            self.flush()
        self._extend_path(block)
        if self.parts:
            self.parts.append(f"{'#' * block.level} {block.text}")
        self.previous_heading_level = block.level

    def _extend_path(self, block: Block) -> None:
        if self.previous_heading_level == block.level and self.path and self.path[-1][0] == block.level:
            # PDF titles split over lines arrive as consecutive same-level headings
            # ("Visa Canada" / "Consumer Credit Products" / "Interchange Reimbursement Fees").
            self.path[-1] = (block.level, f"{self.path[-1][1]} {block.text}")
        else:
            self.path = [(level, text) for level, text in self.path if level < block.level] + [(block.level, block.text)]

    def add_content(self, block: Block) -> None:
        self.previous_heading_level = 0
        for piece in _pieces(block, self.limit):
            # A small remainder ("Valid From: 01-Oct-25", a table title) rides along
            # with the next piece instead of becoming a chunk detached from its table.
            if self.parts and self.size + len(piece) > self.limit and self.size >= self.limit // 4:
                self.flush()
            if not self.parts:
                self.heading = " > ".join(text for _, text in self.path)
            self.parts.append(piece)
            if block.page is not None:
                self.pages.append(block.page)


def chunk_markdown(markdown: str, limit: int = MAX_CHARS) -> list[Chunk]:
    """Chunks of at most `limit` characters (a single oversized row aside), each with the heading path in force
    where it starts."""
    packer = _Packer(limit)
    for block in _blocks(markdown):
        if block.kind == "heading":
            packer.add_heading(block)
        else:
            packer.add_content(block)
    packer.flush()
    return packer.chunks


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
