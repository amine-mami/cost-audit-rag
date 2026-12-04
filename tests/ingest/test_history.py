from __future__ import annotations

import base64
import hashlib

import httpx
from helpers import pdf_bytes

from cost_audit.ingest.corpus import Corpus
from cost_audit.ingest.fetch import Fetched, Fetcher
from cost_audit.ingest.history import crawl_history
from cost_audit.ingest.models import Origin, Source

URL = "https://www.visa.example/fees/fi.pdf"
SEED = "https://www.visa.example/fees.html"
CDX = "https://web.archive.org/cdx/search/cdx"


V1, V2 = pdf_bytes("Valid From: 01-Apr-24 old table"), pdf_bytes("Valid From: 01-Nov-26 new table")
SOURCE = Source(id="visa-x", publisher="Visa", scheme="visa", region="Europe", countries=["FI"], doc_type="interchange",
                url=SEED, follow=r"\.pdf$")


def _digest(body: bytes) -> str:
    """What the CDX API reports as `digest`: base32 SHA-1 of the payload."""
    return base64.b32encode(hashlib.sha1(body).digest()).decode()


class Archive:
    """A fake web.archive.org: CDX listings (first capture of each run of identical content, with its digest)
    and snapshot bodies by timestamp."""

    def __init__(self, listing: dict[str, list[str]], bodies: dict, failing: tuple = ()) -> None:
        self.listing, self.bodies, self.failing = listing, bodies, failing
        self.cdx_params: list[dict[str, str]] = []
        self.requests: list[str] = []

    def _body(self, stamp: str, url: str) -> bytes:
        return self.bodies.get((stamp, url), self.bodies.get(stamp, b""))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        if request.url.path.endswith("robots.txt"):
            return httpx.Response(404)
        if request.url.path == "/cdx/search/cdx":
            params = dict(request.url.params)
            self.cdx_params.append(params)
            lines = [f"{stamp} {_digest(self._body(stamp, params['url']))}" for stamp in self.listing.get(params["url"], [])]
            return httpx.Response(200, text="\n".join(lines))
        stamp, _, original = request.url.path.split("/web/")[1].partition("id_/")
        original = original.replace("https:/", "https://").replace("https:///", "https://")
        if stamp in self.failing or (stamp, original) in self.failing:
            return httpx.Response(404)
        body = self._body(stamp, original)
        kind = "application/pdf" if body.startswith(b"%PDF") else "text/html"
        return httpx.Response(200, content=body, headers={"content-type": kind})


def _fetcher(archive: Archive) -> Fetcher:
    fetcher = Fetcher(0)
    fetcher.client = httpx.Client(transport=httpx.MockTransport(archive), follow_redirects=True)
    return fetcher


def _corpus(tmp_path, *, existing: bytes | None = V2) -> Corpus:
    corpus = Corpus(tmp_path / "corpus")
    if existing:
        corpus.store(
            SOURCE, Fetched(URL, URL, existing, "application/pdf", None, None), Origin("live", SEED, "Finland fees"), "2026-11-22T00:00:00+00:00"
        )
    return corpus


def test_versions_query_asks_for_the_whole_history_with_digests():
    archive = Archive({URL: ["20250601000000"]}, {"20250601000000": V1})
    runs = _fetcher(archive).versions(URL, "2025-01-01")
    assert runs == [("20250601000000", _digest(V1))]
    assert archive.cdx_params == [{"url": URL, "fl": "timestamp,digest", "filter": "statuscode:200", "collapse": "digest"}]


def test_versions_keep_the_run_in_force_at_since_and_every_later_one():
    stamps = ["20220101000000", "20230101000000", "20250201000000", "20260301000000"]
    archive = Archive({URL: stamps}, {s: pdf_bytes(s) for s in stamps})
    runs = _fetcher(archive).versions(URL, "2025-01-01")
    assert [stamp for stamp, _ in runs] == ["20230101000000", "20250201000000", "20260301000000"]


def test_versions_of_a_document_unchanged_since_before_since_is_its_single_run():
    archive = Archive({URL: ["20190101000000", "20200101000000"]}, {"20190101000000": V1, "20200101000000": V2})
    assert [stamp for stamp, _ in _fetcher(archive).versions(URL, "2025-01-01")] == ["20200101000000"]


def test_history_stores_each_distinct_version_once(tmp_path):
    archive = Archive({URL: ["20250201000000", "20260301000000"]}, {"20250201000000": V1, "20260301000000": V2})
    corpus = _corpus(tmp_path)
    [report] = crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "2026-12-01T00:00:00+00:00")
    assert (report.documents, report.new, report.failures) == (2, 1, [])
    assert len(corpus.records) == 2
    older = next(r for r in corpus.records.values() if r["wayback_snapshot"] == "20250201000000")
    assert (older["via"], older["link_text"], older["discovered_from"], older["title"]) == (
        "wayback", "Finland fees", SEED, "Finland fees")
    assert older["effective_date_hint"] == "2024-04-01"
    assert older["archived_since"] == "20250201000000"
    [again] = crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "2026-12-02T00:00:00+00:00")
    assert (again.new, len(corpus.records)) == (0, 2)


def test_history_dates_a_stored_record_by_its_first_capture_without_touching_the_rest(tmp_path):
    archive = Archive({URL: ["20250614000000"]}, {"20250614000000": V2})
    corpus = _corpus(tmp_path)  # stored by a normal crawl: via live, no snapshot
    [report] = crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "2026-12-01T00:00:00+00:00")
    [record] = corpus.records.values()
    assert (record["via"], record["wayback_snapshot"], record["last_seen_at"]) == ("live", None, "2026-11-22T00:00:00+00:00")
    assert record["archived_since"] == "20250614000000"  # first archive capture of these exact bytes
    assert (report.documents, report.new) == (1, 0)
    assert not any("/web/" in request for request in archive.requests), "a version it can match by digest is not fetched"


def test_an_old_release_is_dated_by_its_first_capture_not_by_since(tmp_path):
    successor, old = pdf_bytes("successor"), pdf_bytes("old release")
    archive = Archive(
        {SEED: ["20250614000000"], URL: ["20250614000000"], OLD_URL: ["20220601000000"]},
        {("20250614000000", SEED): _listing((URL, "Finland 2025"), (OLD_URL, "Finland 2022")),
         ("20250614000000", URL): successor, ("20220601000000", OLD_URL): old},
    )
    corpus = _corpus(tmp_path, existing=successor)
    crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "t")
    by_url = {r["url"]: r for r in corpus.records.values()}
    assert by_url[URL]["archived_since"] == "20250614000000"
    assert by_url[OLD_URL]["archived_since"] == "20220601000000"  # not 2025: it was online long before


def test_a_later_normal_crawl_does_not_move_archived_since(tmp_path):
    corpus = _corpus(tmp_path)
    [record] = corpus.records.values()
    record["archived_since"] = "20250614000000"
    corpus.store(
        SOURCE, Fetched(URL, URL, V2, "application/pdf", None, "20261120000000"), Origin("wayback", SEED, "Finland fees"), "2026-12-01T00:00:00+00:00"
    )
    assert record["wayback_snapshot"] == "20261120000000" and record["archived_since"] == "20250614000000"


def test_history_reports_not_archived_without_raising(tmp_path):
    corpus = _corpus(tmp_path)
    [report] = crawl_history(corpus, [SOURCE], _fetcher(Archive({}, {})), "2025-01-01", "2026-12-01T00:00:00+00:00")
    assert report.failures[0]["status"] == "not_archived" and report.failures[0]["url"] == URL


def test_history_reports_a_failed_snapshot_and_keeps_going(tmp_path):
    archive = Archive({URL: ["20250201000000", "20250601000000"]}, {"20250601000000": V1}, failing=("20250201000000",))
    corpus = _corpus(tmp_path)
    [report] = crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "2026-12-01T00:00:00+00:00")
    assert [f["status"] for f in report.failures] == ["http_404"]
    assert report.new == 1


def test_history_ignores_inbox_documents_and_other_sources(tmp_path):
    corpus = _corpus(tmp_path)
    corpus.store(
        SOURCE, Fetched("inbox:visa-x/saved.pdf", "x", V1, "application/pdf", None, None), Origin("manual", None, "saved"), "t"
    )
    other = Source(id="other", publisher="O", scheme="visa", region="X", countries=[], doc_type="interchange", url=SEED)
    corpus.store(
        other, Fetched("https://other.example/a.pdf", "x", V1, "application/pdf", None, None), Origin("live", None, "other"), "t"
    )
    archive = Archive({URL: ["20260301000000"]}, {"20260301000000": V2})
    crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "t")
    assert {p["url"] for p in archive.cdx_params} == {SEED, URL}  # the listing page and the stored document only


def test_history_rejects_a_snapshot_of_another_kind(tmp_path):
    archive = Archive({URL: ["20250201000000"]}, {"20250201000000": b"<html>not a pdf</html>"})
    corpus = _corpus(tmp_path)
    [report] = crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "t")
    assert [f["status"] for f in report.failures] == ["unexpected_content"] and report.new == 0


OLD_URL = "https://www.visa.example/fees/fi-apr24.pdf"


def _listing(*links: tuple[str, str]) -> bytes:
    anchors = "".join(f'<a href="{url}">{label}</a>' for url, label in links)
    return f"<html><body>{anchors}</body></html>".encode()


def test_history_finds_renamed_older_files_through_old_listing_pages(tmp_path):
    archive = Archive(
        {SEED: ["20250201000000", "20260301000000"], OLD_URL: ["20250205000000"], URL: ["20260301000000"]},
        {("20250201000000", SEED): _listing((OLD_URL, "Finland April 2024")),
         ("20260301000000", SEED): _listing((URL, "Finland fees")),
         ("20250205000000", OLD_URL): V1, ("20260301000000", URL): V2},
    )
    corpus = _corpus(tmp_path)
    [report] = crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "2026-12-01T00:00:00+00:00")
    assert report.failures == [] and report.new == 1
    old = next(r for r in corpus.records.values() if r["url"] == OLD_URL)
    assert (old["via"], old["link_text"], old["discovered_from"], old["wayback_snapshot"]) == (
        "wayback", "Finland April 2024", SEED, "20250205000000")
    assert old["title"] == "Finland April 2024" and old["effective_date_hint"] == "2024-04-01"
    [again] = crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "2026-12-02T00:00:00+00:00")
    assert again.new == 0


def test_history_skips_listing_pages_of_sources_without_a_follow_pattern(tmp_path):
    single = Source(id="visa-x", publisher="Visa", scheme="visa", region="Europe", countries=["FI"],
                    doc_type="interchange", url=SEED)
    archive = Archive({URL: ["20260301000000"]}, {"20260301000000": V2})
    crawl_history(_corpus(tmp_path), [single], _fetcher(archive), "2025-01-01", "t")
    assert [p["url"] for p in archive.cdx_params] == [URL]


def test_history_reports_a_failed_listing_snapshot_and_keeps_going(tmp_path):
    archive = Archive(
        {SEED: ["20250201000000", "20250301000000"], OLD_URL: ["20250305000000"], URL: ["20260301000000"]},
        {("20250301000000", SEED): _listing((OLD_URL, "Finland April 2024")), ("20250305000000", OLD_URL): V1,
         ("20260301000000", URL): V2},
        failing=(("20250201000000", SEED),),
    )
    [report] = crawl_history(_corpus(tmp_path), [SOURCE], _fetcher(archive), "2025-01-01", "t")
    assert [f["status"] for f in report.failures] == ["http_404"] and report.new == 1


def test_history_skips_rulebooks_and_surveys(tmp_path):
    corpus = _corpus(tmp_path)
    rules = Source(id="rules", publisher="V", scheme="visa", region="global", countries=[], doc_type="rulebook", url=URL)
    survey = Source(id="survey", publisher="K", scheme="multi", region="global", countries=[], doc_type="survey", url=URL)
    corpus.store(
        rules, Fetched("https://rules.example/r.pdf", "x", V1, "application/pdf", None, None), Origin("live", None, "rules"), "t"
    )
    archive = Archive({URL: ["20260301000000"]}, {"20260301000000": V2})
    reports = crawl_history(corpus, [rules, survey, SOURCE], _fetcher(archive), "2025-01-01", "t")
    assert [r.id for r in reports] == ["visa-x"]
    assert {p["url"] for p in archive.cdx_params} == {SEED, URL}


def test_save_manifest_can_be_reloaded(tmp_path):
    corpus = _corpus(tmp_path)
    corpus.save_manifest()
    assert Corpus(tmp_path / "corpus").records.keys() == corpus.records.keys()


def test_history_logs_what_it_is_doing(tmp_path):
    archive = Archive(
        {SEED: ["20250201000000", "20260301000000"], OLD_URL: ["20250205000000"], URL: ["20260301000000"]},
        {("20250201000000", SEED): _listing((OLD_URL, "Finland April 2024")),
         ("20260301000000", SEED): _listing((URL, "Finland fees")),
         ("20250205000000", OLD_URL): V1, ("20260301000000", URL): V2},
    )
    messages: list[str] = []
    crawl_history(_corpus(tmp_path), [SOURCE], _fetcher(archive), "2025-01-01", "t", log=messages.append)
    text = "\n".join(messages)
    assert "visa-x: 1 stored document URL(s)" in text
    assert "visa-x: reading 2 captures of the listing page" in text
    assert "listing capture 1/2 20250201000000: 1 link(s), 1 not seen before" in text
    assert "listing capture 2/2 20260301000000: 1 link(s), 0 not seen before" in text
    assert "visa-x: checking 2 document URL(s) (1 only in old listings)" in text
    assert "[1/2] fi.pdf: 1 capture(s)" in text and "[2/2] fi-apr24.pdf: 1 capture(s)" in text
    assert "20250205000000 pdf" in text and ": already stored" in text and ": new" in text


def test_history_logs_failures(tmp_path):
    messages: list[str] = []
    crawl_history(_corpus(tmp_path), [SOURCE], _fetcher(Archive({}, {})), "2025-01-01", "t", log=messages.append)
    assert any("failed not_archived" in m for m in messages)


def test_an_unreadable_snapshot_is_reported_leaves_no_file_and_does_not_stop_the_run(tmp_path):
    broken = b"%PDF-1.4 this is not a pdf"
    archive = Archive({URL: ["20250201000000", "20250601000000"]}, {"20250201000000": broken, "20250601000000": V1})
    corpus = _corpus(tmp_path)
    [report] = crawl_history(corpus, [SOURCE], _fetcher(archive), "2025-01-01", "t")
    assert [f["status"] for f in report.failures] == ["convert_failed"] and report.new == 1
    assert all(path.read_bytes() != broken for path in (tmp_path / "corpus" / "raw").rglob("*") if path.is_file())


def test_history_tracks_the_listing_captures_and_the_documents(tmp_path):
    archive = Archive(
        {SEED: ["20250201000000", "20260301000000"], OLD_URL: ["20250205000000"], URL: ["20260301000000"]},
        {("20250201000000", SEED): _listing((OLD_URL, "Finland April 2024")),
         ("20260301000000", SEED): _listing((URL, "Finland fees")),
         ("20250205000000", OLD_URL): V1, ("20260301000000", URL): V2},
    )
    tracked: list[tuple[str, int]] = []

    def track(items, description):
        tracked.append((description, len(items)))
        return items

    crawl_history(_corpus(tmp_path), [SOURCE], _fetcher(archive), "2025-01-01", "t", track=track)
    assert tracked == [("visa-x captures", 2), ("visa-x", 2)]
