# web

> The hub UI (React + Vite) as static files behind non-root nginx on 127.0.0.1:8080.

## Purpose

`web` is the FactorLab hub single-page app, a trading terminal: a cross-asset cockpit, then Data (markets, catalog, schema), Portfolio (accounts, trades, tagged PnL) and Ops (monitoring, pipelines, images). It is a `static` component:
the image `ghcr.io/arjundoshi221/factorlab-web` holds only the built bundle and nginx; all
data comes from the `api` component's `/hub/api/v1/*` routes on the same hostname.

## Owns and does not own

- Owns: everything under [src/](src/) (pages, components, shared fetch helpers, the TypeScript response types), [nginx/nginx.conf](nginx/nginx.conf), the [Dockerfile](Dockerfile) and the compose fragment [deploy/compose.yaml](deploy/compose.yaml).
- Does not own: the JSON API and its models (`api`), edge routing and the Access application (Cloudflare dashboard, see [deploy/edge/README.md](../../deploy/edge/README.md)), the compose base and the `edge` network (`platform`).

## Entry points

- Compose service `web`, profile `web`, network `edge` only (it cannot reach ClickHouse or the writers), published on `127.0.0.1:8080`, `read_only`, `mem_limit: 64m`, user 101.
- nginx: `GET /healthz` returns `{"status":"ok"}`; `/assets/` is cached immutable; every other path falls back to `index.html` (`no-cache`); `^/(hub/api|api)/` and
  `/health`, `/docs`, `/redoc`, `/openapi.json` return 404 so a misrouted API call never
  gets the SPA. `/version.json` carries `{"component":"web","version","commit"}`.
- Client routes (in [App.tsx](src/App.tsx); sidebar groups from [shell/nav.ts](src/shell/nav.ts)): `/` (cockpit), `/ops` (table inventory overview), `/data`, `/data/tables/<db>.<table>`,
  `/data/pipelines`, `/schema`, `/schema/v2`, `/india`, `/india/instruments/<uuid>`, `/us`, `/market-data`,
  `/political`, `/docker-images`, `/roadmap`, `/monitoring`, `/portfolio[/risk|/performance|/trades|/themes|/strategies|/trade-names]`; `/market-data?view=matrix` is the data matrix, `?view=sectors` the by-sector view and `?view=indexes` the indexes dashboard (`/indexes` redirects there) and `?view=futures` the futures view (`/futures` redirects there).
- npm scripts ([package.json](package.json)): `dev` (Vite on 127.0.0.1, proxies `/hub/api`
  to `http://127.0.0.1:8000`), `build` (`tsc -b && vite build`), `test` (`vitest run`).

## Configuration and secrets

| Setting | Env / secret name | Default | Notes |
|---|---|---|---|
| Build version | `VITE_FACTORLAB_VERSION` | `0.0.0-dev` (shown as none) | set from the `VERSION` build arg |
| Build commit | `VITE_FACTORLAB_COMMIT` | `unknown` | set from the `COMMIT` build arg |
| Enable the service | `FACTORLAB_WEB_ENABLED` (in `production.env`) | off | turns on the `web` compose profile |
| Image pin | `FACTORLAB_WEB_IMAGE` | `ghcr.io/arjundoshi221/factorlab-web:unreleased` | written by the deployer to `state/images.env` |

No secrets (`secrets: []`). The browser never sends credentials of its own; Cloudflare
Access cookies do the authentication.

## Data

**Portfolio app:** every `/portfolio*` route is a separate app in [src/portfolio/](src/portfolio/), lazy-loaded as its own chunk by `App.tsx` and rendered in `PortfolioShell` (its own left sidebar, a drawer under 900px, with page links from the `portfolio` section of `nav.ts` that carry `user_id`/`account`, a link back to the terminal, and a dark/light theme toggle remembered in `localStorage`; a render error inside one page shows an error notice with a reload button within the shell instead of blanking the app, and resets on navigation). It does not use `TerminalShell`. [portfolio/theme.css](src/portfolio/theme.css) redefines the shared role tokens under `[data-pf-theme]` (navy dark / light, serif headings, sans tabular figures, rounded cards), so portfolio CSS and the shared charts re-theme through roles alone; the terminal keeps the Bloomberg look. **Risk** (`/portfolio/risk`, `Risk.tsx`, engine `riskModel.ts`): from the account's summary and positions snapshots (each the latest Gateway snapshot or Flex statement close; a Flex balance snapshot carries net liquidation, cash, gross position value, cash per currency and FX, but no margin figures, so margin rows read unavailable), in the base currency (positions converted with Flex `fx_rate_to_base`, else the broker `ExchangeRate`; unconverted currencies are flagged, never guessed): gross, equity, net (long − short, excluding cash equivalents) and beta-adjusted leverage (exposure × 1-year daily beta to SPY, measured in the browser from `/market-data/listings/{id}/prices` in `betas.ts`; positions without history assume 1.0 and are listed, cash equivalents 0; beta-scaled market stress scenarios), margin use, excess liquidity, borrowing and concentration against editable operating targets and hard limits (defaults are proposed governance limits; saved per account in this browser, with the cash-equivalent ETF list), a green/amber/red verdict that is never green on stale, incomplete or unreconciled data, an unreconciled-exposure warning when positions do not sum to `GrossPositionValue`, deployable capacity with the binding constraint, the operating range, and approximate instantaneous stress tests. Unrealized and realized PnL are split: the snapshot card shows unrealized (the broker's account-wide `UnrealizedPnL`, else `$LEDGER-UnrealizedPnL` in `BASE`, else Σ open positions) and realized year to date (Σ `realized_pnl_ytd` of instruments still held; closed-out names are on Themes/Strategies), and the positions table shows both per position; sums are unavailable, never partial, when a position cannot be converted. Every metric (key tiles, leverage ladder, limits table) has an ⓘ button that opens the exact calculation from `explainMetric()` in `riskModel.ts`: formula, each numerator term with its FX rate and beta, the net liquidation denominator, and the unrounded result. **Performance** (`/portfolio/performance`, [Performance.tsx](src/portfolio/Performance.tsx)): one `GET /accounts/{b}/{a}/performance?since=` report per period (URL `period=ytd|1y|all`, default YTD from 1 January New York): summary tiles (closing NAV, net profit after net deposits, TWR with an IBKR match/mismatch note, XIRR, return on capital, financing cost), net liquidation vs capital contributed and cumulative return vs benchmarks (shared `LineChart`; benchmarks in the base currency, the beta-scaled one dashed) with a benchmark table, the attribution as `SignedBars` (IBKR change in NAV or cash records, named in the card), `RiskStatsCard` (annualised volatility, 1-day historical VaR/ES 95% with amounts, maximum and current drawdown, beta and correlation), a monthly table and a folded basis list; API `warnings` show as notices. Risk shows the same `RiskStatsCard` over one year below Leverage. The Risk engine also gives gross-weight concentration (largest, top 3/5, effective holdings 1/Σw²), allocation by asset class (cash equivalents, then `product_type`) and net exposure per currency (positions + signed cash) in a "Concentration & allocation" card, a % gross column next to % NAV, available funds in the snapshot, and stress scenarios for cash equivalents, USD vs base (USD positions and USD cash), the largest sector (Risk always requests `dims=sector`) and a combined shock; shock sizes are editable and saved with the limits. **Overview:** `/portfolio` shows account summary cards (net liquidation leads; then cash, gross, positions, orders) and a PnL split band: unrealized (broker account-wide figure; else, as on a Flex statement, every position's `unrealized_pnl` at its `fx_rate_to_base`/`ExchangeRate`, only when all convert; else base-currency positions) beside realized YTD net of fees from the account's recorded FIFO PnL (`/pnl/themes?since=<1 Jan NY>`, converted to the base currency in [pnlSplit.ts](src/portfolio/pnlSplit.ts); unvalued or unconvertible instruments are named and the figure marked partial, never zero), their sum and a bar of each side's share of absolute PnL, linking to Themes at YTD; then orders beside holdings, on-demand three-tag editors and collapsed activity. `/portfolio/themes`, `/portfolio/strategies`, `/portfolio/trade-names` manage profile catalogs and FIFO stock/ETF PnL in expandable comparison tables, with an All time / YTD toggle (URL `period=ytd`; YTD shows realized, fees and net realized since 1 January New York time, and unrealized as the current open mark) and an Account fees table of Flex fees, commission adjustments and FX conversion commissions kept outside the tag totals; row badges name the worst issue (history incomplete before stale price), groups name the instruments their totals exclude, and charts whose values are all unavailable are hidden; an IBKR column shows IBKR's own net figure per group and holding (title: realized/unrealized split and why it is missing), and a "Reconciliation with IBKR" table lists instruments whose all-time totals differ or cannot be compared, with matches behind "Show matches"; currencies/modes/simulations remain separate with explicit unavailable/stale states. [Feature and UI behavior](../../docs/features/F-036-portfolio-tagging-pnl.md). Profile/account changes clear report data; refreshes preserve drafts and last results. Search/status filters cover the current 50-order page. Navigation preserves profile/account context; all testers share access. Each `TagSelectors` dropdown ends with "+ New <kind>…", which swaps in a name field, POSTs the catalog entry, selects it and refreshes that catalog. `PortfolioUI.tsx` owns shared controls and exact decimal-string formatting; `Portfolio.css` scopes responsive styles. Headline balances use only account-wide metrics in the base currency; unavailable values remain em dashes. **Trade ledger** (F-040): `/portfolio/trades` (`TradeLedger.tsx`) lists every executed order across the profile's accounts with theme/strategy/trade name; filters (account, ticker, listing, tags, tag status, dates) are URL-backed and applied by the API across full history, with status chips showing counts. Inline and bulk tagging reuse `TagSelectors` and the existing assignment PUT (two at a time, at most 200 selected; failures stay selected and are listed). Rows link to the ticker; account pages link to their trades. [F-040](../../docs/features/F-040-trade-ledger.md). **Open & closed trades** (`TradeHistory.tsx`): the Trades page header switches Orders / Open & closed (`?view=positions`; `TradesPage` in `PortfolioApp`); the second view lists round trips from `/portfolio/trades` with URL-backed status chips (`status=open|closed`), the same account/ticker/tag/date filters, a closed-trade results strip per currency (net or realized, win rate) and rows that expand into dates, holding period, size, fees, tags, issues and each fill's open/add/reduce/close role. The Overview account page shows the account's open or closed trades (10, `AccountTrades`) with a link into that view. **Pivot (F-048, F-051):** every portfolio pivot is one shared component in [portfolio/pivot/](src/portfolio/pivot/): `engine.ts` (`pivotMatrix` rows × one column field, `applyFilters`/`applySearch`, `sortNodes` with Unclassified/Untagged last, `formatMeasure`), `fields.ts` (the grouped field catalogue: the three tags, API dimensions from `/portfolio/dimensions` via `dimensionField`, and row fields such as side, currency, account, product type, beta bucket and holding period), `state.ts` (`usePivotState`: URL `group=` rows (`none` = no grouping), `cols=`, `vals=`, `filter=dim:k1,k2;dim2:~` (`~` = Unclassified/Untagged), `q=`, `sort=measure[@col]:desc`; defaults are omitted, older `pivot=`/`rows=attr`/`by=` links map onto it and a layout change resets `offset`), `PivotBar` (rows/columns wells with drag and ‹ › ⇥ × buttons, a searchable field popover, the values picker, filter chips with counts, search, Reset view), `PivotGrid` (treegrid, roving tab stop, sticky header/first column, sections, matrix headers, diverging/magnitude bars, heat tint) and `Pivot` (toolbar, Expand/Collapse all, Exact/Compact and Heatmap remembered in `localStorage` `factorlab.portfolio.pivot`). Each page supplies rows, fields, measures and an `aggregate`; figure rules stay in the page modules (exact `sumDecimals`, unavailable as —, currencies/modes/simulations as separate sections) and only the API dimensions in use are requested with `dims=`. Themes/Strategies/Trade names: [pnlPivot.ts](src/portfolio/pnlPivot.ts) `pnlSections` keeps the API's group totals when the first level is the page's own tag and re-aggregates otherwise. Risk: "Exposure & concentration" over [riskExposure.ts](src/portfolio/riskExposure.ts) slices (positions split across tags by tagged open quantity), default Theme › Sector, single-name limit flags on leaves; the Composition donut follows the first row level. Overview: the Exposure grid over [exposurePivot.ts](src/portfolio/exposurePivot.ts) holdings in the base currency (an unconvertible position makes its totals unavailable); the allocation treemap, Open positions grouping and the account's trades follow the first row level (an API dimension only once every row is labelled), and a tile click filters the pivot. Trades: [tradePivot.tsx](src/portfolio/tradePivot.tsx) pivots the API's `cells` (`cube=true`, every filtered trade/order grouped by all fields before `filter=`), so figures cover full history; the pivot's filters go to the API as `filter=` and narrow the list, and a row's "Show" filters the list to it.

The Docker images page explains the component/service/image relationship, inventory scope,
tag/digest/ID differences, and timestamps (IST). Expandable details expose full identifiers,
allowlisted build labels, container references, service start times and pins, and monolith
release history metadata. Monolith records are distinguished from independent component
deployments. Image sizes count shared layers per image and are not disk usage or reclaimable
space; stopped container references are distinguished from unreferenced images.

None in ClickHouse. It calls, among others, `/hub/api/v1/overview`, `/hub/api/v1/catalog*`,
`/hub/api/v1/schema-map`, `/hub/api/v1/docker-images`, `/hub/api/v1/us/*`,
`/hub/api/v1/india/*`, `/hub/api/v1/market-data/*`, `/hub/api/v1/political/*`. Host path:
`/var/log/factorlab/web` (bind mount for nginx logs).

## Dependencies and contracts

- Runtime: `react`, `react-dom`, `@xyflow/react`, `elkjs`. Dev: Vite 7, TypeScript,
  Vitest 4 (patched mocker), Testing Library, jsdom. Images: `node:22-bookworm-slim` (build) and
  `nginxinc/nginx-unprivileged:1.27-alpine` (runtime).
- Contract: the TypeScript types (`dataTypes.ts`, `indiaTypes.ts`, `usTypes.ts`,
  `politicalTypes.ts`, `schemaTypes.ts`) mirror the `api` response models; change both
  together. Errors surface the API's `detail` string ([shared/api.ts](src/shared/api.ts)).
- Edge contract: tunnel rule 1 sends `^/((hub/api|api)/|(health|docs|redoc|openapi\.json)$)`
  to `:8000`; the catch-all goes to `:8080` ([deploy/edge/README.md](../../deploy/edge/README.md)).

## Observability

- Logs: `/var/log/factorlab/web/access.jsonl` (JSON lines in the Python log shape:
  `component=web`, `service=web`, `logger=nginx.access`, `method`, `route` (no query
  string), `status`, `bytes`, `duration_s`, `request_id` = `cf-ray`) and
  `/var/log/factorlab/web/error.log`; errors also go to Docker's log.
- Read with the `factorlab-logs` skill: `uv run python tools/read_logs.py tail --component web`.
- Health: image `HEALTHCHECK` fetches `http://127.0.0.1:8080/healthz`; the deployer waits
  for Docker `healthy`.

## Tests

Vitest specs sit next to the code (`src/**/*.test.ts(x)`, setup in `src/testSetup.ts`):

```bash
cd components/web && npm ci && npm test && npm run build
```

## Release and rollback

`.\deploy\release.ps1 -Component web [-Bump ...] [-DryRun]` writes the version into
`package.json` and `package-lock.json` (a `static` unit) and pushes `web/vX.Y.Z`.
[component-release.yml](../../.github/workflows/component-release.yml) runs `npm ci`,
`npm test`, `npm run build`, builds and verifies the image (label and user checks), then
`deploy-component.sh web ...` via [_deploy.yml](../../.github/workflows/_deploy.yml).
Rollback class `auto` (restore the previous fragment and pin on failed verification);
manual rollback with [component-rollback.yml](../../.github/workflows/component-rollback.yml).
Rolling the UI back at the edge means pointing the tunnel catch-all at `:8000` again,
which works only while the API runs the monolith image (the legacy `release/*` path that
still runs production until the rollout completes).

## Pitfalls

- **The hub has no in-app login.** Cloudflare Access via the tunnel is its only
  authentication. Never publish `:8080` beyond `127.0.0.1` or route to it except through
  the tunnel.
- Enable `FACTORLAB_WEB_ENABLED=true` before the first release: the manifest does not mark
  `web` as profile-gated, so the deployer's preflight expects the service in the model.
- The CSP is `default-src 'self'` (inline styles allowed): no third-party scripts, fonts
  or API origins without changing both `nginx.conf` blocks.
- Security headers are repeated in `location /` because nginx drops inherited
  `add_header` when a location sets its own.
- `access.jsonl` is rotated with `copytruncate` (nginx keeps the file open); a few lines
  can be lost at rotation.
- `/india/instruments/<id>` expects a UUID; `/data/tables/<name>` must match
  `^[a-z_]+\.[a-z0-9_]+$`, as on the API side.

**UDP service monitoring:** The primary navigation has a visible Monitoring tab at `/monitoring`. Its responsive health overview and service cards show human-readable statuses, last reports, instance uptime and restart counts, with delayed/missing heartbeats first. Scheduled jobs awaiting telemetry explain that their first monitored run has not reported. Selecting a card filters the latest 100 events; service, event type and relative time range filters are applied by the API. Polling runs every 15 seconds with manual refresh, loading states and a checked timestamp. Failed refreshes retain the last successful snapshot; a stale watcher shows the monitor offline banner. Page-specific styles live in `src/pages/Monitoring.css`. **Status verdict:** the page opens with `MonitoringStatus` (`/monitoring/summary`, 30s poll, also refreshed by "Refresh now"): a verdict, problems worst first with links to their evidence, collapsed notes and passing checks. It replaces the summary tiles and top source banners; the section nav is sticky; service/pipeline/coverage cards carry `#service-<id>`, `#pipeline-<id>` and `#coverage-<country>-<source>-<res>` anchors. Source problem/stale/service fields come from the API. [F-038](../../docs/features/F-038-monitoring-status-verdict.md).

The operations grid adds name/ID search and an attention filter (including unregistered senders, unknown telemetry and errors/warnings in the last hour). Cards display hourly error/warning counts, packet gaps, configured deadlines and seven UTC calendar days of stored telemetry from `/monitoring/daily`. Activity strips are not uptime measurements. Daily ingestion cards reuse `/catalog/pipelines`, with rolling 24-hour runs/rows/problems, schedule-aware status, seven-day activity and expandable failed/partial run details. `/monitoring/coverage` supplies latest recorded feed sessions, missing bars, affected series and active listing series with no coverage record. A feed without checks remains visible as unknown coverage. Percentages apply only to recorded checks, not unreported series or entire missing sessions. Coverage/daily/pipeline requests refresh independently every 15s; manual refresh refreshes all, and failed panels retain explicitly stale snapshots. Pipeline data can be cached by the API for 60s. Shared operations UI and polling live in `src/pages/MonitoringOperations.tsx`.

**Collection coverage:** `/market-data?view=collection` switches between US and India and between recent daily collection (last 30 calendar days) and full historical recovery. Both views use the current `meta.expected_series` configuration; a ticker can appear in both because recovery
and daily collection write the same bars. The page searches configured symbols and company
names through `/hub/api/v1/market-data/universe`, shows zero-data tickers, and opens per-ticker
stored coverage and recovery state. List requests are paginated at 50 tickers.
Indian equity and futures series are separate rows even when they share a listing ID.
Selecting a row opens a focused side panel with the provider-to-FactorLab ticker mapping, coverage and recovery details. Escape and the close control return to the universe list. Search accepts either ticker, as well as company names. Future rows label the FactorLab ticker as the underlying and retain their separate contract ID.

**Collection health**: Whether a source is successfully doing its collection work.
It is independent of process heartbeat liveness; a reported source failure remains
prominent even when that service reports on time.

**Error inbox**: A filtered history of grouped service errors/warnings, failed/partial
ingestion runs and current source problems. Its first-seen time and occurrence count
describe the selected history window; a current source status has no invented start
time or occurrence count.

**Recovery evidence**: A successful run of the same pipeline and provider after the
last grouped failure. It supports investigation but does not establish that all
missing data has been repaired; a heartbeat alone supplies no recovery evidence.

**Market Data layout:** one page header, view tabs (All tickers · By sector · Indexes · Futures · Data matrix · Collection coverage) and a shared filter toolbar; shared `md-*` styles live in `src/pages/InstrumentExplorer.css` (prefixed to avoid the global `.instrument-*` India styles). The instrument detail has a Close control that clears `kind`/`id`; on phones the matrix and raw record grids stay scrolling tables instead of the global card layout.

**Instrument explorer:** **All tickers** is the default reference inventory, including inactive/empty listings and contracts. **Collection coverage** retains configured daily/history views. **Direct match** uses the selected canonical ID; security/issuer/underlying context stays separate. **Instrument coverage** means scoped lifetime stored counts, not collection intent. **Investigation candidates** have supporting alias scope/validity but never establish confirmed coverage. **Recorded provenance** follows raw/run/computation IDs; absent evidence remains unavailable. Filters and selection are shareable. [Specification and API contracts](../../docs/features/F-037-instrument-explorer.md). **Data matrix** (F-039): `/market-data?view=matrix` (`DataMatrix.tsx`) shows each ticker against bars per configured feed, futures, issuer-level fundamentals, political trades, holdings, trades and tags. States: up to date, behind, missing, stored (not configured), none, needs tags, unavailable ("?"; never healthy). URL-backed search/country/scope/attention filters; tickers open the F-037 detail, which now starts with an "At a glance" strip; trade/tag cells open the ledger; dataset panels carry `#dataset-<table>` anchors. [F-039](../../docs/features/F-039-ticker-data-matrix.md).

**By sector:** `/market-data?view=sectors` groups listings (not contracts) by current GICS sector from `/market-data/sectors`, with an Unclassified group; the open sector is URL-backed (`sector=<id|none>`) and lazily loads `/instruments?kind=listing&sector=`. The shared `InstrumentTable` (also used by All tickers) shows each instrument's sector.

**Indexes (F-042):** the Market Data **Indexes** tab (`?view=indexes`; `/indexes` redirects there and is no longer in the operations nav) renders `<Indexes embedded />` ([Indexes.tsx](src/pages/Indexes.tsx), `indexTypes.ts`, `Indexes.css`; `embedded` drops its own hero): tracked-index strip; sector heatmap (diverging blue/red, ink text) with cap/equal toggle and ETF/S&P benchmark rows; hand-rolled SVG comparison chart rebased to 100 with crosshair/tooltip (dark categorical slots validated against `#12161b`, ETFs dashed); contributors and largest constituents.

**Futures (F-044):** `/market-data?view=futures` ([Futures.tsx](src/pages/Futures.tsx), `futuresTypes.ts`, `Futures.css`; chart primitives shared from `Indexes.css`) polls `/hub/api/v1/us/futures` every 60s. URL-backed group tabs (`group=index|energy|metals|rates|fx`) and root chips (`root=/ES`); the selected root shows expiry buttons (`contract=/ESZ26`, default the front traded contract) and range buttons (`range=1d|5d|1m|3m|ytd|1y|max`, default `5d`) over a hand-rolled SVG time series of that one contract from `/us/futures/{contract_id}/series` (points at their index so closed sessions leave no gaps; blue when the range ends up, red when down; 1D draws the previous settlement as a dashed reference; intraday ranges poll every 60s), a term-structure curve of every listed contract and a Contango/Backwardation/Flat label from front to back, both at each contract's mark (`markPrice`: with a two-sided quote within 1% of its mid, the last trade inside it, else the mid; otherwise the previous settlement, else the last; so untraded back months still plot and stale prints or junk far-month quotes do not), expiries labelled with four-digit years (`Dec 2026`) and wrapping onto as many rows as a root needs, and the contract table (symbols also select the charted contract; last, bid/ask, change vs previous settlement, volume, OI, quote age; stale rows muted). Failed refreshes keep the last snapshot. [F-044](../../docs/features/F-044-futures-curve-tab.md).

**Collection plan (F-045):** [MonitoringCollection.tsx](src/pages/MonitoringCollection.tsx) is the Monitoring page's "Collection plan" section (nav anchor `#monitoring-collection-title`, row anchors `#collection-<pipeline>`). It shows one table per component from `/hub/api/v1/monitoring/collection-plan`, refreshes every 60 s, and names unavailable observations instead of showing empty columns as clean.

**Terminal shell (F-046):** [shell/](src/shell/) renders a left sidebar (Cockpit, then every Data · Portfolio · Ops page grouped by section from `nav.ts`, exchange clocks and a status light from `/monitoring/summary` every 30s; under 900px a drawer opened from a slim top bar), a quote tape (`/us/indexes`, `/us/futures`, 60s; wrong-shaped payloads ignored), a status line and a Ctrl+K / `/` command bar (pages and `/market-data/instruments` ticker search; `g` then `h`/`d`/`p`/`o`/`m`/`t`); `location.ts` keeps the sidebar's active page in sync with pages' `pushState`. `/` is the cockpit ([Cockpit.tsx](src/pages/Cockpit.tsx): independent index, sector-heat, futures, book, movers, Congress and systems panels) and the former dashboard is `/ops`. Colours, sizes and spacing are tokens in [theme/tokens.css](src/theme/tokens.css) (page CSS uses roles, never raw hex; `--lime` etc. are aliases); [theme/terminal.css](src/theme/terminal.css) holds the shell and `t-*` primitives, `components/ui` adds `PageHeader` (code, title, ⓘ info, tools), `Panel` and `Segmented`, and [shared/charts/](src/shared/charts/) holds Sparkline, AreaChart, Candles, Treemap, Gauge, SignedBars and `heatFill` (charts measure their width so SVG text is 1:1; up/down are green/red plus ▲/▼ and signs, up candles hollow). Book reads `/portfolio/accounts/{broker}/{account}/equity?range=3m|ytd` (base-currency net liquidation; the overview chart also offers 1M/1Y/MAX, and the Indexes comparison chart and the trade ledger's date filter have YTD too); its exposure/unrealized KPIs (here and on `/portfolio`) use the broker's account-wide `GrossPositionValue`/`UnrealizedPnL` in the base currency (the Gateway sends unrealized PnL only as `$LEDGER-UnrealizedPnL` with currency `BASE`; the ledger row labelled with the base currency covers only that currency's positions and is never used), else sum base-currency positions only, else show "—" (never 0 or a cross-currency sum). [F-046](../../docs/features/F-046-terminal-ui.md). **Ticker fundamentals (F-052):** the ticker page ends with a **Fundamentals** panel ([TickerFundamentals.tsx](src/pages/TickerFundamentals.tsx)) over `/market-data/instruments/listing/{id}/fundamentals`: Quarterly / Annual / TTM, a per-period `SignedBars` chart of one metric (revenue, net income, diluted EPS or FCF), and one statement table at a time (Income, Balance sheet, Cash flow) with fiscal column labels; each figure's title names how it was derived. Names outside the coverage list show an explanatory empty state. The panel header's `WatchToggle` shows **Held** for live holdings and adds or removes the listing from the watchlist (`PUT`/`DELETE /market-data/watchlist/{id}`); a new name fills in after the next nightly run. **Indian fundamentals (F-056):** `figure()` shows INR amounts in crore with Indian digit grouping (`3,32,861 cr`) and the footer names the filing source from `mapping` (`ind-as*` → NSE filings). Indian tickers also get an **Ownership & corporate actions** panel ([TickerOwnership.tsx](src/pages/TickerOwnership.tsx)) over `/market-data/instruments/listing/{id}/ownership`: shareholding % by quarter (a revised quarter is starred; its header title gives the dissemination date) and corporate actions (ex-date, type, ₹ per share or split ratio, record date).
