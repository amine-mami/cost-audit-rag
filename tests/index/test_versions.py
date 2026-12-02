from __future__ import annotations

from datetime import date, datetime

import pytest
from helpers import hit

from cost_audit.index.versions import (
    Override,
    assign_valid_from,
    extract_valid_from,
    family_key,
    load_overrides,
    select_in_force,
)

TABLE = "\n| Product | Fee |\n|---|---|\n| Credit | 0,30% |\n"


@pytest.mark.parametrize("text,expected", [
    ("Valid From: 01-Nov-26 \n" + TABLE, date(2026, 11, 1)),
    ("Valid from 24 January 2026" + TABLE, date(2026, 1, 24)),
    ("Valid from: \n\n23-Apr-22 \n\n# Consumer" + TABLE, date(2022, 4, 23)),
    ("Valid From:<br>13-Apr-20" + TABLE, date(2020, 4, 13)),
    ("Valid From:<br>**25-Jun-23**" + TABLE, date(2023, 6, 25)),
    ("Valid From: 01-Sept-26" + TABLE, date(2026, 9, 1)),
    ("Valid From: 1-May-19" + TABLE, date(2019, 5, 1)),
    ("Valid From: 14-OKT-11 / 14-Oct-2011" + TABLE, date(2011, 10, 14)),
    ("Valid From:<br>19/10/19" + TABLE, date(2019, 10, 19)),
    ("Valid From: 2026-03-02" + TABLE, date(2026, 3, 2)),
])
def test_extract_valid_from_formats(text, expected):
    assert extract_valid_from(text) == expected


def test_extract_valid_from_ignores_dates_not_labelled_valid_from():
    assert extract_valid_from("Rates effective 01-Jan-20" + TABLE) is None
    assert extract_valid_from("# Heading\n\nSome prose 01-Jan-20.") is None


def test_extract_valid_from_uses_the_last_label_before_the_first_table_row():
    text = "Valid From: 01-Apr-24\n\nnote\n\nValid From: 01-Nov-26" + TABLE + "\nValid From: 01-Jan-30\n"
    assert extract_valid_from(text) == date(2026, 11, 1)


def test_extract_valid_from_ignores_a_label_after_the_table_starts():
    assert extract_valid_from(TABLE + "\nValid From: 01-Jan-30\n") is None


def test_assign_valid_from_inherits_until_the_next_date():
    a, b = "Valid From: 01-Apr-24" + TABLE, "Valid From: 01-Nov-26" + TABLE
    assert assign_valid_from(["no date", a, "continuation", b, "tail"]) == [
        None, date(2024, 4, 1), date(2024, 4, 1), date(2026, 11, 1), date(2026, 11, 1)]


def test_assign_valid_from_applies_a_trailing_label_to_the_next_chunk():
    # The chunker packs a small "Valid From" line onto the end of the previous chunk
    # when the next heading arrives (Mastercard Belgium: consumer table, then the commercial table's date).
    consumer = "Valid From: 01-Apr-24" + TABLE + "\n(1) footnote\n\nValid From: 01-Nov-26 \n"
    commercial = "## Commercial Card Interchange Fees" + TABLE
    assert assign_valid_from([consumer, commercial, "more commercial rows"]) == [
        date(2024, 4, 1), date(2026, 11, 1), date(2026, 11, 1)]


def test_a_chunk_with_its_own_label_ignores_the_previous_trailing_label():
    previous = "Valid From: 01-Apr-24" + TABLE + "\nValid From: 01-Nov-26\n"
    own = "Valid From: 01-Jan-25" + TABLE
    assert assign_valid_from([previous, own]) == [date(2024, 4, 1), date(2025, 1, 1)]


@pytest.mark.parametrize("record,expected", [
    ({"scheme": "visa", "source_id": "visa-europe", "country_hint": ["FI"],
      "title": "Interchange fees by country: Finland Interchange Fees"}, "visa:visa-europe:domestic:FI"),
    ({"scheme": "mastercard", "source_id": "mastercard-europe", "country_hint": ["FI"],
      "title": "Finland intra-location POS interchange fees: Download Current Fees"},
     "mastercard:mastercard-europe:domestic:FI"),
    ({"scheme": "mastercard", "source_id": "mastercard-europe", "country_hint": [],
      "title": "Mastercard Intra-EEA Interchange Fees: Download pdf"}, "mastercard:mastercard-europe:intra_eea:-"),
    ({"scheme": "visa", "source_id": "visa-europe", "country_hint": [],
      "title": "Intra Visa Europe interchange fees - European Economic Area (EEA): Intra EEA interchange fees (PDF)"},
     "visa:visa-europe:intra_eea:-"),
    ({"scheme": "visa", "source_id": "visa-europe", "country_hint": [],
      "title": "Inter Visa Europe interchange fees - European Economic Area (EEA): Inter EEA interchange fees (PDF)"},
     "visa:visa-europe:inter_eea:-"),
    ({"scheme": "mastercard", "source_id": "mastercard-europe", "country_hint": [],
      "title": "EEA inbound interregional cross-border interchange fees: Download pdf"},
     "mastercard:mastercard-europe:inbound_interregional:-"),
    ({"scheme": "mastercard", "source_id": "mastercard-europe", "country_hint": [],
      "title": "Undertaking to the European Commission: Download pdf"}, "mastercard:mastercard-europe:undertaking:-"),
    ({"scheme": "visa", "source_id": "visa-europe", "country_hint": ["DK", "FO", "GL"],
      "title": "Interchange fees by country: Denmark, Greenland & Faroe Islands Interchange Fees"},
     "visa:visa-europe:domestic:DK+FO+GL"),
    ({"scheme": "multi", "source_id": "eu-ifr", "country_hint": [],
      "title": "Regulation (EU) 2015/751 on interchange fees"}, "multi:eu-ifr:other:-"),
])
def test_family_key(record, expected):
    assert family_key(record) == expected


def test_family_key_is_stable_across_renamed_files():
    base = {"scheme": "mastercard", "source_id": "mastercard-europe", "country_hint": [],
            "title": "Mastercard Intra-EEA Interchange Fees: Download pdf"}
    assert family_key({**base, "url": "https://x/old-2025.pdf"}) == family_key({**base, "url": "https://x/new-2026.pdf"})


def _in_force(hits, rate_date):
    return [(s.hit.chunk_id, s.valid_from, s.version_basis) for s in select_in_force(hits, rate_date)]


def test_belgium_picks_table_in_force_by_date():
    old = hit(chunk_id=1, doc_key="v1", valid_from=date(2024, 4, 1), valid_from_basis="table")
    new = hit(chunk_id=2, doc_key="v2", valid_from=date(2026, 11, 1), valid_from_basis="table")
    assert _in_force([new, old], date(2026, 5, 1)) == [(1, date(2024, 4, 1), "table_valid_from")]
    assert _in_force([new, old], date(2026, 11, 1)) == [(2, date(2026, 11, 1), "table_valid_from")]
    assert _in_force([new, old], date(2026, 11, 2)) == [(2, date(2026, 11, 1), "table_valid_from")]


def test_date_before_all_tables_returns_nothing():
    old = hit(valid_from=date(2024, 4, 1), valid_from_basis="table")
    assert select_in_force([old], date(2023, 1, 1)) == []


def test_duplicate_table_in_several_versions_collapses_but_continuation_chunks_stay():
    first = hit(chunk_id=1, doc_key="v1", valid_from=date(2024, 4, 1))
    continuation = hit(chunk_id=2, doc_key="v1", valid_from=date(2024, 4, 1))
    other_version_copy = hit(chunk_id=3, doc_key="v2", valid_from=date(2024, 4, 1))
    assert [c for c, *_ in _in_force([first, other_version_copy, continuation], date(2026, 1, 1))] == [1, 2]


def test_tables_with_different_headings_are_selected_independently():
    consumer = hit(chunk_id=1, heading="BE > Consumer", valid_from=date(2024, 4, 1))
    commercial = hit(chunk_id=2, heading="BE > Commercial", valid_from=date(2026, 11, 1))
    assert [c for c, *_ in _in_force([consumer, commercial], date(2026, 5, 1))] == [1]


def test_undated_hit_is_kept_after_dated_ones_and_marked():
    undated = hit(chunk_id=1, doc_key="u", family_key="visa:visa-europe:domestic:FI", heading="FI")
    dated = hit(chunk_id=2, valid_from=date(2024, 4, 1), valid_from_basis="table")
    assert _in_force([undated, dated], date(2026, 1, 1)) == [
        (2, date(2024, 4, 1), "table_valid_from"), (1, None, "undated")]


def test_snapshot_date_is_used_when_the_table_has_no_date():
    snap = hit(snapshot_at=datetime(2026, 3, 1, 12, 0))
    assert _in_force([snap], date(2026, 5, 1)) == [(1, date(2026, 3, 1), "document_snapshot")]
    assert _in_force([snap], date(2026, 2, 1)) == []


def test_override_basis_is_reported():
    overridden = hit(valid_from=date(2025, 1, 1), valid_from_basis="override")
    assert _in_force([overridden], date(2026, 1, 1)) == [(1, date(2025, 1, 1), "override")]


def test_hits_with_an_empty_heading_are_not_grouped_and_come_newest_first():
    older = hit(chunk_id=1, heading="", valid_from=date(2024, 4, 1))
    newer = hit(chunk_id=2, heading="", valid_from=date(2026, 11, 1))
    assert [c for c, *_ in _in_force([older, newer], date(2026, 12, 1))] == [2, 1]
    assert [c for c, *_ in _in_force([older, newer], date(2025, 6, 1))] == [1]


def test_load_overrides_is_keyed_by_source_and_url(tmp_path):
    path = tmp_path / "version_overrides.yaml"
    path.write_text(
        "overrides:\n"
        "  - source_id: mastercard-europe\n    url: https://x/uk.pdf\n    valid_from: 2026-08-01\n"
        "    family_key: mastercard:mastercard-europe:domestic:GB\n"
        "  - source_id: s\n    url: https://x/c.pdf\n    confidential: true\n")
    overrides = load_overrides(path)
    assert overrides[("mastercard-europe", "https://x/uk.pdf", None)] == Override(
        "mastercard:mastercard-europe:domestic:GB", date(2026, 8, 1), None)
    assert overrides[("s", "https://x/c.pdf", None)] == Override(None, None, True)


def test_load_overrides_can_target_one_version_by_sha256(tmp_path):
    path = tmp_path / "version_overrides.yaml"
    path.write_text("overrides:\n  - source_id: s\n    url: https://x/a.pdf\n    sha256: abc123\n    valid_from: 2025-01-01\n")
    assert load_overrides(path)[("s", "https://x/a.pdf", "abc123")] == Override(None, date(2025, 1, 1), None)


def test_load_overrides_without_a_file_is_empty(tmp_path):
    assert load_overrides(tmp_path / "missing.yaml") == {}


# ── real Mastercard documents ───────────────────────────────────────────────

FIXTURES = __import__("pathlib").Path(__file__).parents[1] / "fixtures"


def _dated_chunks(name: str) -> list[tuple[int | None, date | None]]:
    """(first page, valid_from) of every chunk of a real document, through the real chunker."""
    from cost_audit.index.chunking import chunk_markdown

    chunks = chunk_markdown((FIXTURES / name).read_text())
    return list(zip((c.page_start for c in chunks), assign_valid_from([c.text for c in chunks]), strict=True))


def _by_page(dated: list[tuple[int | None, date | None]]) -> dict[int, set[date | None]]:
    pages: dict[int, set[date | None]] = {}
    for page, valid in dated:
        pages.setdefault(page, set()).add(valid)
    return pages


def test_real_belgium_document_dates_the_consumer_and_the_commercial_table_apart():
    # page 1: "Valid From: 01-Apr-24" above the consumer table; page 2: "Valid From: 01-Nov-26" above the commercial one
    pages = _by_page(_dated_chunks("mc_belgium_two_tables.md"))
    assert pages[1] == {date(2024, 4, 1)}
    assert pages[2] == {date(2026, 11, 1)}


def test_real_denmark_document_reads_the_date_in_the_commercial_table_header_row():
    # page 2 starts with |**Commercial Card Interchange F**|**ees**|||Valid From:<br>01-Oct-25|
    pages = _by_page(_dated_chunks("mc_denmark_oct_2025.md"))
    assert pages[1] == {date(2024, 7, 1)}
    assert pages[2] == {date(2025, 10, 1)}
    assert pages[3] == {date(2025, 10, 1)}


def test_real_hungary_document_reads_the_date_in_the_commercial_table_header_row():
    pages = _by_page(_dated_chunks("mc_hungary_apr_2026.md"))
    assert pages[2] == {date(2026, 4, 27)}
    assert date(2026, 4, 27) not in pages[1]


def test_a_header_row_date_belongs_to_its_own_table_and_carries_on_to_the_next_chunk():
    consumer = "Valid From: 01-Jul-24\n|**Consumer**|||\n|---|---|---|\n| Credit | 0.30% |\n"
    commercial = "|**Commercial Card Interchange F**|**ees**|||Valid From:<br>01-Oct-25|\n|---|---|---|---|---|\n| Corporate | 1.50% |\n"
    assert extract_valid_from(commercial) == date(2025, 10, 1)
    assert assign_valid_from([consumer, commercial, "| Base | 0.95% |"]) == [
        date(2024, 7, 1), date(2025, 10, 1), date(2025, 10, 1)]


def test_a_later_tables_header_date_inside_a_chunk_carries_to_the_next_chunk():
    two_tables = ("Valid From: 01-Jul-24\n|A|B|\n|---|---|\n| x | 1.00% |\n\n"
                  "|Commercial|Valid From:<br>01-Oct-25|\n|---|---|\n| y | 2.00% |\n")
    assert assign_valid_from([two_tables, "| z | 3.00% |"]) == [date(2024, 7, 1), date(2025, 10, 1)]


def test_two_tables_of_one_document_under_one_heading_are_each_kept_while_in_force():
    # Mastercard UK 0108_26: a consumer table (valid 2022) and a commercial table (valid 2026-08-01) share a heading path
    consumer = hit(chunk_id=1, doc_key="d1", valid_from=date(2022, 4, 23))
    commercial = hit(chunk_id=2, doc_key="d1", valid_from=date(2026, 8, 1))
    assert [c for c, *_ in _in_force([commercial, consumer], date(2026, 9, 1))] == [2, 1]
    assert [c for c, *_ in _in_force([commercial, consumer], date(2026, 5, 1))] == [1]


def test_a_newer_document_version_replaces_every_table_of_an_older_one():
    old = [hit(chunk_id=1, doc_key="v1", valid_from=date(2024, 4, 1)), hit(chunk_id=2, doc_key="v1", valid_from=date(2024, 4, 1))]
    new = [hit(chunk_id=3, doc_key="v2", valid_from=date(2026, 11, 1)), hit(chunk_id=4, doc_key="v2", valid_from=date(2026, 11, 1))]
    assert [c for c, *_ in _in_force(old + new, date(2026, 12, 1))] == [3, 4]
    assert [c for c, *_ in _in_force(old + new, date(2026, 6, 1))] == [1, 2]


def test_undated_hits_are_dropped_when_every_dated_version_of_their_family_comes_later():
    # the undated live document is the newest version: if the dated ones are all after rate_date, so is it
    undated = hit(chunk_id=1, doc_key="live", family_key="visa:visa-europe:domestic:GB", heading="UK")
    future = hit(chunk_id=2, doc_key="v2025", family_key="visa:visa-europe:domestic:GB", heading="UK",
                 snapshot_at=datetime(2025, 6, 14))
    assert _in_force([undated, future], date(2024, 12, 1)) == []
    assert [c for c, *_ in _in_force([undated, future], date(2025, 9, 1))] == [2, 1]


def test_undated_hits_stay_when_their_family_has_no_dated_version():
    undated = hit(chunk_id=1, family_key="visa:visa-europe:domestic:SE", heading="SE")
    assert _in_force([undated], date(2024, 12, 1)) == [(1, None, "undated")]
