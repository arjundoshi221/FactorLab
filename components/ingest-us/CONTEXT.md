# ingest-us

> US universe resolution, Schwab daily / 1-minute bars, sector indexes, futures quotes and coverage-list fundamentals into ClickHouse v2 (five services, one image).

Staged membership snapshots publish with the exact Schwab aliases validated for the configured union. Bare ticker lookup can be ambiguous in existing references.

## Purpose

`ingest-us` resolves the configured US equity universe (`universe-us`) and collects prices
for it (`ingest-us`): live sweeps plus resumable daily and 1-minute recovery, with every
provider response archived to `raw.archive`. It is a writer component (image
`ghcr.io/arjundoshi221/factorlab-ingest-us`, manifest [component.yaml](component.yaml)).

## Owns and does not own

- Owns: the `factorlab-ingest-us` CLI ([cli.py](src/factorlab/components/ingest_us/cli.py)),
  [collector](src/factorlab/components/ingest_us/collector.py),
  [universe job](src/factorlab/components/ingest_us/universe_daemon.py) and
  [configured resolvers](src/factorlab/components/ingest_us/universe/engine.py),
  and the providers the image ships ([providers.py](src/factorlab/components/ingest_us/providers.py):
  `schwab`, `eodhd`, `github_csv`, `edgar`).
- Does not own: Schwab OAuth and token refresh (the Cloudflare Workers), token delivery
  (`secrets-agent`), the ClickHouse writers ([`V2USStorage`](../../libs/storage/src/factorlab/storage/v2_us.py)),
  the schema (`schema-migrator`), the host config file `/etc/factorlab/us-universe.yaml`
  (seeded by the platform's `prepare-host.sh` from [deploy/us-universe.yaml](../../deploy/us-universe.yaml),
  then operator-edited).

## Entry points

- Console script `factorlab-ingest-us`:
  - `universe --config <yaml> (--once | --daemon)`: resolve and publish the universe.
  - `daemon [--universe us_listed_equities] [--daemon] [--backfill]`: price collection.
  - `engine`: the provider-agnostic engine (validate, run, daemon, replay).
- Compose services ([deploy/compose.yaml](deploy/compose.yaml)), network `backend`, no ports:
  - `universe-us`: `universe --config /app/config/us-universe.yaml --daemon`, `mem_limit: 512m`.
  - `ingest-us`: `daemon --universe us_listed_equities --daemon`, `mem_limit: 1g`, `stop_grace_period: 120s`.
  Both wait on `bootstrap` (`service_completed_successfully`).

## Configuration and secrets

| Setting | Env / secret name | Default | Notes |
|---|---|---|---|
| Universe file | `FACTORLAB_US_UNIVERSE_CONFIG` (compose) | `/etc/factorlab/us-universe.yaml` | mounted read-only at `/app/config/us-universe.yaml` |
| Live cadence | `US_LIVE_INTERVAL_SECONDS` | `300` | measured from the previous sweep's start |
| Schwab pacing | `SCHWAB_MIN_REQUEST_INTERVAL_SECONDS` | `1.0` | full-universe mode; applies per pooled account (`api.accounts`) |
| Collector lock | `US_INGEST_LOCK` | `/app/data/us-ingest.lock` | one collector at a time (exit 2 if held) |
| ClickHouse | `CLICKHOUSE_HOST`, `CLICKHOUSE_PORT`, `CLICKHOUSE_DATABASE`, `CLICKHOUSE_USERNAME` | compose: `clickhouse`, `8123`, `default`, `factorlab` | |
| Secrets | `CLICKHOUSE_PASSWORD`, `SCHWAB_ACCESS_TOKEN` (+ `.expires_at`), `SCHWAB_ACCESS_TOKEN_<ID>` per pooled account, `EODHD_API_KEY` | - | `us_runtime` tmpfs at `/run/secrets/app` |
| Image pin | `FACTORLAB_INGEST_US_IMAGE` | falls back to `FACTORLAB_US_IMAGE`, then `FACTORLAB_IMAGE` | bridge from the monolith |

## Data

- Writes `raw.archive` (`source` = `schwab`, `eodhd`, `github_csv`), `market.bars`,
  `ref.listings` / `ref.securities` / `ref.identifier_aliases`, `meta.expected_series`
  (`source` `schwab`: `daily` and `1min`, minute tier `us_liquid_250`),
  `meta.recovery_state`, `meta.session_coverage`, `meta.source_status`
  (`source` = `schwab` and `universe`) and `meta.ingestion_runs`.
- Pipelines (frozen strings): `us_live`, `us_recovery_daily`, `us_recovery_1min`
  (`us_recovery_{resolution}`), `us_universe_sync` (run `source` = the configured provider).
- Host path `/var/lib/factorlab/app-data` -> `/app/data` (lock file; shared with `ingest-india`).

## Dependencies and contracts

- Workspace: `factorlab-core`, `-runtime`, `-calendars`, `-ingest`, `-storage`,
  `-orchestration`, and providers `schwab`, `eodhd`, `github-csv`, `edgar`. Third-party:
  `pandas`, `pyyaml`, `pydantic`, `requests` ([pyproject.toml](pyproject.toml)).
- Contracts: the v2 write shape behind `data_contract: 1`; the universe YAML schema
  (`version: 2`, `provider`, `daily_source`, `indexes`, `providers`); the universe publish
  guard (the resolver publishes only fully validated membership). The API's US status
  marks the collector stale when `meta.source_status` is older than ten minutes.
  Version-one EODHD universe publication and its unused normalizers were removed;
  the CLI accepts only version two. The production collector remains under `legacy/`.

## Observability

- Logs: `/var/log/factorlab/ingest-us/ingest-us.jsonl` and `universe-us.jsonl`:
  `uv run python tools/read_logs.py tail --component ingest-us --service universe-us`.
- Both daemons refresh `meta.source_status` about every 60 s: `schwab` reports
  `auth_required` when no valid token is present, `universe` reports `ready` / `error`;
  both write `stopped` on graceful shutdown. Query with the `factorlab-clickhouse` skill
  ([SKILL.md](../../.claude/skills/factorlab-clickhouse/SKILL.md)).
- Health kind `running` (image `HEALTHCHECK NONE`): both containers must stay running
  with no restarts through the deployer's stabilization window.

## Tests

[tests/](tests/): Schwab market client and rotating session, universe resolvers,
configured and full universe, providers, recovery.

```bash
uv run pytest components/ingest-us
```

## Release and rollback

`.\deploy\release.ps1 -Component ingest-us [-Bump ...] [-DryRun]` -> tag
`ingest-us/vX.Y.Z` -> [component-release.yml](../../.github/workflows/component-release.yml)
-> `deploy-component.sh ingest-us ...` via [_deploy.yml](../../.github/workflows/_deploy.yml),
which recreates both services. Rollback class `writer`, `data_contract: 1`: a failed
deploy restores the previous release if the contract is unchanged, otherwise stops both
services and reports `fix-forward-required` ([factorlab_deploy.py](../../deploy/host/factorlab_deploy.py)).
Bump `data_contract` when written data changes. The closure includes `configs/`. The
legacy monolith path (`release/*` tags, `deploy-release.sh`) still runs production until
the rollout completes.

## Pitfalls

- An **exact constituent roster** is a dated, authoritative security list, including
  multiple share classes. An **ETF holdings proxy** is a fund portfolio and does not
  establish complete Russell 3000 membership. `constituent_csv` accepts the former;
  see [the runbook](../../docs/operations/us-russell3000-daily.md).
- Daily scope is every published member. Live 1-minute sweeps keep their cadence through a daily
  backlog (daily recovery runs between sweeps); minute history recovery waits for runnable daily. `US_MINUTE_TIER_SIZE`
  caps minutes at 0-250 (default 250; 0 disables minutes). Daily partials stay queued; the
  weekly full refresh writes only changed days ([why](../../docs/operations/clickhouse-memory.md)).
- **Available history** starts at the first valid returned candle, within the calendar
  horizon (1970 onward). It does not promise pre-listing, delisted, raw/unadjusted,
  or dividend-adjusted data. Coverage errors remain visible even after a history
  request has been traversed.

- Changing only `provider` in the universe YAML switches resolvers; there is no automatic
  fallback. Restart `universe-us` after editing (`sudo factorlab-compose restart universe-us`);
  the collector picks up new membership without a restart.
- Each pooled Schwab account needs re-authentication in the auth Worker when its refresh
  token expires (7 days). An expired account is skipped. Only when no account is usable
  does the collector report `auth_required` and collect nothing.
- Only one collector may hold `US_INGEST_LOCK`; a second `daemon` (for example a manual
  backfill in another container sharing `/app/data`) exits 2.
- `universe-us` has no `/app/data` mount; do not add state that assumes it.
- [`component-rollback.yml`](../../.github/workflows/component-rollback.yml) does not check
  `data_contract`; never roll back across a contract bump.

**UDP service monitoring:** The manifest declares expected liveness. Set FACTORLAB_MONITOR_ADDR=monitor:9125 after the monitor rollout; empty disables sending. The process reports crashes and deliberate stops, and daemon waits report idle liveness through runtime helpers.

Provider fetch, normalize and write run through the shared engine. The mounted
universe config selects membership authority for this job; generic runs use global
bindings. Index snapshots are staged until Schwab validates the entire union.
Exact operator CSVs archive as files; scheduler priority and frozen pipelines remain.

**Recoverable universe refresh failure**: A failed attempt to validate or publish the
configured roster while the daemon remains running and awaits its next retry. It is a
collection error even when heartbeat liveness is healthy, and its reported reason
remains available during the retry wait.

**Universe refresh recovery**: A later successful validated roster publication.
Continued process heartbeats and retry waits do not establish this recovery.

**Indexes and sectors (F-042, [ADR-0017](../../docs/decisions/0017-sector-index-methodology.md)):** universe provider `ishares` reads IWV holdings as the Russell 3000 proxy `r3k_iwv`; YAML keys `max_unvalidated` (proxy members Schwab cannot quote may drop; extras never), `sector_provider: ishares` (sectors staged and published with the roster onto validated aliases) and `shares_outstanding: true` (daily snapshot after publish, own run `us_shares_outstanding`, non-fatal). `normalize_symbol` accepts a leading `$`. Service `indexes-us` runs `indexes --daemon` ([indexes.py](src/factorlab/components/ingest_us/indexes.py)): at start, then weekdays after 23:30 UTC; each run replays from the catalogue base date and writes the trailing 14 days; `--rebuild` writes everything (run once after the first backfill).

**US futures (F-043, [feature](../../docs/features/F-043-us-futures-quotes.md)):** service `futures-us` runs `futures` ([futures.py](src/factorlab/components/ingest_us/futures.py); `--once`, `--interval` 60 s (min 30), `--config`; lock `US_FUTURES_LOCK` = `/app/data/us-futures.lock`; 256m) over the roster [us_futures.yaml](../../configs/universes/us_futures.yaml) (14 roots, `depth` contracts each from the active one: 4 equity index, 12 energy, 5-6 metals, 3 rates, 4 FX, about 72 in all, so the hub can draw each curve (F-044); `/6J` excluded because its tick needs 7 decimals, `/VX` and `/DX` because Schwab rejects them). Through the Globex week (`factorlab.calendars.globex`) it refreshes the roster once per session (`us_futures_roster`: root `ref.listings` on MIC-coded venues, then `ref.contracts`), quotes every contract each interval while open (`us_futures_quotes`, one run per poll, about 2 Schwab requests/min at 50 symbols each) into `market.futures_quotes`, writes a provisional daily bar per contract to `market.futures_contract_bars` when a session closes (`us_futures_daily`, close = last), and an hour into the next session rewrites it with close = the reported settlement when that lies within the day's range. `meta.source_status` `source = 'schwab_futures'` (`ready` while open, `waiting` while closed, rechecked every 5 min so it stays inside the API's 600 s freshness limit, `error`/`stopped`; the API maps it to service `futures-us`). The futures sources are unregistered (no `bindings.yaml` entries) and reuse the `ref.listings` binding's credential instance; the separate process does not coordinate pacing with `ingest-us`. Apply `wave_15_schema_futures_quotes` before the first deploy. **Collection plan (F-045):** every run records `metadata_json["config"]`: the collector's `minute_universe`, `minute_tier_size`, `live_interval_s` and `schwab_min_request_interval_s`; universe-us's `provider`, `indexes`, `daily_source`, `refresh_interval_minutes`, `max_unvalidated`, `sector_provider`, `shares_outstanding` and `extra_symbols` (count); futures-us's `roots`, `contracts` and `interval_s`. `universe_id` values: `us_live` and `us_recovery_1min` record `us_liquid_250` (before F-045 they recorded the leftover default `pilot`); daily recovery records the published membership name (`us_configured`); futures runs record `us_futures`; named-universe mode records `--universe`. The live 1-minute sweep covers only the minute tier, not the whole universe. **Fundamentals (F-052, [ADR-0019](../../docs/decisions/0019-vendor-abstraction-for-fundamentals-and-research.md)):** service `fundamentals-us` runs `fundamentals --daemon` ([fundamentals.py](src/factorlab/components/ingest_us/fundamentals.py), which is `US_PROFILE` plus `main()` over the shared cycle in `factorlab.orchestration.fundamentals`; 768m): at start, then daily after 03:30 UTC. Each cycle reads the coverage list (`configs/research/coverage.yaml`: `holding`, `watchlist`; later `universe:<id>`) through `CoverageReader`, maps US symbols to CIKs with the binding provider's `IssuerIdentifierSource`, links each CIK nothing links yet to its covered listing's entity (`link_issuers`; skipped when that filer's covered listings disagree), so a ticker held under two identities is not parked, fetches never-stored filers plus stored ones whose `changed_since` reports a newer statements filing than their own newest stored filing (one call per distinct watermark) through the one primary `fundamentals.filings` binding (pipeline `fundamentals.filings:edgar`; one run every cycle, zero units on a quiet day), then standardizes the fetched entities with the source taxonomy's `ConceptMapper` and writes only knowledge newer than the last standardized row (`derived.computations` dataset `fundamentals.standardized`). `--rebuild` refetches and restandardizes everything. `EDGAR_USER_AGENT` (SEC contact; listed as a secret, but production passes it as an environment variable from `production.env`; missing → `fundamentals_auth` monitor error, nothing fetched). Before the first deploy: apply Wave 18 and run the fundamentals repartition ([runbook](../../docs/operations/clickhouse-memory.md)). **Earnings and estimates (F-053):** each `fundamentals-us` cycle then runs every primary/secondary binding of `fundamentals.earnings_events` and `fundamentals.estimates` (today edgar 8-K releases; Finnhub is pending recorded fixtures) over the same covered CIKs (`earnings_bindings`, `collect`); a failing binding is reported as monitor error `earnings_run_failed` and does not stop the others. Apply `wave_19_schema_earnings_estimates` before the first deploy.
