# factorlab-ingest

> Provider-agnostic ingestion SDK: the provider contract, dataset catalogue, error taxonomy, registry, bindings and the engine that runs a source into a sink.

## Purpose

The contract layer between providers (`providers/*`, packages `factorlab.sources.*`)
and the DB service (`factorlab-storage`). Providers implement datasets defined here;
sinks implement the protocols defined here; the engine joins them without knowing
either side. Design: [07-ingestion-provider-abstraction.md](../../docs/architecture/07-ingestion-provider-abstraction.md).
Layer: `LIBRARY_LAYERS["ingest"] = {"core", "calendars", "runtime"}`
([test_boundaries.py](../../tests/architecture/test_boundaries.py)); today it imports only core.

## Owns and does not own

- Owns: `RawCapture`, `Provenance`, `RunContext`, `ingestion_run`, `run_provider`,
  `NullProviderStorage` ([provider.py](src/factorlab/ingest/provider.py)); the
  `DATASETS` catalogue, record/request types and sink protocols
  ([datasets/](src/factorlab/ingest/datasets/__init__.py)); the read ports
  ([ports.py](src/factorlab/ingest/datasets/ports.py)); errors
  ([errors.py](src/factorlab/ingest/errors.py)) and HTTP mapping
  ([transport.py](src/factorlab/ingest/transport.py)); the registry
  ([registry.py](src/factorlab/ingest/registry.py)); bindings and provider settings
  ([bindings.py](src/factorlab/ingest/bindings.py)); the engine
  ([engine.py](src/factorlab/ingest/engine.py)); `InMemorySink`
  ([memory.py](src/factorlab/ingest/memory.py)); `SlidingWindowLimiter`,
  `diff_snapshot`, ISIN/CUSIP and legislator name keys, URL/error redaction.
- Does not own: concrete providers (`providers/*`), ClickHouse sinks and UUID minting
  (`factorlab-storage`, rule R5 of doc 07), the CLI and daemon loop
  (`factorlab-orchestration`), which providers a component ships (its `providers.py`).

## Entry points

None (library). Main calls: `register_source(cls)` (from a provider's `__init__`),
`load_providers(names)`, `source_for(binding)`, `load_bindings(path=None)`,
`validate_bindings(bindings, REGISTRY)`, `run_binding(binding, adapter, sink, request)`,
`replay(...)`, `bar_request(...)`, `reference_request(...)`, `source_priority_rows(bindings)`.

`collect_binding(ctx, binding, adapter, sink, request)` composes dependent datasets
inside one parent run, retaining each binding's source and prefixed unit outcomes.
It avoids nested storage runs and closes adapters after collection.
Political readers can constrain newest filings by `filing_year` before limiting.

## Configuration and secrets

| Setting | Env / secret name | Default | Notes |
|---|---|---|---|
| Bindings file | via `FACTORLAB_CONFIG_DIR` / `FACTORLAB_HOME` | `<config_dir>/ingestion/bindings.yaml` | [bindings.yaml](../../configs/ingestion/bindings.yaml) |
| Provider settings | same | `<config_dir>/sources/<provider>.yaml` | `instances.<name>` blocks deep-merge over the base |

No environment reads and no secrets here. Provider YAML holds secret *names* only
(e.g. `token_env`); providers resolve them with `factorlab.core.secrets.get_secret`.

## Data

**Shared profiles:** `profiles.py` defines stable application user IDs and validated broker account ownership contracts; profiles are organizational records, not logins or `ref.entities` people.

Defines, but does not write, the dataset ids and their tables: `ref.listings`,
`ref.contracts`, `ref.universe_membership`, `ref.legislators`,
`alt.political_filings`, `alt.political_trades`, `fundamentals.filings`,
`broker.snapshot`, `broker.flex_activity` (which also carries `AccountStateRow`), `market.bars`, `market.futures_contract_bars`, `market.futures_quotes` (see
`DatasetSpec.tables`). Frozen strings it produces:

- `Binding.source_name`: the provider name (`upstox`, `schwab`, ...), or
  `<provider>:shadow` for a `shadow` binding.
- `Binding.pipeline`: `<dataset>[.<resolution>]:<instance>`, e.g. `market.bars.1min:upstox`.
- `FetchUnit.source_channel` must equal the instance name or start with `<instance>:`.
- Run statuses `success`, `partial`, `failed`, `cancelled`; reference modes
  `authoritative`, `alias_only`, `resolve_only`; roles `primary`, `secondary`,
  `shadow`, `disabled`.

## Dependencies and contracts

- Workspace: `factorlab-core`. Third party: `pydantic>=2.5`, `pyyaml>=6.0`.
- `DatasetSource`: `plan` pure, `fetch` impure returning one `RawCapture` (body bytes,
  tz-aware `fetched_at`), `normalize` pure and offline (doc 07 R7).
- Sinks: one write method per dataset (`DatasetSpec.sink_method`) taking
  `rows, *, provenance` and returning `WriteResult`; writes need an open run whose id
  equals `provenance.ingest_run_id`.
- Engine policy: `RateLimited` sleeps `retry_after` (capped at 60 s) and retries once;
  `TransientError` retries twice with backoff; `AuthRequired`/`QuotaExhausted` fail
  the rest of the instance's units; other errors fail only that unit.
- Bindings load checks: known dataset, resolution present iff required, unique
  instance per key, one `primary` per key, distinct priorities for readable
  source-keyed bindings. `for_providers` narrows to what a component ships.

## Observability

`ingestion_run` wraps a run in `log_context(run_id=..., pipeline=..., source=...)`, so
every line carries the `meta.ingestion_runs.run_id`; failed units log a warning with a
redacted error. Follow a run with the
[factorlab-logs](../../.claude/skills/factorlab-logs/SKILL.md) skill and its row with
[factorlab-clickhouse](../../.claude/skills/factorlab-clickhouse/SKILL.md).

## Tests

`uv run pytest libs/ingest` (provider contract, datasets, bindings, engine policy,
security, universe diff). Providers run the source conformance suite from
`factorlab-testkit`; boundaries in `uv run pytest tests/architecture`.

## Release and rollback

Never released alone. Components whose closure includes it
([affected.py](../../tools/affected.py)): `ingest-broker`, `ingest-india`,
`ingest-political`, `ingest-us` (all `rollback: writer`). Roll back by redeploying
their previous tags; the library version is not tagged.

## Pitfalls

- Maintained collectors select primary bindings explicitly; optional comparisons
  remain shadow bindings. Verify installed image revisions before assuming a cutover.
- A shadow of a dataset that is not `source_keyed` (everything except the two bar
  datasets) fetches, archives and normalizes but writes nothing (`counts_only`).
- `CONFIGS_DIR` / `BINDINGS_PATH` are resolved at import; set env vars first.
- Adding a dataset means a `DatasetSpec` here plus a sink in storage; the engine
  itself never needs a provider import (R4; `test_new_ingestion_layers_are_clean`).

**UDP service monitoring:** `RunContext.fail_unit` reports redacted failures through runtime monitoring, using classify() codes; transient/rate/normalization failures warn, other failures error. Both successful and failed units tick rate-limited progress heartbeats. Runtime is now a declared dependency and allowed lower library layer.

Dataset collection checks cancellation before each fetch. PartialNormalizationError
preserves usable rows while recording a unit failure. Completeness remains explicit.
Authoritative universe snapshots with unresolved members fail their unit and leave
existing membership intact; shadow comparisons retain resolution counts.

**Classification datasets (F-042):**

- `ref.security_sectors` (`SectorRecord`, sink `write_sectors`) holds complete snapshots
  per classification. They are diffed by the pure `diff_sectors` into effective-dated
  rows, and a snapshot that changes more than 20% of assignments is refused.
- `fundamentals.shares_outstanding` (`SharesOutstandingRecord`, sink
  `write_shares_outstanding`) is source-keyed.
- Both live in [datasets/classification.py](src/factorlab/ingest/datasets/classification.py).
  `InMemorySink` implements both, and also `sector_on`.

**US futures (F-043):** `market.futures_quotes` (`ContractQuoteRecord`, sink
`write_contract_quotes`, source-keyed) takes a `ReferenceRequest` whose
`params.contracts` names the contracts. `observed_at` is the vendor quote time.
`FUTURE_PRODUCT_TYPES` adds `commodity_future`, `rate_future` and `fx_future`, which are
valid for both listings and contracts. `InMemorySink.resolve_contract` resolves contracts
by alias.

**Run config (F-045):** `ingestion_run(..., config=)` and `run_provider(..., config=)` record the settings a run actually used as `metadata_json["config"]`; build it with `run_config(**values)` (drops `None`; values are scalars or string/int lists). The hub's collection plan reads it. Pass what the run used, never a re-read of the environment.

**Capability ABCs (F-052, [ADR-0019](../../docs/decisions/0019-vendor-abstraction-for-fundamentals-and-research.md)):** `DatasetSpec.capability` names the ABC a dataset's sources must subclass; `register()` refuses a source that does not, or that is still abstract. `fundamentals.filings` requires `FinancialStatementsSource` (`plan`, `fetch`, `normalize`, `changed_since`, `taxonomies`). `IssuerIdentifierSource.lookup(symbols)` maps tickers to `CompanyRef`s. `CompanyRef(id, ticker, country_code, scheme)`: `scheme` is `cik` (default; up to 10 digits, `padded` = zero-filled to 10) or `isin` (12 chars with a valid ISO 6166 check digit, `padded` = upper case); the read-only `cik` property raises for an ISIN ref. Conformance `requests.json` may name a company by `cik` or `id`. `FundamentalFilingRecord.accepted_at` is optional (aware UTC); `None` means the feed does not know it.

**Earnings and estimates (F-053):** [datasets/earnings.py](src/factorlab/ingest/datasets/earnings.py): records `EarningsEventRecord` and `EstimateRecord`, ABCs `EarningsEventsSource` and `EstimatesSource` (datasets `fundamentals.earnings_events` and `fundamentals.estimates`, `CompanyRequest`, source-keyed), sink protocols `EarningsSink` / `EstimatesSink`, and the snapshot rules every sink shares: `snapshot_key`, `snapshot_values` (non-None, not `unknown`), `says_nothing_new` (Decimals compared at 4 dp) and `merged` (state overlaid with the new row). `InMemorySink` implements both.

**Shareholding and corporate actions (F-056):** [datasets/shareholding.py](src/factorlab/ingest/datasets/shareholding.py) `ShareholdingRecord` (issuer, `period_end`, `category`, `observed_at`, `percent` 0–100, `shares`, `holders`, `pledged_percent`, `filing_key`, `revised`), ABC `ShareholdingSource` (dataset `fundamentals.shareholding`, table `fundamentals.shareholding_patterns`, source-keyed) and `ShareholdingSink`; [datasets/corporate_actions.py](src/factorlab/ingest/datasets/corporate_actions.py) `CorporateActionRecord` (security `InstrumentRef` with ISIN, `action_key`, `action_type`, `ex_date`, `observed_at`, record/payable/announcement dates, `split_from`/`split_to`, `cash_amount`, `currency`, `notes`), ABC `CorporateActionsSource` (dataset `ref.corporate_actions`) and `CorporateActionsSink`. Both take a `CompanyRequest` and need no alias. `InMemorySink` implements both (issuer target; listing resolution, else parked).
