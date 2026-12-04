from __future__ import annotations

import httpx
import pytest
from helpers import pdf_bytes

from cost_audit.ingest.convert import card_type_hint, country_hint, effective_date_hint
from cost_audit.ingest.corpus import Corpus
from cost_audit.ingest.crawl import crawl_source
from cost_audit.ingest.fetch import Fetcher
from cost_audit.ingest.models import Source, load_sources
from cost_audit.ingest.report import SourceReport, summary_line

HOST = "https://www.visa.example"
LISTING = f"{HOST}/fees.html"
FI, SE = f"{HOST}/fees/finland.pdf", f"{HOST}/fees/sweden.pdf"
NOW = "2026-12-01T00:00:00+00:00"
PAGE = (
    '<html><body><h2>Domestic</h2><a href="/fees/finland.pdf">Finland fees</a>'
    '<a href="/fees/sweden.pdf">Sweden fees</a><a href="/about.html">About</a></body></html>'
)
SEED = {"id": "visa-x", "publisher": "Visa", "scheme": "visa", "region": "Europe", "countries": [], "doc_type": "interchange"}


class Site:
    """A fake publisher site: path -> (status, body, content type)."""

    def __init__(self, pages: dict[str, tuple[int, bytes, str]], robots: tuple[int, str] = (404, "")) -> None:
        self.pages, self.robots = pages, robots

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(self.robots[0], text=self.robots[1])
        status, body, content_type = self.pages.get(request.url.path, (404, b"", "text/html"))
        return httpx.Response(status, content=body, headers={"content-type": content_type})


def _fetcher(site: Site) -> Fetcher:
    fetcher = Fetcher(0)
    fetcher.client = httpx.Client(transport=httpx.MockTransport(site), follow_redirects=True)
    return fetcher


def _html(body: str = PAGE) -> tuple[int, bytes, str]:
    return 200, body.encode(), "text/html"


def _pdf(text: str = "Valid From: 01-Apr-24 table") -> tuple[int, bytes, str]:
    return 200, pdf_bytes(text), "application/pdf"


def _crawl(tmp_path, site: Site, **fields):
    source = Source(**{**SEED, **fields})
    corpus = Corpus(tmp_path / "corpus")
    return crawl_source(source, _fetcher(site), corpus, NOW), corpus


def test_a_seed_pdf_is_stored_with_the_seed_metadata(tmp_path):
    report, corpus = _crawl(tmp_path, Site({"/fees/finland.pdf": _pdf()}), url=FI, countries=["FI"], title="Finland table")
    [record] = corpus.records.values()
    assert (report.status, report.documents, report.new, report.failures) == ("ok", 1, 1, [])
    assert (record["via"], record["title"], record["country_hint"], record["doc_type"]) == (
        "live", "Finland table", ["FI"], "interchange")
    assert record["effective_date_hint"] == "2024-04-01"
    assert (tmp_path / "corpus" / record["raw_path"]).exists() and (tmp_path / "corpus" / record["text_path"]).exists()


def test_a_listing_page_is_followed_and_each_pdf_is_labelled_by_its_heading_and_link_text(tmp_path):
    site = Site({"/fees.html": _html(), "/fees/finland.pdf": _pdf("finland"), "/fees/sweden.pdf": _pdf("sweden")})
    report, corpus = _crawl(tmp_path, site, url=LISTING, follow=r"\.pdf$")
    assert (report.status, report.documents, report.new) == ("ok", 2, 2)
    by_url = {r["url"]: r for r in corpus.records.values()}
    assert set(by_url) == {FI, SE}
    assert by_url[FI]["link_text"] == "Domestic: Finland fees"
    assert (by_url[FI]["discovered_from"], by_url[FI]["country_hint"]) == (LISTING, ["FI"])


def test_save_page_also_stores_the_listing_itself(tmp_path):
    site = Site({"/fees.html": _html()})
    report, corpus = _crawl(tmp_path, site, url=LISTING, save_page=True, title="Fees overview")
    [record] = corpus.records.values()
    assert (report.status, record["content_type"], record["title"]) == ("ok", "html", "Fees overview")


def test_a_link_that_is_not_a_pdf_fails_that_document_and_the_rest_are_kept(tmp_path):
    site = Site({"/fees.html": _html(), "/fees/finland.pdf": _html("<html><body>moved</body></html>"),
                 "/fees/sweden.pdf": _pdf()})
    report, _ = _crawl(tmp_path, site, url=LISTING, follow=r"\.pdf$")
    assert (report.status, report.documents) == ("partial", 1)
    assert [(f["url"], f["status"]) for f in report.failures] == [(FI, "unexpected_content")]


def test_a_listing_with_no_matching_link_is_reported(tmp_path):
    report, _ = _crawl(tmp_path, Site({"/fees.html": _html("<html><body><a href='/a.html'>a</a></body></html>")}),
                       url=LISTING, follow=r"\.pdf$")
    assert (report.status, report.documents) == ("failed", 0)
    assert [(f["url"], f["status"], f["detail"]) for f in report.failures] == [(LISTING, "no_links_matched", r"\.pdf$")]


def test_a_listing_that_is_not_html_fails_the_source(tmp_path):
    report, _ = _crawl(tmp_path, Site({"/fees.html": _pdf()}), url=LISTING, follow=r"\.pdf$")
    assert [f["status"] for f in report.failures] == ["unexpected_content"] and report.status == "failed"


def test_a_missing_seed_pdf_is_a_failed_source(tmp_path):
    report, corpus = _crawl(tmp_path, Site({}), url=FI)
    assert (report.status, [f["status"] for f in report.failures], corpus.records) == ("failed", ["http_404"], {})


def test_hand_saved_files_are_ingested_for_a_manual_source_and_an_empty_one_is_empty(tmp_path):
    empty, _ = _crawl(tmp_path, Site({}), via="manual")
    assert (empty.status, empty.documents) == ("empty", 0)
    inbox = tmp_path / "corpus" / "inbox" / "visa-x"
    inbox.mkdir(parents=True)
    (inbox / "Finland table.pdf").write_bytes(pdf_bytes("Valid From: 01-Apr-24 table"))
    (inbox / "notes.txt").write_text("not a document")
    report, corpus = _crawl(tmp_path, Site({}), via="manual", countries=["FI"])
    [record] = corpus.records.values()
    assert (report.status, report.documents, report.new) == ("ok", 1, 1)
    assert (record["via"], record["title"], record["url"]) == ("manual", "Finland table", "inbox:visa-x/Finland table.pdf")


@pytest.mark.parametrize(("robots", "failure"), [
    ((200, "User-agent: *\nDisallow: /fees/"), "robots_disallowed"),
    ((403, ""), "robots_unreadable"),
    ((500, ""), "robots_unreadable"),
    ((404, ""), None),
    ((200, "User-agent: *\nDisallow: /private/"), None),
])
def test_robots_txt_decides_whether_a_url_may_be_fetched(tmp_path, monkeypatch, robots, failure):
    monkeypatch.setattr("time.sleep", lambda seconds: None)  # a 5xx is retried with a pause
    report, _ = _crawl(tmp_path, Site({"/fees/finland.pdf": _pdf()}, robots=robots), url=FI)
    assert [f["status"] for f in report.failures] == ([failure] if failure else [])


def test_a_repeated_crawl_of_unchanged_content_stores_nothing_new(tmp_path):
    site = Site({"/fees/finland.pdf": _pdf()})
    first, corpus = _crawl(tmp_path, site, url=FI)
    again = crawl_source(Source(**{**SEED, "url": FI}), _fetcher(site), corpus, "2026-12-02T00:00:00+00:00")
    assert (first.new, again.new, len(corpus.records)) == (1, 0, 1)


def test_the_seed_file_rejects_a_duplicate_id_a_missing_url_and_a_bad_pattern(tmp_path):
    def seeds(*entries: str) -> object:
        path = tmp_path / "seeds.yaml"
        path.write_text("sources:\n" + "".join(entries))
        return path

    head = "  - {id: a, publisher: P, scheme: visa, region: R, countries: [], doc_type: interchange%s}\n"
    with pytest.raises(SystemExit, match="duplicate source ids"):
        load_sources(seeds(head % ", url: u", head % ", url: u"))
    with pytest.raises(SystemExit, match="url is required"):
        load_sources(seeds(head % ""))
    with pytest.raises(SystemExit, match="via must be"):
        load_sources(seeds(head % ", url: u, via: ftp"))
    assert [s.id for s in load_sources(seeds(head % ", via: manual"))] == ["a"]


def test_the_date_hint_is_the_latest_date_after_a_validity_keyword():
    text = "Valid From 09-Apr-20\n\n| Product | Fee |\nUpdated, effective 1 October 2025\n"
    assert effective_date_hint(text) == ("2025-10-01", "latest date after 'effective'")
    assert effective_date_hint("Interchange fees 12 March 2024") == ("2024-03-12", "first date in document")
    assert effective_date_hint("no dates here") == (None, None)


def test_country_hints_read_the_link_text_first_and_ignore_short_aliases_in_file_names():
    assert country_hint("Finland domestic fees", "x.pdf") == ["FI"]
    assert country_hint("", "uk-finland-fees.pdf") == ["FI"]
    assert country_hint("UK and Sweden", "x.pdf") == ["GB", "SE"]
    assert country_hint("fees", "table.pdf") == []


def test_card_type_hints_come_from_the_link_text_and_file_name():
    assert card_type_hint("Consumer debit and credit", "x.pdf") == ["credit", "debit"]
    assert card_type_hint("fees", "corporate-prepaid.pdf") == ["prepaid", "commercial"]


def test_every_document_of_a_followed_listing_is_logged_and_tracked(tmp_path):
    site = Site({"/fees.html": _html(), "/fees/finland.pdf": _pdf("finland"),
                 "/fees/sweden.pdf": _html("<html><body>moved</body></html>")})
    messages: list[str] = []
    tracked: list[tuple[str, int]] = []

    def track(items, description):
        tracked.append((description, len(items)))
        return items

    source = Source(**{**SEED, "url": LISTING, "follow": r"\.pdf$"})
    crawl_source(source, _fetcher(site), Corpus(tmp_path / "corpus"), NOW, log=messages.append, track=track)
    assert [t for t in tracked if t[1]] == [("visa-x", 2)]
    assert "visa-x: 2 link(s) on the listing page" in messages
    assert "visa-x [1/2] finland.pdf: new" in messages
    assert any(m.startswith("visa-x [2/2] sweden.pdf: failed unexpected_content") for m in messages)


def test_a_document_already_in_the_corpus_is_logged_as_already_stored(tmp_path):
    site = Site({"/fees/finland.pdf": _pdf()})
    source, corpus = Source(**{**SEED, "url": FI}), Corpus(tmp_path / "corpus")
    first: list[str] = []
    second: list[str] = []
    crawl_source(source, _fetcher(site), corpus, NOW, log=first.append)
    crawl_source(source, _fetcher(site), corpus, NOW, log=second.append)
    assert "visa-x: finland.pdf: new" in first
    assert "visa-x: finland.pdf: already stored" in second


def test_a_failed_seed_and_a_hand_saved_file_are_logged(tmp_path):
    messages: list[str] = []
    corpus = Corpus(tmp_path / "corpus")
    crawl_source(Source(**{**SEED, "url": FI}), _fetcher(Site({})), corpus, NOW, log=messages.append)
    assert any(m.startswith("visa-x: failed http_404") for m in messages)
    inbox = tmp_path / "corpus" / "inbox" / "visa-x"
    inbox.mkdir(parents=True)
    (inbox / "Finland table.pdf").write_bytes(pdf_bytes("Valid From: 01-Apr-24 table"))
    messages.clear()
    crawl_source(Source(**{**SEED, "via": "manual"}), _fetcher(Site({})), corpus, NOW, log=messages.append)
    assert "visa-x: Finland table.pdf: new" in messages


def test_the_summary_counts_sources_documents_and_failures():
    failure = {"url": "u", "status": "http_404", "detail": ""}
    reports = [SourceReport("a", documents=3, new=3), SourceReport("b", "partial", 2, 0, [failure]),
               SourceReport("c", "failed", 0, 0, [failure, failure])]
    assert summary_line(reports, 3725) == (
        "done in 1h 02m 05s: 3 source(s) (ok 1, partial 1, failed 1), 5 document(s), 3 new, 3 failure(s)")
    assert summary_line([], 42) == "done in 42s: 0 source(s), 0 document(s), 0 new, 0 failure(s)"
