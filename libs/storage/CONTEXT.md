# factorlab-storage

Political `recent_filings` accepts an optional filing year, filtered before the limit;
the political bootstrap uses it to keep historical-year PTR requests in scope.

> The DB service: ClickHouse v2 writers used by the production daemons, and the provider-blind dataset sinks and read ports the ingestion engine writes through.

## Purpose

Everything that writes FactorLab data into ClickHouse v2: raw archive, ingestion
runs, identity resolution, canonical UUID minting, provenance and versioning. Production collectors use canonical dataset sinks. The `v2_*.py` classes retain
raw archiving, run lifecycle, inventory, recovery/coverage state and broker writes. Layer:
`LIBRARY_LAYERS["storage"] = {"core", "calendars", "clickhouse", "ingest", "fundamentals"}`
([test_boundaries.py](../../tests/architecture/test_boundaries.py)).

## Owns and does not own

- Owns: `ClickHouseStorage` run lifecycle ([clickhouse.py](src/factorlab/storage/clickhouse.py));
  `V2IndiaStorage` ([v2_india.py](src/factorlab/storage/v2_india.py)), `V2USStorage`
  ([v2_us.py](src/factorlab/storage/v2_us.py)), `V2BrokerStorage`
  ([v2_broker.py](src/factorlab/storage/v2_broker.py)),
  `V2ReferenceWriter` ([v2_reference.py](src/factorlab/storage/v2_reference.py));
  UUID namespaces ([canonical_ids.py](src/factorlab/storage/canonical_ids.py));
  duplicate-listing retirement ([identity_repair.py](src/factorlab/storage/identity_repair.py),
  recorded in `ref.listing_migrations` as `duplicate_identity`; resolvers skip retired IDs) and the
  tombstone purge (`purge_retired_listings`: rescues orphan-only bars, moves unambiguous aliases, deletes);
  `ClickHouseSinks` ([sinks/clickhouse.py](src/factorlab/storage/sinks/clickhouse.py))
  with identity, calendar, political and fundamentals helpers in [sinks/](src/factorlab/storage/sinks/__init__.py).
- Does not own: dataset/record/sink contracts (`factorlab-ingest`), connection and
  settings (`factorlab-clickhouse`), DDL (`factorlab-schema`), vendor parsing
  (providers), run scheduling (components, `factorlab-orchestration`).

## Entry points

None (library). Main types: `ClickHouseSinks.from_environment(market)` (`IND` ->
`V2IndiaStorage`, `USA` -> `V2BrokerStorage`, which extends `V2USStorage`, which
extends `V2IndiaStorage`); each `V2*Storage.from_environment()`; sink methods
`upsert_instruments`, `upsert_contracts`, `write_constituents`, `write_bars`,
`write_contract_bars`, `write_snapshot`, `write_legislators`,
`write_political_filings`, `write_political_trades`, `write_fundamentals`,
`sync_source_priorities`; ports `aliases_for`, `natural_refs`, `active_listings`,
`universe_members`, `watermarks`, `load_raw`.

## Configuration and secrets

| Setting | Env / secret name | Default | Notes |
|---|---|---|---|
| ClickHouse connection | `CLICKHOUSE_HOST`, `CLICKHOUSE_PORT`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_DATABASE`, `CLICKHOUSE_SSH_*` | see `factorlab-clickhouse` | Through `ClickHouseSettings` |
| Password | secret `CLICKHOUSE_PASSWORD` | `factorlab_dev` (dev) | Secret volume in production |

No direct environment reads in this member.
The retired version-one US master count/publication methods have been removed;
configured US resolution uses SchwabListings and canonical reference sinks.

## Data

**Shared profiles:** `ProfileStorage.sync` retains omitted records and existing strategy/closed-date fields. `V2BrokerStorage` records complete snapshots, including empty ones. `PortfolioBookStorage` validates active profile/catalog ownership and durable orders before writing catalog replacements or append-only assignment events; fills remain unchanged. [Feature](../../docs/features/F-036-portfolio-tagging-pnl.md).

- Writes: `raw.archive` (gzip body, `response_sha256`, `content_encoding = 'gzip'`; a
  byte-identical response to the same source, channel and request key within
  `RAW_REUSE_DAYS` (30) returns the stored `raw_id` instead of a new row),
  `meta.ingestion_runs` (`source_channel` = the run's `source`), `meta.unresolved_entities`
  (parked rows), `meta.expected_series`, `meta.recovery_state`, `meta.session_coverage`,
  `meta.source_status`, `ref.entities`, `ref.securities`, `ref.listings`,
  `ref.contracts`, `ref.identifier_aliases`, `ref.universes`,
  `ref.universe_membership`, `ref.legislator_terms`, `ref.source_priorities`,
  `market.bars`, `market.futures_contract_bars`, `market.futures_quotes`, `alt.political_filings`,
  `alt.political_trades`, `alt.political_committees`,
  `alt.political_committee_memberships`, `fundamentals.filings`,
  `fundamentals.line_items`, `broker.positions_snapshot`,
  `broker.account_state_snapshot`, `broker.executions`, `broker.open_orders_snapshot`,
  `broker.order_events`, `broker.cash_flows`, `broker.statement_rows`. Executions written under a `HISTORY_CHANNELS` channel (`flex_statement`) skip any `exec_id` already stored, except that a stored fill still lacking a commission or its currency is re-versioned with the statement's commission (and realized PnL if missing), keeping every other column;
  positions and account state written under one also record a `broker_snapshots` manifest entry (`dataset` = `positions` / `account_state`) per account and snapshot time, as the Gateway provider does for its own snapshots.
- Reads for enrichment: `ref.exchanges`, `ref.currencies`, `ref.broker_metrics_map`,
  `ref.execution_methods`.
- `country_code` is `IN` for `V2IndiaStorage` and `US` for `V2USStorage` and subclasses.
- Legacy defaults that are frozen strings: `V2USStorage` methods default
  `source="schwab"` or `source="eodhd"`; broker alias kind `ibkr_conid`. Pipeline
  names (`india_intraday_1min`, `us_live`, ...) are passed in by components.
- Schema: [06-schema-rehau.md](../../docs/architecture/06-schema-rehau.md).

## Dependencies and contracts

- Workspace: `factorlab-core`, `factorlab-clickhouse`, `factorlab-ingest`,
  `factorlab-calendars`. Third party: `pandas>=2.1`, `tzdata`.
- Lineage: sinks refuse writes without an active run, or when
  `provenance.ingest_run_id` differs from it (`_check_lineage`).
- Identity (sinks): alias -> ISIN -> exchange + symbol; only `authoritative` mode
  mints; misses are parked in `meta.unresolved_entities`, never dropped.
- `link_instruments` (broker instruments, before the facts in `write_snapshot`): a match gets the alias only;
  a free ISIN/ticker is minted; a taken but unpickable one (`IdentityResolver.occupied`) is parked.
- Every row gets `version = factorlab.clickhouse.version(now)`.
- Sinks never branch on `provenance.source`; `ClickHouseSinks` and `InMemorySink`
  must behave identically (sink conformance suite).

## Observability

`start_ingestion_run` writes a `running` row and binds `run_id`, `pipeline`, `source`
into log context; `finish_ingestion_run` writes the terminal status (`success`,
`partial`, `failed`, `cancelled`) and unbinds. Query runs, parked entities and source
status with the [factorlab-clickhouse](../../.claude/skills/factorlab-clickhouse/SKILL.md)
skill; follow a run's log lines with [factorlab-logs](../../.claude/skills/factorlab-logs/SKILL.md).

## Tests

`uv run pytest libs/storage` (sink conformance against `InMemorySink` and
`ClickHouseSinks` over `factorlab.testkit.fake_clickhouse.FakeClickHouse`, source
priorities, v2 India/US/reference writers, raw archive). No test needs a server.

## Release and rollback

Never released alone. Components whose closure includes it
([affected.py](../../tools/affected.py)): `ingest-broker`, `ingest-india`,
`ingest-political`, `ingest-us`, all `rollback: writer` with `data_contract: 1`.
A change that alters written rows or keys is a data-contract change; image rollback
does not undo rows already written.

## Pitfalls

- Rule R3: no provider names as string literals in `factorlab/storage/`. The existing
  ones in `v2_*.py` are ratcheted in
  [boundary_allowlist.txt](../../tests/architecture/boundary_allowlist.txt) and may
  only shrink; `storage/sinks/` must stay clean.
- `FakeClickHouse` answers only the queries the sinks issue; a new query must be
  taught to the fake in `factorlab-testkit` or conformance fails loudly.
- Canonical UUID namespaces in `canonical_ids.py` are frozen; changing one re-keys
  every identity.
- Bar session and `trade_date` tagging lives in `sinks/calendar.py` (period bars keyed
  at exchange-local midnight, as production writes); keep it in step with the hours in
  `factorlab-calendars` / orchestration.

Replay requests binary archive bodies before gzip decoding. Listing resolution
accepts a MIC and preserves the existing exchange code and UUID. Market inserts
group by country, resolution and five-year window (at most 60 monthly partitions).

**Indexes (F-042):**

- `ClassificationSinkMixin` ([sinks/classification.py](src/factorlab/storage/sinks/classification.py))
  writes `ref.security_sector_history`, seeds missing `ref.sectors` names, and writes
  `fundamentals.shares_outstanding`. Unresolved sector tickers are parked; they do not
  block the snapshot.
- `IndexStorage` ([indexes.py](src/factorlab/storage/indexes.py)):
  - reads universe and sector spans, shares observations, and daily closes from
    `market.bars` for a caller-given source, one calendar year per query;
  - writes `derived.index_levels`, `derived.index_weights` (100k-row batches) and
    `derived.computations`.
- `seed_us_reference_data` also adds the pseudo venue `US Index` (MIC `INDX`) for index
  values.

**US futures (F-043):** `ClickHouseSinks.write_contract_quotes` resolves contracts by alias and writes `market.futures_quotes` with `trade_date = globex.session_date(observed_at)`, parking unresolved ones. `V2USStorage.seed_us_reference_data` also seeds `US_FUTURES_EXCHANGES` (`XCME`, `XCBT`, `XNYM`, `XCEC`, `XCBF`, `IFUS`; sessions 18:00-17:00) with `exchange_code` equal to the MIC, because `upsert_future` requires a contract to share its root listing's exchange code. `futures_session_closes(day, source=)` returns each contract's last snapshot in a session; `futures_settlements(day, after=, source=)` returns the first settlement reported in a later session at or after `after`. **Fundamentals (F-052, [ADR-0019](../../docs/decisions/0019-vendor-abstraction-for-fundamentals-and-research.md)):** the filings sink merges headers per `filing_id` (`FILING_MERGE_COLUMNS`: companyfacts knows the fiscal period, submissions the acceptance time; `filed_at` = `accepted_at` when known). [fundamentals_store.py](src/factorlab/storage/fundamentals_store.py): `FundamentalsStore` reads reported facts (`line_items` joined to the filing's acceptance), the newest acceptance per entity, the regulator-id alias (`cik`, `isin`) → entity map and `isins_for(listing_ids)` (each listing's ISIN from `ref.securities`, taught to `FakeClickHouse`), and writes standardized rows (`tag_standard = 'factorlab_standardized'`, `tag` = metric, `dimensions` = `{as_of, basis, mapping}` which is in the table key so bases and knowledge versions never collapse, `context_ref` = `{fq, fy, method, tags, unit}`, `as_of_time` = when the value became known); `ClickHouseFundamentalsReader` (`FundamentalsReader`) answers point-in-time reads for one mapping version; `CoverageStore` writes watchlist rows to `research.coverage` (a new version per change; removal is `active = false`, the first `added_at` is kept) and checks `research.owned_listings` for a holding; `ClickHouseCoverageReader` (`CoverageReader`) reads holdings from `research.owned_listings`, watchlist rows from `research.coverage` and `universe:<id>` from open `ref.universe_membership` rows. [computations.py](src/factorlab/storage/computations.py) `ComputationLog` writes the `derived.computations` running/terminal rows for `IndexStorage` and `FundamentalsStore`. `FixedString` columns (`country_code`, `currency_code`) come back from clickhouse-connect as bytes; read them through `_text()`, never `str()`. **Earnings and estimates (F-053):** [sinks/earnings.py](src/factorlab/storage/sinks/earnings.py) `EarningsSinkMixin` writes `fundamentals.earnings_events` and `fundamentals.estimates` as append-only snapshots: it reads the source's newest state per key (`STATE_SQL`, taught to `FakeClickHouse`), skips a row that `says_nothing_new`, and writes `merged(state, row)` so partial observations sharing a key cannot erase each other; unresolved issuers are parked. [earnings_store.py](src/factorlab/storage/earnings_store.py) `ClickHouseEarningsReader`: newest row per source and key with `observed_at <= as_of`, estimates map the `fiscal_year = 0` / `fiscal_period = ''` sentinels back to None, and `fiscal_periods` labels statement period ends from `fundamentals.filings` (FY → Q4). **Indian fundamentals (F-056):** [sinks/company_events.py](src/factorlab/storage/sinks/company_events.py) `CompanyEventsSinkMixin` (in `ClickHouseSinks`): `write_shareholding` resolves the issuer and writes `fundamentals.shareholding_patterns` (wave 20); `write_corporate_actions` resolves the listing → `security_id`, mints `action_id = corporate_action_id(security_id, action_key)` (namespace `CORPORATE_ACTION_NAMESPACE` in `canonical_ids.py`, frozen) and writes `ref.corporate_actions` with `effective_date = ex_date`; misses are parked. `FundamentalsStore.accessions_for(entity_ids)` returns stored accession numbers per entity (the relay's `known` set). [company_events_store.py](src/factorlab/storage/company_events_store.py) `ClickHouseCompanyEventsReader`: `shareholding(entity_id, as_of=)` (newest row per period end and category with `observed_at <= as_of`, so a revision replaces the original from its own dissemination) and `corporate_actions(security_id, as_of=)` (filtered on `as_of_time`, newest ex-date first).
