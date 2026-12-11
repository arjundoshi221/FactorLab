# factorlab-fundamentals

> Pure fundamentals standardization: vendor taxonomy concept maps, single-quarter/TTM derivation and point-in-time versioning, plus the FundamentalsReader and CoverageReader ports.

## Purpose

A pure library (no I/O) between statement vendors and everything that uses fundamentals
(F-052, [ADR-0019](../../docs/decisions/0019-vendor-abstraction-for-fundamentals-and-research.md)).
It turns one entity's as-reported facts into canonical metrics (`revenue`, `eps_diluted`,
`cfo`, `total_assets`, ...) on a canonical basis, stamped with the moment each value became
public, so models, the API and later Claude summaries never see a vendor's tags.

## Owns and does not own

- Owns: `ReportedFact` / `StandardizedFact` ([model.py](src/factorlab/fundamentals/model.py));
  the `ConceptMapper` ABC, the `YamlConceptMapper` base (class vars `concepts_file`,
  `default_taxonomy`, `taxonomies`, `version`; shared derivations) and its subclass
  `UsGaapMapper` over [concepts_us_gaap.yaml](src/factorlab/fundamentals/concepts_us_gaap.yaml)
  ([mapper.py](src/factorlab/fundamentals/mapper.py)); fiscal periods and labels
  ([periods.py](src/factorlab/fundamentals/periods.py)); point-in-time history
  ([standardize.py](src/factorlab/fundamentals/standardize.py)); the `FundamentalsReader`
  port ([reader.py](src/factorlab/fundamentals/reader.py)); the coverage-list port
  `CoverageReader` / `CoveragePolicy` ([coverage.py](src/factorlab/fundamentals/coverage.py)).
- Does not own: fetching (statement sources in `providers/*`, ABCs in `factorlab-ingest`),
  storage and the ClickHouse readers (`factorlab-storage` `fundamentals_store.py`),
  scheduling (`ingest-us` `fundamentals-us`), the HTTP view (`api`).

## Entry points

None (library). `UsGaapMapper().map(facts)` (one entity, facts known at one moment);
`standardize_history(facts, mapper, emit_after=None)`; `as_of(history, moment)`;
`mapper_for(taxonomy)` / `register_mapper`; `InMemoryFundamentalsReader`;
`CoveragePolicy.from_yaml(...)`, `merge_members(...)`.

## Configuration and secrets

None. The coverage policy file is `configs/research/coverage.yaml` (read by callers).

## Data

No tables. Derivation methods (frozen strings, stored in `context_ref`): `reported`,
`ytd_difference`, `fy_minus_9m`, `sum_4q`, `formula`. Bases: `quarter`, `annual`, `ttm`,
`instant`. `MAPPING_VERSION` (`us-gaap-1`) is stored with every standardized row; bump it
whenever the concept map or derivation rules change output, then restandardize
(`fundamentals --rebuild`).

## Dependencies and contracts

- Workspace: `factorlab-core`. Third party: `pyyaml`. Layer `{"core"}`.
- `map()` is pure and per entity: the first listed tag wins per period; the dominant ISO
  currency only; weighted share counts are never differenced or summed (`additive: false`);
  formulas fill gaps only (`partial: true` allows missing later terms).
- `standardize_history` replays acceptance moments in order and emits a value when it is
  new, changes, or gains its fiscal label (the first 10-K fixes the fiscal calendar).

## Observability

None (library). Runs are `derived.computations` rows written by the caller.

## Tests

`uv run pytest libs/fundamentals` (a September fiscal year with a year-to-date-only Q3,
Q4 inside the annual figure and a 10-K/A restatement). `test_mapper_golden.py` pins the
standardized history of the EDGAR AAPL fixture; regenerate it (`--write`) only with a
`MAPPING_VERSION` bump.

## Release and rollback

Never released alone; ships in `ingest-us` (writes) and `api` (reads). A change that alters
standardized output needs a `MAPPING_VERSION` bump and a rebuild.

## Pitfalls

- Fiscal years are labelled by the calendar year the fiscal year ends in, except year
  ends in the first week of January, which belong to the year before.
- Quarters filed before the issuer's first 10-K in the history have no fiscal label until
  that 10-K arrives; the relabelled versions are emitted then.
- IFRS filers (20-F / 40-F) produce nothing until an `ifrs-full` mapper is registered.

**Ind-AS (F-056):** `IndAsMapper` (`IND_AS_MAPPING_VERSION = "ind-as-1"`, registered as `ind-as`) over [concepts_ind_as.yaml](src/factorlab/fundamentals/concepts_ind_as.yaml) uses the US canonical metric names plus India-only lines (`other_income`, `exceptional_items`, `pretax_income_before_exceptional`, `share_of_associates_jv`, `net_income_incl_minority`, `total_comprehensive_income`, `capital_work_in_progress`, ...) and bank candidates (`InterestEarned` → revenue). It reads taxonomy `ind-as` (consolidated) when an entity has any consolidated fact, else `ind-as-sa` (standalone) retagged as `ind-as`, never a mix. Its `_calendar` hook (a `YamlConceptMapper` extension point) derives April–March year ends from 6- and 9-month year-to-date periods and extends the latest year end across every year the facts span, so quarters are labelled before the first annual filing. Balance sheets and cash flows are half-yearly in India, so cash flow has no TTM.
