# Interchange files to get by hand

Written 2026-12-01 from `docs/coverage.csv` (`uv run python -m cost_audit.evaluation.coverage --csv docs/coverage.csv`), after
`python -m cost_audit.ingest.crawl --history --since 2025-01-01` was run for **visa-europe** (+63 versions) and **mastercard-europe**
(+25 versions) only, and after the four files in `corpus/inbox/` were ingested. Regenerate the matrix after
every crawl.

How to read the matrix: a month is `ok` when a table with a known date on or before the first day of that month
exists. For most Visa and Mastercard files that date is the first time the Internet Archive captured those exact
bytes (`version_basis: document_snapshot`), so `ok` means "a copy existed by then", not "published then".
`GAP` means no table with a date that early; `GAP (rule)` means the router has no rule for the class.

To add a file: save it in `corpus/inbox/<source id>/`, then

```sh
uv run python -m cost_audit.ingest.crawl --only <source id>
uv run python -m cost_audit.index.rag build
uv run python -m cost_audit.evaluation.coverage --csv docs/coverage.csv
```

If the file's own "Valid from" date is missing or wrong, add an entry to `corpus/version_overrides.yaml`.

## 1. No file in the corpus for any month

| Scheme | Merchant country | What is missing | Where to look |
|---|---|---|---|
| Mastercard | AU | Domestic CREDIT, DEBIT and PREPAID POS interchange PDFs (the Mastercard site answers 403 to automated clients; the archive has none) | Links on https://www.mastercard.com/au/en/business/support/merchant-interchange-rates.html; source id `mastercard-australia` |
| Mastercard | BR | Interchange table (the page renders by JavaScript and has no links) | Mastercard Brazil merchant page, or an acquirer's copy; source id to add in `sources/seeds.yaml` |
| Visa, Mastercard | PH | Nothing is public; no BSP interchange rule found | The Philippine acquirer's schedule |

## 2. Earlier versions missing (the corpus starts later than 2025-01)

The Internet Archive holds no earlier copy of these tables, so a transaction in the listed months cannot be
matched to the table in force. Save the earlier file if you have it (an acquirer's archive is the usual source).

| Scheme | Class | Merchant country | Months without a table |
|---|---|---|---|
| Mastercard | domestic | ES, RO, SK | 2025-01 to 2025-11 |
| Mastercard | domestic | BG | 2025-01 to 2025-04 |
| Mastercard | domestic | CH, GR | 2025-01 |
| Mastercard | domestic | US | 2025-01 to 2026-06 (history not captured for `mastercard-us` yet, see section 4) |

The four Visa Europe files an earlier lookup reported as not archived (`cyprus-21.pdf`,
`april2024/latvia-interchange-apr24.pdf`, `april2024/liechtenstein-interchange-apr24.pdf`,
`portugal-interchange-may24.pdf`) were captured by the archive before 2025 and are now in the corpus.

## 3. No public Visa or Mastercard table exists

These transactions are answered `no_rule` (or only with the PSR regulation) because the schemes do not publish a
table the system could cite:

- **UK merchant, non-UK card** (UK-EEA and inter-regional). In the GGH sample this is 125 Visa and 38 Mastercard
  rows (UK merchant, Irish card) plus 34 rows with a US card. The only public sources are the PSR's UK-EEA
  cross-border documents (`uk-psr-cross-border-review`, `uk-psr-cross-border-cap-consultation`), which describe
  the consumer card-not-present rates and not the commercial-card rates in those rows. Ask the UK acquirer
  (Worldline in the GGH extract) for its UK-EEA and inter-regional interchange schedule. Acquirer guides found
  on the web (for example Cashflows' "Interchange & Scheme Fees" guide) give ranges such as "1.40% to 2.00%", not
  rates, so they were not added.
- **Inbound inter-regional outside the EEA** (Australia, Canada, Colombia, Brazil, Philippines merchants with
  foreign cards): the router has no rule for these in v1, so they are answered `no_rule`. Where a scheme publishes
  a table (for example Visa Australia's AP and inter-regional pages, already in the corpus) a rule can be added to
  `routing_rules.yaml`.

## 4. History not captured yet

Only `visa-europe` and `mastercard-europe` were run with `--history`. Every other interchange source still
holds one version (or the one you saved by hand). Run them one at a time and watch the log:

```sh
uv run python -m cost_audit.ingest.crawl --history --since 2025-01-01 --only visa-us | tee history.log
```

Sources worth running next, in order of how many transactions they price: `mastercard-us`, `visa-us`,
`visa-canada`, `fiserv-canada`, `visa-colombia`, `credibanco-visa-colombia`, `visa-ap-intra-regional`,
`visa-inter-regional-au`. Rulebooks and surveys are skipped by design.

## 5. Provided by hand and already ingested

| Source id | File |
|---|---|
| `mastercard-canada` | `interchange-criteria-rates-aug12026-upcoming-rates-en.pdf` (valid from 2026-08-01) |
| `mastercard-canada-assessment` | `network-assessment-fee-as-of-july20-2026-english.pdf` (a scheme fee: out of v1 scope) |
| `mastercard-colombia` | `1q-2026-tarifas-de-intercambio.pdf` |
| `visa-australia` | the saved, rendered interchange page |

Still to save from the README's list: the seven Mastercard Colombia acquirer commission PDFs and Redeban's tariff
PDF (acquirer layers: out of v1 scope).

## 6. Out of v1 scope

Scheme fees and acquirer markup have no public formula and are not in this list; Amex and Diners (closed-loop
networks) neither.
