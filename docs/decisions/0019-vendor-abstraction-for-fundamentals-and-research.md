---
id: ADR-0019
title: Every fundamentals and research source sits behind an abstract capability class
status: proposed
date: 2026-12-04
status_note: Drafted with F-052..F-055; the first classes land with F-052.
status_confirmed: false
---
# ADR-0019 — Every fundamentals and research source sits behind an abstract capability class

## Context

F-052..F-055 add financial statements, earnings events, estimates, research documents,
LLM summaries and valuation models. The cheap sources we start with (SEC EDGAR, Finnhub's
free tier, reports uploaded by hand, Claude) are not the ones we may end on: EODHD or FMP
for consensus, another LLM, another blob store. The owner's requirement is that swapping a
vendor never touches storage, models, the API or the UI.

[ADR-0011](0011-provider-abstraction.md) already gives ingestion a strict provider
contract: `DatasetSource` (`plan` / `fetch` / `normalize`) in
`libs/ingest/src/factorlab/ingest/datasets/common.py`, vendor-neutral records per dataset,
sink protocols, and `configs/ingestion/bindings.yaml` roles (`primary`, `secondary`,
`shadow`, `disabled`) to pick the vendor. That contract is structural (a `Protocol`) and
generic: nothing says what a "statements source" or an "estimates source" must provide,
and nothing covers the non-ingestion adapters (LLM, blob storage, models).

## Decision

1. **One abstract base class (`abc.ABC`) per capability**, with domain-level abstract
   methods, next to the capability's vendor-neutral records:
   - Ingestion, in `libs/ingest/src/factorlab/ingest/datasets/`:
     `FinancialStatementsSource` (`fundamentals.filings`), `IssuerIdentifierSource`
     (ticker ↔ CIK aliases), `EarningsEventsSource` (`fundamentals.earnings_events`),
     `EstimatesSource` (`fundamentals.estimates`), `ResearchDocumentSource`
     (`research.documents`). Each implements the `DatasetSource` shape, so the engine,
     raw archive, retry policy and run bookkeeping are unchanged.
   - Other adapters, in their owning library: `ConceptMapper` (vendor taxonomy →
     canonical metric) and `FundamentalsReader` in `libs/fundamentals`; `BlobStore` in
     `libs/storage`; `DocumentAnalyzer` (LLM) in `libs/research`; `ValuationModel` in
     `libs/valuation`.
2. **Vendors are subclasses.** Ingestion vendors live in `providers/<vendor>` and are
   chosen by `bindings.yaml`; other adapters are chosen by name in config from a small
   registry in their library.
3. **Downstream code imports only the abstract class and the records.** Standardizer,
   models, API routers and the UI never import a provider package or read a vendor tag.
   The existing boundary tests (`tests/architecture/test_boundaries.py`) keep enforcing
   the import direction.
4. **A conformance suite per ABC** in `factorlab-testkit`, parameterised over every
   registered implementation: `normalize` is pure and offline, records satisfy the
   contract, units and periods are canonical. A new vendor passes it before its binding
   can leave `shadow`.
5. Sinks and read ports stay `Protocol`s, as today; only capability classes are ABCs.

Switching a vendor is therefore: add a subclass and `configs/sources/<vendor>.yaml`, run it
as `shadow`, compare, flip the role to `primary`.

## Consequences

- Vendor lock-in is limited to one provider package per vendor.
- Every new vendor costs a conformance-suite pass and recorded fixtures, which is slower
  than calling an API ad hoc.
- Canonical records must be designed up front (units, period semantics, point-in-time
  stamps), which is the work F-052 does for statements and F-053 for estimates.
- An ABC plus a `Protocol` describe the same shape twice for ingestion; the ABC is the
  domain contract, the protocol is what the engine needs.

## Alternatives considered

- **Protocols only, as for existing datasets.** Structural typing does not stop a vendor
  class from silently missing a domain method (`changed_since`), and the owner asked for
  explicit abstract classes.
- **A vendor SDK wrapper per source with no shared contract.** Fast to start, but every
  swap would ripple into storage and models.
