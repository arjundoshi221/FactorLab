"""NSE filings for Indian listings, relayed from a residential connection (ADR-0021, F-056).

NSE refuses the VPS, so the engine sources here never call it: they read the bundles the
PC relay (:mod:`factorlab.sources.nse.relay`) drops in ``NseSettings.relay_dir``. Serves
``fundamentals.filings``, ``fundamentals.earnings_events``, ``fundamentals.shareholding``
and ``ref.corporate_actions`` (IND); registered with the ingestion engine on import.
"""

from factorlab.ingest.registry import register_source
from factorlab.sources.nse.board_meetings_source import NseBoardMeetings
from factorlab.sources.nse.holdings_source import NseCorporateActions, NseShareholding
from factorlab.sources.nse.settings import NseSettings
from factorlab.sources.nse.statements_source import NseFinancialResults
from factorlab.sources.nse.symbol_map import NseSymbolMap

register_source(NseFinancialResults)
register_source(NseBoardMeetings)
register_source(NseShareholding)
register_source(NseCorporateActions)

__all__ = [
    "NseBoardMeetings",
    "NseCorporateActions",
    "NseFinancialResults",
    "NseSettings",
    "NseShareholding",
    "NseSymbolMap",
]
