"""The history crawl: add the versions of every stored document that the Wayback Machine captured."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from cost_audit.ingest.corpus import Corpus, mark_archived
from cost_audit.ingest.fetch import Fetcher, FetchError
from cost_audit.ingest.links import discover_links, url_name
from cost_audit.ingest.models import Origin, Source
from cost_audit.ingest.progress import Log, Track, no_log, no_track
from cost_audit.ingest.report import SourceReport

HISTORY_DOC_TYPES = {"interchange", "scheme_fee", "regulation"}  # rulebooks and surveys hold no rates and are huge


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
            self._document(source, report, url, record, f"{source.id} [{number}/{len(items)}] {url_name(url)}")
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
    crawl = _HistoryCrawl(corpus, fetcher, since, now, log or no_log, track or no_track)
    reports = []
    for source in sources:
        if source.doc_type not in HISTORY_DOC_TYPES:
            crawl.log(f"{source.id}: skipped ({source.doc_type} documents hold no rates)")
            continue
        reports.append(crawl.source(source))
        if on_source:
            on_source(reports[-1])
    return reports
