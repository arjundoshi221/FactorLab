---
id: F-052
title: Point-in-time financial statements and EPS from SEC EDGAR for the coverage list
status: in-progress
priority: P1
components: [ingest, storage, schema, ingest-us, api, web]
owner: unassigned
sprint: null
decisions: [ADR-0019, ADR-0011]
links: [F-053, F-054, F-055, F-039]
created: 2026-12-04
updated: 2026-12-06
---

# F-052 Fundamentals foundation

## Problem

FactorLab has prices, universe, sectors and shares outstanding but no financial
statements. The EDGAR companyfacts provider, the `fundamentals.filings` contract, its sink
and the `fundamentals.filings` / `fundamentals.line_items` tables exist, but the binding is
`shadow`, so nothing is written. The tables are partitioned by month, which would repeat
the October part-count OOM on a full-history load (`docs/operations/clickhouse-memory.md`).
`filed_at` is stamped at midnight UTC, which is not precise enough for point-in-time use,
and the ticker → CIK map is only cached in memory. The ticker page cannot show revenue,
margins or EPS, and nothing downstream (estimates, valuation models, summaries) has data
to stand on.

## Scope

- **Abstract layer** ([ADR-0019](../decisions/0019-vendor-abstraction-for-fundamentals-and-research.md)):
  `FinancialStatementsSource` and `IssuerIdentifierSource` in `libs/ingest`; `ConceptMapper`
  and `FundamentalsReader` in a new `libs/fundamentals`; a conformance suite in
  `factorlab-testkit` run over every implementation.
- **Coverage list** `research.coverage` (holdings + watchlist) and a `CoverageReader` port.
  Every planner reads its targets from it, so expanding to the S&P 100 or the Russell 3000
  is a config change (`configs/research/coverage.yaml`).
- **Schema**: `fundamentals.filings` and `fundamentals.line_items` recreated with yearly
  partitions (confirm empty first, else `_v2` tables); `research.coverage`;
  `research.fundamentals_pit` view.
- **EDGAR**: `EdgarCompanyFacts` subclasses `FinancialStatementsSource`, gains
  `changed_since` (submissions endpoint) and exact `accepted_at` from
  `acceptanceDateTime`; `EdgarTickerMap` writes `cik` aliases to `ref.identifier_aliases`.
- **Standardization**: `UsGaapMapper` maps about 80 canonical metrics (income, balance,
  cash flow, EPS, shares, and the drivers F-055's three-statement model needs) from ordered
  us-gaap tag candidates; single quarters from YTD values, Q4 = FY − 9M, TTM; each derived
  value carries the max `accepted_at` of its inputs. Written as
  `tag_standard='factorlab_standardized'` rows with `derived.computations` lineage.
- **Service** `fundamentals-us` in `ingest-us`: backfill the coverage list, then nightly
  refetch of filers whose `changed_since` is true; `EDGAR_USER_AGENT` added to the
  component's secrets; binding `shadow` → `primary`.
- **API** `GET /hub/api/v1/market-data/instruments/{kind}/{id}/fundamentals?freq=q|a|ttm&as_of=`
  and a **Fundamentals** panel on the ticker page.

## Non-goals

- Estimates and earnings dates (F-053), documents and LLM work (F-054), models (F-055).
- The month-end wide snapshot table `fundamentals.snapshots_pit_eom` (when backtests need it).
- The full Russell 3000 (a later config change once disk and part counts are checked).
- Banks, insurers and REIT-specific line items beyond what the generic map covers.

## Acceptance criteria

- [x] Each ABC has at least one implementation and a passing conformance suite; a fake
      vendor subclass swaps in with no change outside `providers/`.
- [ ] Recorded-fixture tests cover a December filer, a 10-Q year-to-date filer, a
      non-December fiscal year and an amended filing.
- [x] Derived Q4 and TTM values and an as-of read across a restatement are correct.
- [ ] `engine run --dry-run --cik 320193:AAPL` normalizes without errors.
- [ ] After deploy, every coverage name has standardized revenue, net income and diluted
      EPS for the last 8 quarters, matching the published filings for spot checks.
- [ ] Part count per fundamentals table stays under 100 after the backfill.
- [ ] The ticker page shows statements and an EPS chart for a covered name.

## Rollout

1. Set `EDGAR_USER_AGENT` (the SEC contact string, for example `FactorLab admin@<domain>`)
   in `/opt/factorlab/deploy/production.env`. The `fundamentals-us` fragment passes it
   through as an environment variable; it is a contact, not a credential, so it does not
   go through the Cloudflare secrets store. The first trial bakes it into the live model.
2. Apply Wave 18 on the VPS, then `factorlab-db repartition apply --wave 18 --yes`
   ([runbook](../operations/clickhouse-memory.md#repartition-wave-18-fundamentals));
   deploys never migrate.
3. `./deploy/release-ui-trial.ps1 -Trial ingest -Scope fundamentals-us`: the first cycle
   backfills the coverage list (about 2 requests per filer).
4. API and web ship together through the automatic UI deploy.
5. Not built yet: the `research.fundamentals_pit` view.

## Log

- 2026-12-04: created from the fundamentals research plan; in progress.
- 2026-12-04: built the capability ABCs, EDGAR submissions/acceptance times and ticker map,
  Wave 18 (yearly partitions, corrected keys, `research.coverage`), `libs/fundamentals`,
  the ClickHouse store/readers, the `fundamentals-us` service, the fundamentals API route
  and the Ticker-page panel. Not yet deployed.
- 2026-12-04: added the watchlist: `PUT`/`DELETE /market-data/watchlist/{id}`, coverage
  status and list routes, and the Ticker-page toggle.
- 2026-12-06: rolled out: `migrate apply --only` applied Wave 18 alone (waves 10 and 16
  stay pending), the fundamentals tables (empty) were repartitioned onto yearly
  partitions, api/web deployed, `fundamentals-us` trial deployed with `EDGAR_USER_AGENT`
  from `production.env`. Its first run saw an empty coverage list: `country_code` is a
  `FixedString` read back as bytes; fixed in the store and redeployed.
