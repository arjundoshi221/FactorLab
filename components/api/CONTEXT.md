# api

> FastAPI read API and hub backend over ClickHouse v2; Cloudflare Access is its only authentication.

## Purpose

The `api` component serves the private hub's JSON API (`/hub/api/v1/*`), the bearer-key
research API (`/api/v1/*`) and `/health`. It reads ClickHouse and the host's Docker
snapshot, and writes profile catalogs/order assignments through storage. Deployable image:
`ghcr.io/arjundoshi221/factorlab-api`, manifest [component.yaml](component.yaml)).

## Owns and does not own

- Owns: HTTP routes in [app.py](src/factorlab/components/api/app.py) and the routers and repositories beside it (catalog, schema map, India, US, political, Docker images), the response models, the bearer check in [auth.py](src/factorlab/components/api/auth.py), and the catalog descriptions (`catalog_descriptions.json`, `catalog_curated.json`).
- Does not own: the UI (`web`; the monolith image still bundles it), ClickHouse and the compose base (`platform`, [deploy/](../../deploy/)), schema DDL and readiness (`schema-migrator` / `libs/schema`), runtime secrets (`secrets-agent`), the tunnel and Access policy (Cloudflare dashboard, [deploy/edge/README.md](../../deploy/edge/README.md)).

## Entry points

- Console script `factorlab-api` ([`__main__.py`](src/factorlab/components/api/__main__.py)): uvicorn on `--host`/`--port` (default `0.0.0.0:8000` in the container), JSON logging, uvicorn access log off.
- Compose service `api` ([deploy/compose.yaml](deploy/compose.yaml)), published on
  `127.0.0.1:8000` only, `read_only`, `mem_limit: 512m`, network `backend`.
- Routes: `GET /health`; `/hub/api/v1/overview`, `/hub/api/v1/catalog`,
  `/hub/api/v1/catalog/pipelines[/{pipeline_id}/runs]`,
  `/hub/api/v1/catalog/tables/{name}[/rows|/rows.csv|/stats|/activity]`,
  `/hub/api/v1/schema-map[/v2]`, `/hub/api/v1/docker-images`,
  `/hub/api/v1/india/*`, `/hub/api/v1/us/*`, `/hub/api/v1/market-data/*`, `/hub/api/v1/political/*`; and
  `/api/v1/india/*`, `/api/v1/us/*`, `/api/v1/political/*` (these require
  `Authorization: Bearer <FACTORLAB_API_KEY>`). FastAPI's `/docs` and `/openapi.json` are on.
- SPA fallbacks (`/`, `/data`, `/schema`, `/india`, `/us`, `/market-data`, `/political`, `/docker-images`,
  `/roadmap`, ...) return `index.html` from `FACTORLAB_WEB_DIST`, or 503 if it is absent.

The private `/hub/api/v1/market-data/universe` routes list active configured US/India tickers and fetch per-ticker stored coverage. Daily reads use a rolling 30-calendar-day window; historical reads use the full stored range. Both resolve membership from
`meta.expected_series` and coverage from canonical bars, with recovery state reported
separately. Search and has-data filters run before pagination. Ticker detail counts missing
market sessions within up to the latest 365 days of its stored range.
Indian futures are keyed by contract ID as well as listing ID so their counts do not
merge with the underlying equity.
Universe rows expose the configured provider symbol and the FactorLab trading symbol from `ref.listings.trading_symbol`; search matches either symbol or the company name. An absent listing leaves the FactorLab symbol unmapped rather than guessing a ticker. For futures this is the underlying listing's symbol; `contract_id` identifies the future.

## Configuration and secrets

| Setting | Env / secret name | Default | Notes |
|---|---|---|---|
| Bind address / port | `FACTORLAB_API_HOST`, `FACTORLAB_API_PORT` | `0.0.0.0`, `8000` | compose publishes loopback only |
| ClickHouse | `CLICKHOUSE_HOST`, `CLICKHOUSE_PORT`, `CLICKHOUSE_DATABASE`, `CLICKHOUSE_USERNAME` | compose: `clickhouse`, `8123`, `default`, `factorlab` | |
| ClickHouse password | secret `CLICKHOUSE_PASSWORD` | - | file in `FACTORLAB_SECRETS_DIR` |
| Bearer key for `/api/v1/*` | secret `FACTORLAB_API_KEY` | - | missing -> 503 on bearer routes |
| Secret directory | `FACTORLAB_SECRETS_DIR` | compose: `/run/secrets/app` | mounts the `political_runtime` tmpfs volume |
| IBKR snapshot slots | `IBKR_SNAPSHOT_TIMES` | `06:00,16:30` | must match `ibkr-snapshot`'s value (production: hourly); drives schedule-aware broker freshness |
| Catalog previews | `FACTORLAB_CATALOG_PREVIEW`, `FACTORLAB_CATALOG_CSV`, `FACTORLAB_CATALOG_CSV_MAX_ROWS`, `FACTORLAB_CATALOG_PREVIEW_DENY` | `on`, `on`, `10000`, empty | set in `production.env`; applied on the next `api` recreate |
| Docker image snapshot | `FACTORLAB_DOCKER_IMAGES_SNAPSHOT` | `/run/docker-images/snapshot.v2.json`, else `snapshot.json` | host dir mounted read-only |
| UI bundle | `FACTORLAB_WEB_DIST` | `<FACTORLAB_HOME>/components/web/dist` | only the monolith image sets it |

Secret resolution is [`factorlab.core.secrets.get_secret`](../../libs/core/src/factorlab/core/secrets.py):
`<NAME>_FILE`, then `FACTORLAB_SECRETS_DIR/<NAME>`, then the environment.

## Data

**Portfolios:** `/hub/api/v1/portfolio/*` adds GET catalogs/orders/pnl/history, POST/PUT catalogs and PUT order assignments. Independent profile tags use forward Wave 13; FIFO stock/ETF PnL is per exact tag triple/currency, with explicit missing-history/mark/cost states. `GET /pnl/{kind}?since=YYYY-MM-DD` (New York trading date; the UI's YTD) windows realized PnL and commissions over full-history FIFO, and its `total` becomes net realized; every PnL response also carries `account_fees` (Flex `broker.cash_flows` types `fee`/`commission`, per account and currency, positive = cost, same window, plus `fx_conversions` = commissions on `forex` fills). `forex` fills never enter tagged PnL. Group totals leave out instruments that cannot be valued, list them in `excluded` and still count their fees; an unknown fill cost (a Gateway fill with commission 0 and no currency counts) makes the group's fees and total unavailable. **IBKR figures and reconciliation** ([portfolio_reconcile.py](src/factorlab/components/api/portfolio_reconcile.py)): rows and groups also carry `ibkr_realized`/`ibkr_unrealized`/`ibkr_total` (Flex `fifoPnlRealized` per fill under the closing order's tags, plus the latest statement's `costBasisMoney` from `broker.statement_rows` valued at the ledger's mark; net of commissions, so no fees are subtracted), and the response adds `reconciliation` (all-time total per account/instrument, ours vs IBKR, which lot matching cannot change) and `statements`. Values stay unavailable (`ibkr_awaiting_statement`) for instruments traded after the latest statement. Flex trade `taxes` (GST on commissions, stamp duty; `statement_rows` by `ibExecID`) count in a row's fees. [Feature](../../docs/features/F-036-portfolio-tagging-pnl.md). **Trade ledger** (`portfolio_ledger.py`, F-040): `GET /hub/api/v1/portfolio/ledger?user_id=` groups the profile's de-duplicated fills (via `Book`) into one row per order with tags, exact-decimal quantity/average price, per-currency commissions and broker-reported realized PnL (null if any fill lacks it). Filters apply across full history before paging; tag-status counts ignore the tag filter. The 20-account and 20,000-fill bounds apply. **Open/closed trades** (`portfolio_trades.py`): `GET /hub/api/v1/portfolio/trades?user_id=&status=all|open|closed` turns the same fills into round trips per account/instrument/currency (flat to flat; a fill crossing zero closes one trade and opens the next, splitting its commission by quantity) with entry/exit averages, FIFO realized within the trade, the open-lot mark from the positions snapshot, fees, net (fees in the trade currency only), return on entry notional, tags of the opening fill (`tags_mixed`) and up to 50 fills with open/add/reduce/close roles. History reconciliation is shared with the PnL engine (`portfolio_pnl.unreconciled`); incomplete history, invalid fills and unsupported instruments make PnL null. Filters (account, symbol, tags, `start`/`end` = active in window) apply before paging; `counts` and the closed-trade `summary` (per currency/mode/simulation) ignore the status filter. Same 20-account/20,000-fill bounds. **Performance** ([portfolio_performance.py](src/factorlab/components/api/portfolio_performance.py)): `GET /hub/api/v1/portfolio/accounts/{b}/{a}/performance?since=YYYY-MM-DD` (default 1 January, New York) returns net profit (closing - opening NAV - net deposits), return on contributed capital, chained daily TWR (deposits at the start of the day), XIRR (days/365), a monthly table, a NAV-vs-contributions series and an attribution that reconciles to net profit (dividends, withholding, interest received/paid, commissions from `broker.executions`, fees, Flex trade taxes; the residual is investment gains incl. FX translation and accrual changes). When IBKR's single-day Flex `ChangeInNAV` rows (`broker.statement_rows`) cover every NAV date up to the last statement, the attribution is IBKR's own lines (MTM, dividends, withholding, accrual changes, interest, commissions, transaction fees = IBKR `transactionTax`, sales tax, FX translation; `other` and `unreconciled` name any gap, `pending` the NAV change after the last statement), `ibkr_twr` chains IBKR's daily `twr` and `financing_cost` = interest + interest-accrual change; otherwise it falls back to cash records. NAV is one base-currency `NetLiquidation` per New York date from Flex closes, with Gateway rows only after the last Flex close; external flows are `broker.cash_flows` deposits/withdrawals (its `currency` is `FixedString(3)` and arrives as bytes). Non-base amounts convert at the Flex row's `fxRateToBase`, else the daily Flex `ConversionRates` (then the Gateway `ExchangeRate`) on or before the date, else the next later one (flagged); unconvertible amounts are left out and named in `warnings`. When no NAV exists before `since` and no deposit funds the account inside the window, the period starts at the first recorded close (the opening balance is not profit). The response also carries `risk` and `benchmarks` ([portfolio_analytics.py](src/factorlab/components/api/portfolio_analytics.py)): sample volatility of daily TWR returns (x sqrt 252), historical 1-day VaR/ES 95% (linear-interpolated 5th percentile) with amounts at the closing NAV (20+ days), maximum/current drawdown on the TWR index, beta/correlation against the first benchmark; benchmarks (`BENCHMARKS`) are Schwab daily closes via `IndexRepository.tracked`: S&P 500 (`SPY`, falling back to `$SPX` until SPY's history covers the period), global equity (`VT`), equal-weight S&P (`RSP`) and cash (`BOXX`, which accrues, so its price is a total return; equity ETFs are price series because distributions are not ingested), valued on the NAV dates in the base currency, plus `risk_matched` (beta x the first equity benchmark's daily return, compounded; cash never sets beta). The symbols are `extra_symbols` in `/etc/factorlab/us-universe.yaml`. A failed benchmark read adds a warning, never fails the report. **Flex sync** ([flex_sync.py](src/factorlab/components/api/flex_sync.py)): `POST /hub/api/v1/portfolio/flex/runs` (cross-site guarded) and `GET .../flex/runs/latest` forward to ingest-broker's `ibkr-flex-runner` (`IBKR_FLEX_RUNNER_URL`, default `http://ibkr-flex-runner:8091`, 5 s timeout) and pass its 202/409/429 through; an unreachable runner (`ibkr` profile off) is 503. The api never calls IBKR; like every hub route this is protected only by Cloudflare Access, which is acceptable because Flex is read-only, single-flight and rate-limited. The pipeline card is `broker.flex_activity:ibkr` (service `ibkr-flex-runner`). **Pivot attributes (F-048)** ([portfolio_attributes.py](src/factorlab/components/api/portfolio_attributes.py)): `GET /portfolio/dimensions` lists the attributes with their buckets in display order, a `group` (`Instrument`: `asset_class`, `exchange`; `Classification`: `sector`, `country`, `index`; `Size & style`: `market_cap`, `liquidity`, `volatility`), `ordinal` (true for the size buckets) and a `description`. `dims=sector` on `/accounts/{b}/{a}/positions` and `/pnl/{kind}` adds `attributes.sector = {id, label}` to each position, PnL `details` row and `excluded` row. Resolution: IBKR conid → `ibkr_conid` alias → listing/contract; contract → `ref.contracts.underlying_listing_id`. Sector is the current GICS sector (`current_sector_sql()`); sector SPDR/Invesco EW ETFs map through `catalog_us.yaml`, other ETFs are `etf` "ETF / multi-sector", the rest Unclassified (`id` null). A failed lookup never fails the report: the dimension is listed in `unavailable_dimensions` and left off the rows. (Never select `toString(x) AS x` and filter on `x`: ClickHouse compares the String alias; a test guards this.) Every other attribute classifies the underlying listing too, except `asset_class` (Stock, ETF/ETN, ADR, Option, Future, Bond, Fund, Other from `ref.securities.security_type`, the contract's `ref.contracts.contract_type`, else the broker product type). `exchange` is `ref.listings.exchange_code` named from `ref.exchanges`; `country` the issuer's `ref.entities.country_of_domicile`, else the listing's `country_code`; `index` open `ref.universe_membership` rows (`sp500` → S&P 500, else `r3k_iwv` → Russell 3000 ex-S&P 500, else Not in index); `market_cap` latest `fundamentals.shares_outstanding` (within 400 days) × last `market.bars_best` close (14 days; listing currency) into Mega >200B/Large/Mid/Small/Micro <0.3B, ETFs and funds `etf`; `liquidity` the median close × volume of the last 20 sessions (60 days, ≥15 sessions) into >1B/100M–1B/10–100M/<10M; `volatility` the sample stdev of the last 60 daily log returns × √252 (100 days, ≥40 returns) into <20%/20–35%/35–50%/>50%. Insufficient history is Unclassified. Every lookup names its listings (`listing_id IN`), and bar reads go through `factorlab.storage.v2_us.recent_daily_bars_sql` (shared with `liquid_candidates`) with a calendar-day bound; `resolve()` widens its existing `ref.contracts`/`ref.listings` reads for these fields. Every PnL response also carries `fx_rates` (latest broker `ExchangeRate` per account and currency within 30 days, 1 `currency` = `rate` `base`, plus the base itself) for the UI's display currency. `/ledger` and `/trades` also take `dims=` (rows gain `attributes` and `vendor_id`; `label_rows` resolves each distinct instrument once) and return `pivots[dim]`: buckets in the dimension's order over every filtered row, ignoring the status/tag chip filter and the bucket filter (trades: open/closed counts, the closed `summary` and open unrealized per currency/mode/simulation; orders: counts by tag status). `bucket=sector:<id>` (`sector:` = Unclassified) then keeps one bucket before counts and paging; a failed lookup is in `unavailable_dimensions` and the bucket filter is skipped. A new attribute is one `Attribute` class in `ATTRIBUTES`. Both routes also take `cube=true`, returning `cells` ([portfolio_cube.py](src/factorlab/components/api/portfolio_cube.py)): every filtered trade/order grouped by all pivot fields at once (side, account, holding period for trades, product type, currency, the three tags and the labelled `dims`), with trades' open/closed/valued/win/loss counts and exact realized/net/unrealized per currency, mode and simulation, or orders' counts by tag status; `filter=side:long;sector:45,~` (the web pivot's format, `~` = null) then narrows items, counts and summary but not the cells.
Successful empty snapshots clear holdings; failures retain data. Filtering is not authorization. Tables include `meta.ingestion_runs`, `meta.expected_series`,
`meta.session_coverage`, `meta.source_status`, `meta.recovery_state`,
`meta.schema_migrations`, `market.bars`, `alt.political_*`, `ref.*` and `raw.archive`
metadata (the catalog reads every v2 table it lists). Catalog queries carry `readonly=2`,
`max_execution_time`, row/result/memory limits and `log_comment='hub-catalog:<kind>'`;
at most three preview queries run at once. Host path: `/var/lib/factorlab/docker-images`
(read-only, written by the platform's `factorlab-docker-images` timer).

## Dependencies and contracts

- Workspace: `factorlab-core`, `factorlab-clickhouse`, `factorlab-schema`, `factorlab-storage`, `factorlab-calendars` ([pyproject.toml](pyproject.toml)). Third-party: `fastapi`, `uvicorn[standard]`, `pandas`,
  `pydantic`, `pydantic-settings`, `exchange-calendars`, `tzdata`. `fastapi` and `uvicorn`
  may ship only in this image ([tools/verify_image.py](../../tools/verify_image.py)).
- Contracts: the response models consumed by `web` (`components/web/src/*Types.ts`); route
  paths the tunnel regex and `web` nginx expect (`/hub/api`, `/api`, `/health`, `/docs`,
  `/redoc`, `/openapi.json`); the snapshot schema written by
  [collect-docker-images.py](../../deploy/scripts/collect-docker-images.py); the catalog
  description files must cover the v2 schema ([tests/test_catalog_descriptions.py](../../tests/test_catalog_descriptions.py)).

## Observability

- Logs: `/var/log/factorlab/api/api.jsonl` (`component=api`, `service=api`). Logger
  `factorlab.api.access` writes one line per request with `method`, `route`, `status`,
  `duration_ms` and `request_id` (the `cf-ray` header); `/health` logs at DEBUG.
- Read with the `factorlab-logs` skill ([SKILL.md](../../.claude/skills/factorlab-logs/SKILL.md)):
  `uv run python tools/read_logs.py tail --component api --since 1h`.
- Health: image `HEALTHCHECK` runs `factorlab-healthcheck http http://127.0.0.1:8000/health`;
  the deployer waits for Docker `healthy`. Catalog cost: `system.query_log` rows with
  `log_comment LIKE 'hub-catalog%'` (see [deploy/README.md](../../deploy/README.md#data-catalog)).

## Tests

[tests/](tests/) (`test_api_*.py`), plus [tests/test_docker_images.py](../../tests/test_docker_images.py)
and [tests/test_catalog_descriptions.py](../../tests/test_catalog_descriptions.py):

```bash
uv run pytest components/api
```

## Release and rollback

`.\deploy\release.ps1 -Component api [-Bump patch|minor|major] [-DryRun]` runs
[tools/release.py](../../tools/release.py) `prepare`, then pushes tag `api/vX.Y.Z`, which
starts [component-release.yml](../../.github/workflows/component-release.yml): tag check,
workspace tests, image build/attest/verify, then [_deploy.yml](../../.github/workflows/_deploy.yml)
runs `deploy-component.sh api <version> <image@sha256> <bundle>` on the VPS. Rollback class
`auto`: a failed verification restores the previous fragment and pin
([factorlab_deploy.py](../../deploy/host/factorlab_deploy.py)). Manual rollback:
[component-rollback.yml](../../.github/workflows/component-rollback.yml) with `component=api`.
Until the rollout completes, production still runs the monolith image through `release/*`
tags ([release.yml](../../.github/workflows/release.yml), `deploy-release.sh`).

## Pitfalls

- **The hub has no in-app login.** Cloudflare Access via the tunnel is its only
  authentication; `/hub/api/v1/*` (including CSV export of any table) is unauthenticated in
  the app. Never publish port 8000 beyond `127.0.0.1` or add another route to the origin.
- `/api/v1/*` bearer clients also pass through Access; they need a Service Auth token or
  the SSH tunnel ([deploy/README.md](../../deploy/README.md#edge-access-cloudflare-tunnel-and-access)).
- The component image does not bundle the UI (no `FACTORLAB_WEB_DIST`), so `/` returns 503
  on it. Switch the tunnel catch-all to `web` before or with the first `api/v*` release.
- The FastAPI `version="0.1.0"` in `app.py` is not the release version; build info comes
  from `FACTORLAB_VERSION` / `FACTORLAB_COMMIT`.
- The API mounts `political_runtime`: the agent's healthcheck and this service both depend
  on `FACTORLAB_API_KEY` being rendered there.
- New tables need catalog descriptions, or `tests/test_catalog_descriptions.py` fails
  (`python scripts/generate_catalog_descriptions.py`).

**UDP service monitoring:** `/hub/api/v1/monitoring/services` joins latest ClickHouse statuses with the mounted service registry; `/events` supports service/type/since/limit filters. The API marks monitor offline after 15 seconds without a status update. Its lifespan sends heartbeats and a deliberate stop. No monitor daemon connection is needed for reads. **Status verdict:** `/monitoring/summary` (`monitoring_summary.py`) rolls services, source status, pipelines, coverage feeds and broker snapshots of active non-simulated accounts into linked checks and a verdict (critical, then attention, then unknown, then ok); a failed gatherer is `unknown`, never `ok`; cached 15s. **Schedule-aware freshness** (`source_health.py`): IBKR is stale only when a slot at least 1 h old has no snapshot after it, using `IBKR_SNAPSHOT_TIMES` (default `06:00,16:30`; must match `ibkr-snapshot`, production is hourly). The same rule drives IBKR source status, its pipeline card, portfolio `freshness` and PnL `stale_price`; `waiting` is normal; `ibkr` maps to `ibkr-snapshot`. [F-038](../../docs/features/F-038-monitoring-status-verdict.md).

`/monitoring/daily` counts stored service reports/errors/warnings/restarts/down transitions over seven UTC calendar days, including today, without sampling the event log. `/monitoring/coverage` aggregates the latest recorded session per country/source/resolution within 30 days from `meta.session_coverage FINAL`. It also joins active non-contract listing series from `meta.expected_series FINAL` to checks for that feed's latest recorded date to count unreported series; active feeds without checks are returned with null session/check dates. These reads are bounded and read-only with 5s per-query deadlines. They evaluate recorded checks, not exchange calendars or entirely absent expected sessions; recorded bar percentages cannot establish whole-universe completeness. Failed queries return 503.

**Stored error group**: Repeated reports with the same service, severity, error type
and message, or failed runs with the same pipeline, provider, status and error.
First/last occurrence and counts are scoped to the selected history window.

**Current source problem**: The latest source status is not ready (IBKR `waiting` is normal), or its report is
older than its schedule allows (ten minutes; IBKR follows its snapshot slots). It remains relevant outside the error-history window and has
no inferred first failure time or count.

**Later successful run**: A recorded successful run of the same pipeline and provider
after a group's latest failed run. This is evidence of progress rather than proof of
complete data recovery; historical errors remain visible.

**Instrument explorer:** **All tickers** is the default reference inventory, including inactive/empty listings and contracts, but not listings retired as duplicate identities (`ref.listing_migrations` `duplicate_identity`) or contracts on them; the inventory, sector counts, related instruments and the data matrix all build on `inventory_sql()`. **Collection coverage** retains configured daily/history views. **Direct match** uses the selected canonical ID; security/issuer/underlying context stays separate. **Instrument coverage** means scoped lifetime stored counts, not collection intent. **Investigation candidates** have supporting alias scope/validity but never establish confirmed coverage. **Recorded provenance** follows raw/run/computation IDs; absent evidence remains unavailable. Filters and selection are shareable. [Specification and API contracts](../../docs/features/F-037-instrument-explorer.md). **Data matrix** (`instrument_matrix.py`, F-039): `GET /hub/api/v1/market-data/matrix` returns listings x columns with one set-based query per column group over the page IDs (bars per configured country/source/resolution vs the exchange's latest completed session + 2h grace, futures by underlying, issuer fundamentals, political trades by most specific identity then unresolved filing ticker + country, latest-manifest holdings per account and currency, orders and owner-profile tag status with fills de-duplicated by `argMax(version)`). A failed group is `unavailable`. Attention filters (`bars`, `untagged`) apply before paging; configuration and lagging sets are cached 60s and also feed the monitoring summary's tickers check.

**Indexes (F-042):** [indexes.py](src/factorlab/components/api/indexes.py) under `/hub/api/v1/us`: `GET /indexes` (latest tracked + constructed values and the catalogue), `/indexes/series?codes=` (constructed levels from `derived.index_levels`; tracked Schwab closes via their `schwab_symbol` alias), `/indexes/{code}/constituents`, `/sectors/performance?weighting=ew|cw` (1D-1Y returns for our ew/cw, sector SPDR and Invesco EW ETF, contributors, composite/$SPX/RSP benchmarks). Catalogue from `factorlab-indexes`; SPA fallback `/indexes` (the web app redirects it to `/market-data?view=indexes`).

**Sectors in the inventory:** `/hub/api/v1/market-data/instruments` rows carry `sector_id`/`sector`, the listing's current GICS sector (`ref.security_sector_history` with `effective_to IS NULL`, names from `ref.sectors`); contracts inherit their underlying's, and unclassified is `''`. Filters `sector=<id|none>` and `kind=all|listing|contract` apply before paging. `GET /hub/api/v1/market-data/sectors` (`country` default `US`, `search`, `active`, `configured`) counts listings per sector under the same predicate, with `unclassified` separate. **Pipelines page:** cards come from [catalog_pipelines.py](src/factorlab/components/api/catalog_pipelines.py); every pipeline id a collector passes to `ingestion_run` belongs there (and in `monitoring_errors.PIPELINE_SERVICES`). Run history reads `RUNS_SOURCE` in [catalog.py](src/factorlab/components/api/catalog.py): `meta.ingestion_runs` plus `derived.computations` rows for `derived.index_levels`, shown as `us_index_compute`. Session calendar `GLOBEX` (futures pipelines) uses `factorlab.calendars.globex`, not `exchange_calendars`. **Futures (F-044):** [futures.py](src/factorlab/components/api/futures.py) under `/hub/api/v1/us`: `GET /futures` returns every US futures root (`schwab_symbol` listing aliases starting with `/`, security type `*_future`) with its active, unexpired `ref.contracts` in expiry order and each contract's latest `market.futures_quotes` row from the last 7 days (`argMax` by `observed_at`). `change` is against the quote's settlement (the previous session's), falling back to the last daily `market.futures_contract_bars` close; a quote is `stale` when older than 15 minutes while Globex is open. `group` splits commodities into energy/metals by root. `GET /futures/{contract_id}/series?range=1d|5d|1m|3m|ytd|1y|max` (default `5d`) is one contract's history: `1d`/`5d` take the last trade per 1-/15-minute bucket (`argMax` by `observed_at`, trades only) over the contract's latest 1/5 recorded `trade_date`s within 7/12 days; longer ranges are daily `market.futures_contract_bars` closes since 31/92/366 days before today (NY), `ytd` since 1 January (NY), `max` unbounded. SPA fallback `/futures` (the web app redirects it to `/market-data?view=futures`).

**Collection plan (F-045):** [collection_plan.py](src/factorlab/components/api/collection_plan.py), `GET /hub/api/v1/monitoring/collection-plan`: catalogue pipelines grouped by component (`SERVICE_COMPONENTS`, tested against the manifests) and service. Each row carries the declared `universe`/`resolution`/`schedule`, the Pipelines card's status and last run, the latest run's `universe_id` and `metadata_json["config"]` (`meta.ingestion_runs`, 7 days), the median gap between run starts over 24 h (pipelines without per-symbol runs), and active `meta.expected_series` members per universe. Flags: `universe_mismatch`, `several_universes`, `config_unreported`. Queries are `readonly=2` with 5 s deadlines, and the result is cached for 60 s. A failed observation is named in `unavailable`; a failed catalogue read returns 503. `PipelineInfo` declares `service`, `universe` and `resolution`, and `monitoring_errors.PIPELINE_SERVICES` is derived from it. **MCP server (`mcp` service):** [mcp_server/](src/factorlab/components/api/mcp_server/), console script `factorlab-mcp` (`--transport http` default, or `stdio` on a workstation via `CLICKHOUSE_SSH_*`); compose service `mcp` (profile `mcp`, `FACTORLAB_MCP_ENABLED`) on `127.0.0.1:8300`, public only as `mcp.arjundoshi221.com` behind its own Access app with Managed OAuth ([edge README](../../deploy/edge/README.md#mcp-hostname-read-only-clickhouse-mcp-server)). Stateless JSON Streamable HTTP at `/mcp` plus `/health`; [auth.py](src/factorlab/components/api/mcp_server/auth.py) re-verifies `Cf-Access-Jwt-Assertion` (RS256, team JWKS, AUD) and fails closed, and HTTP refuses to start without `FACTORLAB_MCP_ACCESS_TEAM_DOMAIN`/`_AUD` (dev-only escape: `FACTORLAB_MCP_ALLOW_UNAUTHENTICATED`); Host headers must match `FACTORLAB_MCP_ALLOWED_HOSTS`. Tools: `list_tables`/`describe_table`/`data_freshness` (`CatalogService`), `resolve_instrument`/`get_bars` (`InstrumentRepository`), `portfolio_accounts`/`_snapshot`/`_executions` (`PortfolioRepository`), `run_query` (one SELECT/WITH via `factorlab.clickhouse.validate_select`, at most 1000 rows / 32 KB) and `estimate_query` (`EXPLAIN ESTIMATE`). ClickHouse user `mcp_reader` (secret `CLICKHOUSE_MCP_PASSWORD` in the `mcp_runtime` volume): `readonly=2` with constraints capping memory (1 GB), time (30 s) and scan size, no `raw.*`. Audit: `log_comment='mcp:<tool>:<access email>'` in `system.query_log`, tool calls in `/var/log/factorlab/api/mcp.jsonl`. Per-query settings the reused repositories send (e.g. `max_memory_usage=1e9`) must stay within the `mcp_reader` constraints. The UI trial moves `mcp` with the api image only once the live model has it (`OPTIONAL_SERVICES`, `deploy/testing/ui_test.py`). Tests: [test_mcp_server.py](tests/test_mcp_server.py).
