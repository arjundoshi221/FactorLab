# FactorLab v2 ClickHouse migrations

These are forward-only migration waves. Legacy tables in the configured source
database remain authoritative and are never altered or dropped.

Run schema, resolver/import tooling, backfill, validation, and RBAC explicitly:

```powershell
python scripts/migrate_clickhouse_v2.py plan
python scripts/migrate_clickhouse_v2.py apply --phase schema --through-wave 4 --yes
python scripts/migrate_clickhouse_v2.py apply --phase backfill --through-wave 4 --yes
python scripts/migrate_clickhouse_v2.py validate --through-wave 4
python scripts/migrate_clickhouse_v2.py apply --phase rbac --through-wave 8 --yes
```

`CLICKHOUSE_HOST`, `CLICKHOUSE_PORT`, `CLICKHOUSE_USER`,
`CLICKHOUSE_PASSWORD`, and `CLICKHOUSE_SECURE` configure the connection.
`--source-database` defaults to `factorlab`.

Resolver-owned rows must be approved and carry a lowercase SHA-256 of
`toJSONString(tuple(*))` for the complete `FINAL` legacy source row (in physical
column order). This expression is also used by the validation SQL.
Updating a legacy row therefore makes its mapping stale and validation blocks
the dependent backfill until the resolver approves a new mapping. Canonical
entity, security, listing, contract, and political-trade UUIDs are supplied by
the resolver; migration SQL never creates them.

`deferred.json` is the authoritative list of design contracts intentionally not
made runnable by this package.

## Forward waves

A table added to `docs/architecture/06-schema-rehau.md` after its namespace's
wave was applied must not land in that wave's file: that would change an
applied migration's checksum. List it in `FORWARD_TABLES` in
`libs/schema/src/factorlab/schema/codegen.py`; the generator then emits it to its
own `wave_NN_schema_<suffix>.sql`.

- **Wave 10** (`*_source_priorities`, 06 rev 12): `ref.source_priorities` and
  the read-time `market.bars_best` view (07 §10). After applying, run
  `python scripts/factlab_ingest.py sync-priorities` to load priorities from
  `configs/ingestion/bindings.yaml`. Until a provider is `primary`/`secondary`,
  `market.bars_best` returns no rows for it.

- **Wave 11** (`*_service_monitoring`, F-035): `meta.service_events` and
  `meta.service_status`. Events retain heartbeats for 14 days and other events for
  180 days; the current status uses ReplacingMergeTree(version). Install this pending
  wave before the monitor release. The secrets agent owns the restricted XML user.

- **Wave 12** (`*_app_profiles`): application profiles and broker-account ownership.
- **Wave 13** (`*_portfolio_tagging`, F-036): independent profile-owned catalogs and
  append-only durable-order assignment events. Catalog changes are generated forward
  ALTERs (`FORWARD_ALTERS`); original applied book table definitions stay frozen.
  Apply profile and portfolio migrations before the portfolio API/web release.
- **Wave 16** (`*_daily_partitions`, hand-written): `market.bars_v16` and
  `meta.session_coverage_v16`, copies of the live tables whose daily, weekly and monthly
  history is partitioned by year instead of month. Applying the schema changes nothing
  live. `factorlab-db repartition apply --yes`, run with the bar and coverage writers
  stopped, copies the rows across, verifies them and swaps the names; see
  [the runbook](../../../../../../../../docs/operations/clickhouse-memory.md).
- **Wave 18** (F-052): `wave_18_schema_fundamentals_partitions.sql` (hand-written)
  adds `fundamentals.filings_v18` and `fundamentals.line_items_v18`, yearly partitions
  with corrected keys (`filed_at` out of the filings key; `period_start` and
  `dimensions` in the line-items key, so a quarter, its year-to-date value and the
  standardized bases never collapse). Swap them in with
  `factorlab-db repartition apply --wave 18 --yes`. `wave_18_schema_research_coverage.sql`
  (generated, `FORWARD_TABLES`) adds `research.coverage`, the watchlist rows of the
  coverage list.
- **Wave 19** (F-053): `wave_19_schema_earnings_estimates.sql` (generated,
  `FORWARD_TABLES`) adds `fundamentals.earnings_events` and `fundamentals.estimates`,
  append-only snapshot tables partitioned by `toYear(observed_at)`. Apply it with
  `migrate apply --only wave_19_schema_earnings_estimates` before the first
  `fundamentals-us` trial that collects earnings.
- **Wave 20** (F-056): `wave_20_schema_india_shareholding.sql` (generated,
  `FORWARD_TABLES`) adds `fundamentals.shareholding_patterns`, the quarterly India
  shareholding pattern per category, partitioned by `toYear(period_end)`. Apply it with
  `migrate apply --only wave_20_schema_india_shareholding` before the first
  `fundamentals-in` trial.
