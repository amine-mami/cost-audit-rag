"""Collect the publications listed in sources/seeds.yaml into a versioned corpus (see corpus.py for the layout).

    corpus/inbox/<source>/                   files saved by hand; ingested on every run
    corpus/runs/<UTC timestamp>.json         outcome of each source in a run

    uv run python -m cost_audit.ingest.crawl --history --since 2025-01-01    # add older versions from the Wayback Machine

Every step prints a timestamped line; on a terminal, progress bars follow the sources and the documents of the current one.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from cost_audit.ingest.corpus import Corpus
from cost_audit.ingest.fetch import Fetched, Fetcher, FetchError
from cost_audit.ingest.history import HISTORY_DOC_TYPES, crawl_history
from cost_audit.ingest.links import discover_links, url_name
from cost_audit.ingest.models import Origin, Source, load_sources
from cost_audit.ingest.progress import Log, Progress, Track, no_log, no_track
from cost_audit.ingest.report import (
    SourceReport,
    print_report,
    summary_line,
    write_run_report,
)

INBOX_SUFFIXES = {".pdf", ".html", ".htm"}

Store = Callable[[Fetched, Origin], int]  # returns 1 when the document is new to the corpus


def _outcome(new: int) -> str:
    return "new" if new else "already stored"


def _failed(error: FetchError) -> str:
    return f"failed {error.status} {error.detail}".rstrip()


def crawl_source(
    source: Source, fetcher: Fetcher, corpus: Corpus, now: str, log: Log = no_log, track: Track = no_track,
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
        log(f"{source.id}: {url_name(source.url)}: {_outcome(new)}")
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
        label = f"{source.id} [{number}/{len(links)}] {url_name(url)}"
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
