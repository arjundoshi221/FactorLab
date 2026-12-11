"""Dataset catalogue: one contract per canonical data product (docs/architecture/07 §4).

A dataset fixes its request type, record types, sink protocol and the one
sink method the engine calls. Providers implement datasets; they never define
them. Adding an entry here is the only change that needs DB-service work.
"""

from __future__ import annotations

from dataclasses import dataclass

from factorlab.ingest.datasets.broker import (
    AccountStateRow,
    BrokerSink,
    CashFlowRecord,
    ExecutionRecord,
    OpenOrderSnapshot,
    OrderEventRecord,
    PositionSnapshot,
    SnapshotRequest,
    StatementRow,
)
from factorlab.ingest.datasets.classification import (
    SectorRecord,
    SectorSink,
    SharesOutstandingRecord,
    SharesOutstandingSink,
)
from factorlab.ingest.datasets.common import (
    RESOLUTIONS,
    Capabilities,
    DatasetSource,
    EntityRef,
    FetchUnit,
    InstrumentRef,
    WriteResult,
)
from factorlab.ingest.datasets.corporate_actions import (
    CorporateActionRecord,
    CorporateActionsSink,
    CorporateActionsSource,
)
from factorlab.ingest.datasets.earnings import (
    EarningsEventRecord,
    EarningsEventsSource,
    EarningsSink,
    EstimateRecord,
    EstimatesSink,
    EstimatesSource,
)
from factorlab.ingest.datasets.fundamentals import (
    CompanyRequest,
    FinancialStatementsSource,
    FundamentalFilingRecord,
    FundamentalsSink,
    LineItemRecord,
)
from factorlab.ingest.datasets.market import (
    BarRecord,
    BarRequest,
    BarSink,
    ContractBarRecord,
    ContractBarSink,
    ContractQuoteRecord,
    ContractQuoteSink,
    SeriesWindow,
)
from factorlab.ingest.datasets.political import (
    CommitteeRecord,
    FilingsRequest,
    LegislatorRecord,
    LegislatorSink,
    MembershipRecord,
    PoliticalFilingRecord,
    PoliticalFilingSink,
    PoliticalTradeRecord,
    PoliticalTradeSink,
)
from factorlab.ingest.datasets.reference import (
    ContractRecord,
    ContractSink,
    InstrumentRecord,
    InstrumentSink,
    ReferenceRequest,
)
from factorlab.ingest.datasets.shareholding import (
    ShareholdingRecord,
    ShareholdingSink,
    ShareholdingSource,
)
from factorlab.ingest.datasets.universe import (
    ConstituentRecord,
    UniverseReader,
    UniverseSink,
)


@dataclass(frozen=True, slots=True)
class DatasetSpec:
    id: str
    tables: tuple[str, ...]
    request_type: type
    record_types: tuple[type, ...]
    sink_protocol: type
    sink_method: str
    has_resolution: bool = False
    reference: bool = False  # reference datasets may mint identity (primary bindings only)
    requires_alias: bool = True  # records must carry the provider's own identifier
    # `source` is part of every target table's sort key, so providers' rows coexist.
    # Shadow bindings of datasets without it normalize and count but never write.
    source_keyed: bool = False
    # The abstract capability class every source of this dataset must subclass
    # (ADR-0019); None for datasets that predate the capability layer.
    capability: type | None = None


DATASETS: dict[str, DatasetSpec] = {
    spec.id: spec
    for spec in (
        DatasetSpec(
            id="ref.listings",
            tables=("ref.entities", "ref.securities", "ref.listings", "ref.identifier_aliases"),
            request_type=ReferenceRequest,
            record_types=(InstrumentRecord,),
            sink_protocol=InstrumentSink,
            sink_method="upsert_instruments",
            reference=True,
        ),
        DatasetSpec(
            id="ref.contracts",
            tables=("ref.contracts", "ref.identifier_aliases"),
            request_type=ReferenceRequest,
            record_types=(ContractRecord,),
            sink_protocol=ContractSink,
            sink_method="upsert_contracts",
            reference=True,
        ),
        DatasetSpec(
            id="ref.universe_membership",
            tables=("ref.universes", "ref.universe_membership"),
            request_type=ReferenceRequest,
            record_types=(ConstituentRecord,),
            sink_protocol=UniverseSink,
            sink_method="write_constituents",
            reference=True,
            requires_alias=False,  # constituent lists are often bare tickers
        ),
        DatasetSpec(
            id="ref.security_sectors",
            tables=("ref.security_sector_history", "ref.sectors"),
            request_type=ReferenceRequest,
            record_types=(SectorRecord,),
            sink_protocol=SectorSink,
            sink_method="write_sectors",
            reference=True,
            requires_alias=False,  # holdings files carry bare tickers
        ),
        DatasetSpec(
            id="fundamentals.shares_outstanding",
            tables=("fundamentals.shares_outstanding",),
            request_type=ReferenceRequest,
            record_types=(SharesOutstandingRecord,),
            sink_protocol=SharesOutstandingSink,
            sink_method="write_shares_outstanding",
            source_keyed=True,
        ),
        DatasetSpec(
            id="ref.legislators",
            tables=(
                "ref.entities",
                "ref.identifier_aliases",
                "ref.legislator_terms",
                "alt.political_committees",
                "alt.political_committee_memberships",
            ),
            request_type=ReferenceRequest,
            record_types=(LegislatorRecord, CommitteeRecord, MembershipRecord),
            sink_protocol=LegislatorSink,
            sink_method="write_legislators",
            reference=True,
            requires_alias=False,  # keyed by EntityRef (bioguide), not InstrumentRef
        ),
        DatasetSpec(
            id="alt.political_filings",
            tables=("alt.political_filings",),
            request_type=ReferenceRequest,
            record_types=(PoliticalFilingRecord,),
            sink_protocol=PoliticalFilingSink,
            sink_method="write_political_filings",
            requires_alias=False,
        ),
        DatasetSpec(
            id="alt.political_trades",
            tables=("alt.political_trades", "alt.political_filings"),
            request_type=FilingsRequest,
            record_types=(PoliticalTradeRecord,),
            sink_protocol=PoliticalTradeSink,
            sink_method="write_political_trades",
            requires_alias=False,  # tickers from filings are bare, resolved point-in-time
        ),
        DatasetSpec(
            id="fundamentals.filings",
            tables=("fundamentals.filings", "fundamentals.line_items"),
            request_type=CompanyRequest,
            record_types=(FundamentalFilingRecord, LineItemRecord),
            sink_protocol=FundamentalsSink,
            sink_method="write_fundamentals",
            requires_alias=False,  # issuers are EntityRefs (CIK), resolved by the DB service
            capability=FinancialStatementsSource,
        ),
        DatasetSpec(
            id="fundamentals.earnings_events",
            tables=("fundamentals.earnings_events",),
            request_type=CompanyRequest,
            record_types=(EarningsEventRecord,),
            sink_protocol=EarningsSink,
            sink_method="write_earnings_events",
            requires_alias=False,  # issuers are EntityRefs (CIK), resolved by the DB service
            source_keyed=True,  # each source's snapshots sit side by side
            capability=EarningsEventsSource,
        ),
        DatasetSpec(
            id="fundamentals.estimates",
            tables=("fundamentals.estimates",),
            request_type=CompanyRequest,
            record_types=(EstimateRecord,),
            sink_protocol=EstimatesSink,
            sink_method="write_estimates",
            requires_alias=False,
            source_keyed=True,
            capability=EstimatesSource,
        ),
        DatasetSpec(
            id="fundamentals.shareholding",
            tables=("fundamentals.shareholding_patterns",),
            request_type=CompanyRequest,
            record_types=(ShareholdingRecord,),
            sink_protocol=ShareholdingSink,
            sink_method="write_shareholding",
            requires_alias=False,  # issuers are EntityRefs (ISIN), resolved by the DB service
            source_keyed=True,
            capability=ShareholdingSource,
        ),
        DatasetSpec(
            id="ref.corporate_actions",
            tables=("ref.corporate_actions",),
            request_type=CompanyRequest,
            record_types=(CorporateActionRecord,),
            sink_protocol=CorporateActionsSink,
            sink_method="write_corporate_actions",
            requires_alias=False,  # securities resolve by ISIN
            capability=CorporateActionsSource,
        ),
        DatasetSpec(
            id="broker.snapshot",
            tables=(
                "broker.positions_snapshot",
                "broker.account_state_snapshot",
                "broker.executions",
                "broker.open_orders_snapshot",
            ),
            request_type=SnapshotRequest,
            record_types=(PositionSnapshot, AccountStateRow, ExecutionRecord, OpenOrderSnapshot),
            sink_protocol=BrokerSink,
            sink_method="write_snapshot",
            requires_alias=False,  # rows carry broker_code + vendor_id, resolved in the DB service
        ),
        DatasetSpec(
            # Broker statements (IBKR Flex): fills, filled orders, cash movements, end-of-day
            # positions, and every statement row kept whole in broker.statement_rows. The
            # instruments the statement describes (ISIN, exchange) are linked to FactorLab
            # listings first (minted when new), so every broker fact resolves.
            id="broker.flex_activity",
            tables=(
                "ref.listings",
                "ref.identifier_aliases",
                "broker.executions",
                "broker.order_events",
                "broker.cash_flows",
                "broker.positions_snapshot",
                "broker.account_state_snapshot",
                "broker.statement_rows",
            ),
            request_type=SnapshotRequest,
            record_types=(
                ExecutionRecord,
                OrderEventRecord,
                CashFlowRecord,
                PositionSnapshot,
                AccountStateRow,
                StatementRow,
                InstrumentRecord,
            ),
            sink_protocol=BrokerSink,
            sink_method="write_snapshot",
            requires_alias=False,
        ),
        DatasetSpec(
            id="market.bars",
            tables=("market.bars",),
            request_type=BarRequest,
            record_types=(BarRecord,),
            sink_protocol=BarSink,
            sink_method="write_bars",
            has_resolution=True,
            source_keyed=True,
        ),
        DatasetSpec(
            id="market.futures_contract_bars",
            tables=("market.futures_contract_bars",),
            request_type=BarRequest,
            record_types=(ContractBarRecord,),
            sink_protocol=ContractBarSink,
            sink_method="write_contract_bars",
            has_resolution=True,
            source_keyed=True,
        ),
        DatasetSpec(
            id="market.futures_quotes",
            tables=("market.futures_quotes",),
            # params.symbols names the contracts to quote; quotes need no window.
            request_type=ReferenceRequest,
            record_types=(ContractQuoteRecord,),
            sink_protocol=ContractQuoteSink,
            sink_method="write_contract_quotes",
            source_keyed=True,
        ),
    )
}


def dataset(dataset_id: str) -> DatasetSpec:
    try:
        return DATASETS[dataset_id]
    except KeyError:
        raise KeyError(f"unknown dataset {dataset_id!r}; known: {sorted(DATASETS)}") from None


__all__ = [
    "DATASETS",
    "RESOLUTIONS",
    "AccountStateRow",
    "BarRecord",
    "BarRequest",
    "BarSink",
    "BrokerSink",
    "Capabilities",
    "CashFlowRecord",
    "ConstituentRecord",
    "ContractBarRecord",
    "ContractBarSink",
    "ContractQuoteRecord",
    "ContractQuoteSink",
    "ContractRecord",
    "ContractSink",
    "CorporateActionRecord",
    "CorporateActionsSink",
    "CorporateActionsSource",
    "DatasetSource",
    "DatasetSpec",
    "EarningsEventRecord",
    "EarningsEventsSource",
    "EarningsSink",
    "EntityRef",
    "EstimateRecord",
    "EstimatesSink",
    "EstimatesSource",
    "ExecutionRecord",
    "FetchUnit",
    "InstrumentRecord",
    "InstrumentRef",
    "InstrumentSink",
    "OpenOrderSnapshot",
    "OrderEventRecord",
    "PositionSnapshot",
    "ReferenceRequest",
    "SectorRecord",
    "SectorSink",
    "SeriesWindow",
    "ShareholdingRecord",
    "ShareholdingSink",
    "ShareholdingSource",
    "SharesOutstandingRecord",
    "SharesOutstandingSink",
    "SnapshotRequest",
    "StatementRow",
    "UniverseReader",
    "UniverseSink",
    "WriteResult",
    "dataset",
]
