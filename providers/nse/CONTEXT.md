# factorlab-provider-nse

> NSE filings (results XBRL, shareholding, corporate actions, board meetings) relayed from a residential connection (ADR-0021)

## Purpose

The provider for Indian fundamentals (F-056). NSE refuses the VPS but serves a
residential connection, so fetching and storing are split
([ADR-0021](../../docs/decisions/0021-india-fundamentals-source-and-relay.md)): the
**relay** ([relay.py](src/factorlab/sources/nse/relay.py)) runs on the owner's PC and writes
JSON bundles, and the **engine sources** run in `fundamentals-in` (ingest-india) on the
VPS and read the newest bundle from disk. The engine sources never call NSE.

## Owns and does not own

- Owns: the NSE HTTP client and relay CLI; the bundle and `wanted.json` formats
  ([relay_files.py](src/factorlab/sources/nse/relay_files.py)); the XBRL parser
  ([xbrl.py](src/factorlab/sources/nse/xbrl.py)); the symbol → ISIN map from NSE's
  `EQUITY_L.csv` ([symbol_map.py](src/factorlab/sources/nse/symbol_map.py)); four sources,
  all `provider = "nse"`, market `IND`, built on `RelayedSource`
  ([common.py](src/factorlab/sources/nse/common.py)):
  - `NseFinancialResults` (`fundamentals.filings`): consolidated XBRL as taxonomy
    `ind-as`, standalone as `ind-as-sa`; accession `NSE:<document name>`; `accepted_at`
    is the exchange dissemination time (IST → UTC).
  - `NseBoardMeetings` (`fundamentals.earnings_events`): meetings whose purpose names
    financial results become `scheduled` events keyed `fiscal_key(fy, q)` for the last
    quarter end strictly before the meeting (April–March year). A moved meeting keeps the
    latest notice's date, observed at the first notice that named that date.
  - `NseShareholding` (`fundamentals.shareholding`): promoter (`pr_and_prgrp`), public
    (`public_val`) and employee trusts (`employeeTrusts`) %, `observed_at` = broadcast
    date, `revised` from `revisedData`, `filing_key` = `recordId`.
  - `NseCorporateActions` (`ref.corporate_actions`): the subject parsed by `actions_in`
    into dividends (₹ per share), bonus a:b (stored as split (a+b):b), face-value
    splits/consolidations, rights and demergers (`spinoff`); `observed_at` is the relay
    fetch time (NSE gives no announcement time).
- Does not own: concept mapping (`IndAsMapper`, `factorlab-fundamentals`), the dataset
  contracts (`factorlab-ingest`), the sinks (`factorlab-storage`), scheduling and
  `wanted.json` (`fundamentals-in`, ingest-india), the PC task
  ([deploy/nse-relay.ps1](../../deploy/nse-relay.ps1)).

## Entry points

- `python -m factorlab.sources.nse.relay --wanted <wanted.json> --out <dir>` (PC only).
  Exit 0 = every symbol relayed, 1 = some failed (the rest still ship), 2 = nothing
  relayed. `deploy/nse-relay.ps1` downloads `wanted.json` from the VPS, runs the relay
  and installs the bundles; `-Register` creates the "FactorLab NSE relay" scheduled task
  (13:00 and 22:30 local).
- The four registered sources, loaded through `factorlab.ingest.registry`.

## Configuration and secrets

| Setting | Env / secret name | Default | Notes |
|---|---|---|---|
| Relay directory | `configs/sources/nse.yaml` `relay_dir` | `/app/data/nse-relay` | host `/var/lib/factorlab/app-data/nse-relay` |
| Base URL, archive hosts, master URL, user agent | `nse.yaml` | NSE public | relay only |
| Rate | `requests_per_second` | 1.0 (max 2) | relay only |
| Backfill floor | `min_period_end` | `2016-04-01` | older filings are Indian GAAP |
| Documents per symbol per run | `max_documents_per_symbol` | 40 | a backfill spreads over runs |

No secrets: NSE's API is public.

## Data

- Relay directory: `wanted.json` (written by `fundamentals-in`), `equity_master.csv`,
  `inbox/<SYMBOL>/<kind>/<YYYYMMDDTHHMMSSZ>.json` with kinds `results`, `shareholding`,
  `corporate_actions`, `board_meetings`. Bundles land as `.<name>.part` and are renamed;
  the remote install keeps the newest 3 per directory.
- Fetch units `<kind>:<ISIN>`, channel `nse:<kind>`, `transport = "file"`; the engine
  archives each bundle in `raw.archive` as usual.
- Issuer identity is the ISIN alias; the listing hint is exchange `NSE` + symbol + ISIN
  (NSE and BSE listings share the ISIN, so the exchange must be named).

## Dependencies and contracts

`factorlab-core`, `factorlab-ingest`, `pydantic`, `requests`. Contracts: the ADR-0019
capability ABCs (`FinancialStatementsSource`, `EarningsEventsSource`,
`ShareholdingSource`, `CorporateActionsSource`) and the bundle format shared with
`fundamentals-in` and `deploy/nse-relay.ps1`.

## Observability

Runs appear in `meta.ingestion_runs` under `fundamentals-in` (cards
`fundamentals.filings:nse`, `fundamentals.earnings_events:nse`,
`fundamentals.shareholding:nse`, `ref.corporate_actions:nse`). A company without a bundle
yet fails its unit with `PermanentError` ("no relayed ... bundle") and is retried next
cycle; unreadable or foreign-ISIN XBRL raises `PartialNormalizationError` naming the
documents. The relay logs only to the PC console and task history.

## Tests

`uv run pytest providers/nse`: recorded conformance fixtures (RELIANCE consolidated and
standalone, HDFCBANK bank format, shareholding, corporate actions, board meetings;
regenerate with `uv run python -m factorlab.testkit.conformance regen nse`) and unit
tests for the parser, `results_quarter`, `actions_in` and the relay files.

## Release and rollback

Ships inside the ingest-india image (`fundamentals-in`), rollback class `writer`. The
relay runs from the PC checkout, so a relay change takes effect on the next PC run.

## Pitfalls

- Never point the engine sources at NSE from the VPS: OVH addresses are redirected to
  `nseindia.in` and refused (403). BSE refuses even the PC.
- Board-meeting `observed_at` must stay the notice date, not the relay time, or the
  results calendar loses its point-in-time history.
- Integrated Filing results (April 2025 on) and legacy results come from different NSE
  endpoints; `listing_rows` merges them.
- A symbol must pass `safe_symbol`: it becomes a path component.
