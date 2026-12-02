from __future__ import annotations

from helpers import seed, unit

from cost_audit.index.search import Filters, search


def _sources(hits) -> list[str]:
    return [h.source_id for h in hits]


def test_search_fuses_keyword_and_vector_rankings(pg):
    seed(pg, "a", text="Interchange fees apply", vector=unit(0), doc={"source_id": "a"})
    seed(pg, "b", text="Unrelated words", vector=unit(1), doc={"source_id": "b"})
    seed(pg, "c", text="Nothing here", vector=unit(2), doc={"source_id": "c"})
    hits = search(pg, "interchange", unit(1), Filters(), k=3)
    assert set(_sources(hits[:2])) == {"a", "b"}
    by_source = {h.source_id: h for h in hits}
    assert by_source["a"].bm25_rank == 1 and by_source["b"].bm25_rank is None
    assert by_source["b"].vector_rank == 1
    assert hits[0].score >= hits[1].score >= hits[2].score


def test_search_returns_at_most_k(pg):
    for i in range(4):
        seed(pg, f"d{i}", text="interchange", vector=unit(i), doc={"source_id": f"s{i}", "sha256": str(i)})
    assert len(search(pg, "interchange", unit(0), Filters(), k=2)) == 2


def test_country_filter_keeps_multi_country_documents(pg):
    seed(pg, "fi", text="interchange", vector=unit(0), doc={"source_id": "fi", "country_hint": ["FI"]})
    seed(pg, "se", text="interchange", vector=unit(1), doc={"source_id": "se", "country_hint": ["SE"]})
    seed(pg, "eea", text="interchange", vector=unit(2), doc={"source_id": "eea", "country_hint": []})
    hits = search(pg, "interchange", unit(0), Filters(country="FI"), k=5)
    assert set(_sources(hits)) == {"fi", "eea"}


def test_scheme_filter_is_exact(pg):
    seed(pg, "v", text="interchange", vector=unit(0), doc={"source_id": "v", "scheme": "visa"})
    seed(pg, "m", text="interchange", vector=unit(1), doc={"source_id": "m", "scheme": "multi"})
    assert _sources(search(pg, "interchange", unit(0), Filters(schemes=("visa",)))) == ["v"]
    assert set(_sources(search(pg, "interchange", unit(0), Filters(schemes=("visa", "multi"))))) == {"v", "m"}


def test_document_filters_combine(pg):
    seed(pg, "r", text="interchange", vector=unit(0),
         doc={"source_id": "r", "doc_type": "regulation", "family_key": "multi:r:other:-", "title": "UK PSR review"})
    seed(pg, "t", text="interchange", vector=unit(1),
         doc={"source_id": "t", "doc_type": "interchange", "family_key": "visa:t:domestic:FI", "title": "Finland table"})
    assert _sources(search(pg, "interchange", unit(0), Filters(doc_types=("interchange",)))) == ["t"]
    assert _sources(search(pg, "interchange", unit(0), Filters(source_ids=("r",)))) == ["r"]
    assert _sources(search(pg, "interchange", unit(0), Filters(family_keys=("visa:t:domestic:FI",)))) == ["t"]
    assert _sources(search(pg, "interchange", unit(0), Filters(title_like=("%psr%",)))) == ["r"]


def test_confidential_documents_excluded_by_default(pg):
    seed(pg, "x", text="interchange", vector=unit(0), doc={"source_id": "x", "confidential": True})
    assert search(pg, "interchange", unit(0), Filters()) == []
    assert _sources(search(pg, "interchange", unit(0), Filters(include_confidential=True))) == ["x"]


def test_citation_url_has_page_fragment_for_pdf_only(pg):
    seed(pg, "p", text="interchange", vector=unit(0), page_start=2, doc={"source_id": "p"})
    seed(pg, "h", text="interchange", vector=unit(1), page_start=None,
         doc={"source_id": "h", "content_type": "html", "url": "https://example.org/page"})
    hits = {h.source_id: h for h in search(pg, "interchange", unit(0), Filters())}
    assert hits["p"].citation_url == "https://example.org/fi.pdf#page=2"
    assert hits["h"].citation_url == "https://example.org/page"


def test_hit_carries_validity_and_document_fields(pg):
    from datetime import date

    seed(pg, "v", text="interchange", vector=unit(0), valid_from=date(2024, 4, 1), valid_from_basis="table",
         doc={"source_id": "v", "family_key": "visa:v:domestic:FI"})
    hit = search(pg, "interchange", unit(0), Filters())[0]
    assert (hit.valid_from, hit.valid_from_basis, hit.family_key) == (date(2024, 4, 1), "table", "visa:v:domestic:FI")
    assert (hit.country_hint, hit.scheme, hit.doc_type, hit.confidential) == (["FI"], "visa", "interchange", False)


def test_query_without_terms_still_returns_vector_hits(pg):
    seed(pg, "a", text="interchange", vector=unit(0), doc={"source_id": "a"})
    hits = search(pg, "%% !!", unit(0), Filters())
    assert _sources(hits) == ["a"] and hits[0].bm25_rank is None


def test_countries_filter_requires_a_tagged_document(pg):
    seed(pg, "fi", text="interchange", vector=unit(0), doc={"source_id": "fi", "country_hint": ["FI"]})
    seed(pg, "dk", text="interchange", vector=unit(1), doc={"source_id": "dk", "country_hint": ["DK", "FO", "GL"]})
    seed(pg, "eea", text="interchange", vector=unit(2), doc={"source_id": "eea", "country_hint": []})
    assert _sources(search(pg, "interchange", unit(0), Filters(countries=("FI",)))) == ["fi"]
    assert _sources(search(pg, "interchange", unit(0), Filters(countries=("FO",)))) == ["dk"]
