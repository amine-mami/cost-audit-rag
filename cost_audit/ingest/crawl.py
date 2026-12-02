"""Collect the publications listed in sources/seeds.yaml into a versioned corpus (see corpus.py for the layout).

    corpus/inbox/<source>/                   files saved by hand; ingested on every run
    corpus/runs/<UTC timestamp>.json         outcome of each source in a run

    uv run python -m cost_audit.ingest.crawl --history --since 2025-01-01    # add older versions from the Wayback Machine

Every step prints a timestamped line; on a terminal, progress bars follow the sources and the documents of the current one.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

from cost_audit.ingest.corpus import Corpus, Origin, Source, mark_archived
from cost_audit.ingest.fetch import Fetched, Fetcher, FetchError, discover_links
from cost_audit.ingest.progress import Progress

INBOX_SUFFIXES = {".pdf", ".html", ".htm"}
HISTORY_DOC_TYPES = {"interchange", "scheme_fee", "regulation"}  # rulebooks and surveys hold no rates and are huge
VIA = ("live", "wayback", "manual")

Log = Callable[[str], None]
Track = Callable[[Sequence[Any], str], Iterable[Any]]  # (items, description) -> items, drawn as a bar while iterated


def _no_log(message: str) -> None:
    pass


def _no_track(items: Sequence[Any], description: str) -> Iterable[Any]:
    return items


@dataclass
class SourceReport:
    id: str
    status: str = "ok"
    documents: int = 0
    new: int = 0
    failures: list[dict] = field(default_factory=list)

    def fail(self, url: str, error: FetchError) -> None:
        self.failures.append({"url": url, "status": error.status, "detail": error.detail})

    def finish(self) -> None:
        if self.failures:
            self.status = "partial" if self.documents else "failed"
        elif not self.documents:
            self.status = "empty"


# ── Normal crawl ─────────────────────────────────────────────────────────────

Store = Callable[[Fetched, Origin], int]  # returns 1 when the document is new to the corpus


def _outcome(new: int) -> str:
    return "new" if new else "already stored"


def _failed(error: FetchError) -> str:
    return f"failed {error.status} {error.detail}".rstrip()


def crawl_source(
    source: Source, fetcher: Fetcher, corpus: Corpus, now: str, log: Log = _no_log, track: Track = _no_track,
) -> SourceReport:
    report = SourceReport(source.id)

    def store(fetched: Fetched, origin: Origin) -> int:
        report.documents += 1
        new = corpus.store(source, fetched, origin, now)
        report.new += new
        return new

    if source.url and source.via != "manual":
        try:
            _crawl_seed(source, fetcher, store, report, log, track)
        except FetchError as error:
            report.fail(source.url, error)
            log(f"{source.id}: {_failed(error)}")
    for path in track(_inbox_files(corpus.root, source), f"{source.id} inbox"):
        new = store(_inbox_document(source, path), Origin("manual", link_text=path.stem))
        log(f"{source.id}: {path.name}: {_outcome(new)}")
    report.finish()
    return report


def _crawl_seed(source: Source, fetcher: Fetcher, store: Store, report: SourceReport, log: Log, track: Track) -> None:
    wayback = source.via == "wayback"
    if not (source.follow or source.save_page):
        new = store(fetcher.get(source.url, wayback=wayback).expect("pdf"), Origin(source.via))
        log(f"{source.id}: {_name(source.url)}: {_outcome(new)}")
        return
    page = fetcher.get_page(source.url, wayback=wayback).expect("html")
    if source.save_page:
        log(f"{source.id}: listing page: {_outcome(store(page, Origin(source.via)))}")
    if source.follow:
        _crawl_linked_pdfs(source, page, fetcher, store, report, log, track)


def _crawl_linked_pdfs(
    source: Source, page: Fetched, fetcher: Fetcher, store: Store, report: SourceReport, log: Log, track: Track,
) -> None:
    links = list(discover_links(page, re.compile(source.follow)).items())
    log(f"{source.id}: {len(links)} link(s) on the listing page")
    if not links:
        report.failures.append({"url": source.url, "status": "no_links_matched", "detail": source.follow})
        log(f"{source.id}: failed no_links_matched {source.follow}")
    seed_host = urlsplit(source.url).netloc
    for number, (url, link_text) in enumerate(track(links, source.id), start=1):
        label = f"{source.id} [{number}/{len(links)}] {_name(url)}"
        archived = source.via == "wayback" and urlsplit(url).netloc == seed_host
        try:
            document = fetcher.get(url, wayback=archived).expect("pdf")
            new = store(document, Origin("wayback" if archived else "live", source.url, link_text))
            log(f"{label}: {_outcome(new)}")
        except FetchError as error:
            report.fail(url, error)
            log(f"{label}: {_failed(error)}")


def _inbox_files(root: Path, source: Source) -> list[Path]:
    inbox = root / "inbox" / source.id
    return [p for p in sorted(inbox.glob("*")) if p.suffix.lower() in INBOX_SUFFIXES] if inbox.is_dir() else []


def _inbox_document(source: Source, path: Path) -> Fetched:
    content_type = "application/pdf" if path.suffix.lower() == ".pdf" else "text/html"
    return Fetched(f"inbox:{source.id}/{path.name}", str(path), path.read_bytes(), content_type, None, None)


# ── History crawl ────────────────────────────────────────────────────────────


def _name(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or url


@dataclass
class _Document:
    """One stored document URL being brought up to date."""

    source: Source
    report: SourceReport
    url: str
    record: dict
    stored: dict[str, dict]  # CDX digest -> record, for the files already stored under this URL


class _HistoryCrawl:
    """The shared state of one `crawl_history` run: its steps are one source, one document URL, one version."""

    def __init__(self, corpus: Corpus, fetcher: Fetcher, since: str, now: str, log: Log, track: Track) -> None:
        self.corpus, self.fetcher, self.since, self.now, self.log, self.track = corpus, fetcher, since, now, log, track
        self.known: dict[str, dict[str, dict]] = {}  # source id -> stored document URL -> record
        for record in corpus.records.values():
            if record["url"].startswith(("http://", "https://")):
                self.known.setdefault(record["source_id"], {}).setdefault(record["url"], record)

    def source(self, source: Source) -> SourceReport:
        report = SourceReport(source.id)
        documents = dict(self.known.get(source.id, {}))
        self.log(f"{source.id}: {len(documents)} stored document URL(s)")
        older = {}
        if source.url and source.follow and source.via != "manual":
            older = self._older_documents(source, documents, report)
            documents.update(older)
        self.log(f"{source.id}: checking {len(documents)} document URL(s) ({len(older)} only in old listings)")
        items = list(documents.items())
        for number, (url, record) in enumerate(self.track(items, source.id), start=1):
            self._document(source, report, url, record, f"{source.id} [{number}/{len(items)}] {_name(url)}")
        report.finish()
        return report

    def _fail(self, report: SourceReport, url: str, error: FetchError) -> None:
        report.fail(url, error)
        self.log(f"    failed {error.status}: {url} {error.detail}".rstrip())

    def _older_documents(self, source: Source, known: dict[str, dict], report: SourceReport) -> dict[str, dict]:
        """Document URLs that earlier versions of the source's listing page linked to and that no longer
        appear in the corpus: publishers rename a file per release, so older tables live under other URLs."""
        pattern = re.compile(source.follow)
        found: dict[str, dict] = {}
        try:
            stamps = [stamp for stamp, _ in self.fetcher.versions(source.url, self.since)]
        except FetchError as error:
            self._fail(report, source.url, error)
            return found
        self.log(f"{source.id}: reading {len(stamps)} captures of the listing page {source.url}")
        for number, stamp in enumerate(self.track(stamps, f"{source.id} captures"), start=1):
            try:
                page = self.fetcher.get_snapshot(source.url, stamp)
            except FetchError as error:
                self._fail(report, f"{source.url}@{stamp}", error)
                continue
            if page.kind != "html":
                continue
            links = discover_links(page, pattern)
            before = len(found)
            for url, label in links.items():
                if url not in known and url not in found:
                    found[url] = {"content_type": "pdf", "link_text": label, "discovered_from": source.url}
            self.log(f"{source.id}: listing capture {number}/{len(stamps)} {stamp}: {len(links)} link(s), "
                     f"{len(found) - before} not seen before")
        return found

    def _document(self, source: Source, report: SourceReport, url: str, record: dict, label: str) -> None:
        try:
            runs = self.fetcher.versions(url, self.since)
            if not runs:
                raise FetchError("not_archived", f"no Wayback snapshot of {url} since {self.since}")
        except FetchError as error:
            self.log(label)
            self._fail(report, url, error)
            return
        self.log(f"{label}: {len(runs)} capture(s)")
        document = _Document(source, report, url, record, self.corpus.archive_digests(source.id, url))
        for stamp, digest in runs:
            try:
                self._version(document, stamp, digest)
            except FetchError as error:
                self._fail(report, f"{url}@{stamp}", error)

    def _version(self, target: _Document, stamp: str, digest: str) -> None:
        source, report, record = target.source, target.report, target.record
        if digest in target.stored:  # the same bytes are already stored: only date them, never fetch or touch them
            report.documents += 1
            mark_archived(target.stored[digest], stamp)
            self.log(f"    {stamp} digest matches a stored file: already stored")
            return
        fetched = self.fetcher.get_snapshot(target.url, stamp).expect(record["content_type"])
        report.documents += 1
        existing = self.corpus.find(source, fetched)
        if existing is None:
            origin = Origin("wayback", record.get("discovered_from"), record.get("link_text") or "")
            report.new += self.corpus.store(source, fetched, origin, self.now, archived_since=stamp)
            target.stored[digest] = self.corpus.find(source, fetched)
            outcome = "new"
        else:
            mark_archived(existing, stamp)
            outcome = "already stored"
        self.log(f"    {stamp} {fetched.kind} {len(fetched.content) // 1024} KB: {outcome}")


def crawl_history(
    corpus: Corpus, sources: list[Source], fetcher: Fetcher, since: str, now: str,
    on_source: Callable[[SourceReport], None] | None = None, log: Log | None = None, track: Track | None = None,
) -> list[SourceReport]:
    """Add the versions of every document that the Wayback Machine captured since `since`.

    Two ways to find them: each stored document URL is looked up in the archive, and each earlier capture
    of a listing page (a source with `follow`) is searched for links to files since renamed or removed.
    Each distinct version becomes a normal record with its snapshot timestamp, so the table in force on a
    past date can be found. A record that already exists is left exactly as it is.

    `log` receives a line for every step (listing capture, document, version, failure) so a long run can be watched;
    `track` wraps the listing captures and the documents of a source so that a bar can follow them."""
    crawl = _HistoryCrawl(corpus, fetcher, since, now, log or _no_log, track or _no_track)
    reports = []
    for source in sources:
        if source.doc_type not in HISTORY_DOC_TYPES:
            crawl.log(f"{source.id}: skipped ({source.doc_type} documents hold no rates)")
            continue
        reports.append(crawl.source(source))
        if on_source:
            on_source(reports[-1])
    return reports


# ── Command line ─────────────────────────────────────────────────────────────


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


def _print(line: str) -> None:
    print(line, flush=True)


def print_report(report: SourceReport, write: Callable[[str], None] = _print) -> None:
    write(f"{report.status:8} {report.id:38} docs={report.documents:<3} new={report.new:<3} failures={len(report.failures)}")
    for failure in report.failures:
        write(f"         └ {failure['status']}: {failure['url']} {failure['detail']}")


def _duration(seconds: float) -> str:
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def summary_line(reports: list[SourceReport], seconds: float) -> str:
    counts = Counter(report.status for report in reports)
    statuses = ", ".join(f"{status} {counts[status]}" for status in ("ok", "empty", "partial", "failed") if counts[status])
    return (
        f"done in {_duration(seconds)}: {len(reports)} source(s){f' ({statuses})' if statuses else ''}, "
        f"{sum(r.documents for r in reports)} document(s), {sum(r.new for r in reports)} new, "
        f"{sum(len(r.failures) for r in reports)} failure(s)"
    )


def write_run_report(root: Path, reports: list[SourceReport], started: str) -> Path:
    path = root / "runs" / f"{started.replace(':', '')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([r.__dict__ for r in reports], indent=2, ensure_ascii=False))
    return path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seeds", type=Path, default=Path("sources/seeds.yaml"))
    parser.add_argument("--out", type=Path, default=Path("corpus"))
    parser.add_argument("--only", nargs="+", metavar="ID", help="crawl only these source ids")
    parser.add_argument("--delay", type=float, default=1.5, help="seconds between requests to one host (doubled for Wayback)")
    parser.add_argument("--history", action="store_true",
                        help="instead of crawling, add the versions the Wayback Machine captured since --since")
    parser.add_argument("--since", default="2025-01-01", help="with --history: earliest capture date (YYYY-MM-DD)")
    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    sources = load_sources(args.seeds)
    if args.only:
        if unknown := set(args.only) - {s.id for s in sources}:
            parser.error(f"unknown source ids: {sorted(unknown)}")
        sources = [s for s in sources if s.id in args.only]

    started = datetime.now(UTC).replace(microsecond=0).isoformat()
    fetcher, corpus = Fetcher(args.delay), Corpus(args.out)
    progress = Progress()
    mode = f"history since {args.since}" if args.history else "crawl"
    progress.log(f"{mode}: {len(sources)} source(s), delay {args.delay} s per host, corpus {args.out}")

    def finish(report: SourceReport) -> None:
        print_report(report, progress.write)
        progress.source_done(documents=report.documents, new=report.new, failures=len(report.failures))

    reports: list[SourceReport] = []
    progress.start(sum(1 for s in sources if not args.history or s.doc_type in HISTORY_DOC_TYPES))
    try:
        if args.history:
            def after_source(report: SourceReport) -> None:
                finish(report)
                corpus.save_manifest()  # a long run keeps what it has found

            reports = crawl_history(corpus, sources, fetcher, args.since, started, on_source=after_source,
                                    log=progress.log, track=progress.track)
        else:
            for number, source in enumerate(sources, start=1):
                progress.log(f"[{number}/{len(sources)}] {source.id}: {source.url or 'hand-saved files'}")
                reports.append(crawl_source(source, fetcher, corpus, started, log=progress.log, track=progress.track))
                finish(reports[-1])
        corpus.save_manifest()
        run_path = write_run_report(args.out, reports, started)
    finally:
        progress.close()
    print(summary_line(reports, progress.elapsed()))
    print(f"\nmanifest: {corpus.manifest_path} ({len(corpus.records)} records); run report: {run_path}")
    return 0 if all(r.status in ("ok", "empty") for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
