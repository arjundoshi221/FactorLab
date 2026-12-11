---
id: F-053
title: Earnings dates, surprises, guidance and analyst estimates behind a vendor-neutral estimates contract
status: in-progress
priority: P1
components: [ingest, storage, schema, ingest-us, api, web]
owner: unassigned
sprint: null
decisions: [ADR-0019]
links: [F-052, F-054, F-055]
created: 2026-12-04
updated: 2026-12-07
---

# F-053 Earnings and estimates

## Problem

There is no earnings calendar, no earnings surprise history and no analyst consensus.
IBKR's API no longer returns fundamentals or estimates (`reqFundamentalData` was removed),
and the deferred `fundamentals.consensus_estimates` table was never defined. Valuation
models (F-055) need guidance and estimates to seed their assumptions, and revision and
surprise signals need a point-in-time history that no cheap vendor sells.

## Scope

- **Abstract layer** ([ADR-0019](../decisions/0019-vendor-abstraction-for-fundamentals-and-research.md)):
  `EarningsEventsSource` and `EstimatesSource` ABCs with records `EarningsEventRecord` and
  `EstimateRecord`.
- **Schema**: `fundamentals.earnings_events` (report date and time, status, actuals,
  surprise) and `fundamentals.estimates` (consensus mean/high/low/count, per-analyst
  values, company guidance low/high/mid, price targets, ratings; `observed_at` stamps each
  snapshot). Append-only: revision history is the series of snapshots. Yearly partitions.
- **Free sources first**: a new `providers/finnhub` (free tier: earnings calendar and four
  quarters of surprises; other endpoints only where the free tier allows), and
  `EdgarEarningsReleases` for historical report dates from 8-K Item 2.02. Guidance and
  non-GAAP EPS from 8-K Exhibit 99.1, and per-analyst estimates from uploaded reports,
  arrive through F-054's extraction as `EstimateRecord`s.
- **API and UI**: earnings and estimates endpoints and an **Earnings** panel on the ticker
  page (next report date, surprise history, guidance ranges, estimates by source).

## Non-goals

- Scraping Nasdaq.com or Yahoo (undocumented endpoints, against their terms).
- A paid consensus vendor now. EODHD or FMP later is a new `EstimatesSource` subclass and a
  binding change, with no schema or API change.

## Acceptance criteria

- [ ] Fixture tests for Finnhub normalization; snapshot writes add rows and never overwrite.
- [x] A fake paid-vendor subclass passes the estimates conformance suite.
- [ ] Every coverage name shows its next report date and last four surprises.

## Rollout

Schema wave, then the `ingest-us` trial (runs inside `fundamentals-us`), then API and web.
Owner action: create a free Finnhub API key and add it to the secrets store.

## Log

- 2026-12-04: created; backlog until F-052 lands.
- 2026-12-07: in-progress. Wave 19 schema, ABCs and snapshot sinks, `providers/finnhub` (calendar, surprises, consensus, recommendations), EDGAR 8-K Item 2.02 releases, collection in `fundamentals-us`, `/earnings` endpoint and the Ticker page Earnings panel; `FINNHUB_API_KEY` delivered through the auth Worker and secrets-agent. Finnhub conformance fixtures await a recorded capture.
- 2026-12-12: shipped without Finnhub (EDGAR 8-K releases only) together with F-056; `providers/finnhub` stays unwired until its fixtures are recorded.
