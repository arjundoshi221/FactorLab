"""Bound array parameters stay under ClickHouse's 128 KiB HTTP form-field limit."""

from datetime import date
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

from factorlab.ingest.datasets import InstrumentRef
from factorlab.storage.sinks.identity import IN_CHUNK, IdentityResolver, in_chunks


class RecordingClient:
    """Answers the resolver's alias and listing queries; records every bound list."""

    def __init__(self) -> None:
        self.bound: list[int] = []

    def query(self, sql: str, parameters: dict) -> SimpleNamespace:
        if "ref.identifier_aliases" in sql:
            values = parameters["values"]
            self.bound.append(len(values))
            return SimpleNamespace(result_rows=[(v, listing(v), date(2026, 1, 1)) for v in values])
        ids = parameters["ids"]
        self.bound.append(len(ids))
        return SimpleNamespace(result_rows=[(i, i, i, "equity", b"US") for i in ids])


def listing(symbol: str):
    return uuid5(NAMESPACE_URL, symbol)


def test_in_chunks_splits_at_the_limit():
    assert [len(c) for c in in_chunks(list(range(2001)))] == [1000, 1000, 1]
    assert list(in_chunks([])) == []


def test_listings_binds_at_most_one_chunk_per_query():
    # 3,400 UUIDs as one array parameter exceeded the limit in production (2026-12-10).
    symbols = [f"S{n:05d}" for n in range(3400)]
    client = RecordingClient()
    found = IdentityResolver(client).listings(
        InstrumentRef("schwab_symbol", s, "", s, "US") for s in symbols
    )
    assert len(found) == len(symbols)
    assert max(client.bound) <= IN_CHUNK
    assert sum(client.bound) == 2 * len(symbols)  # aliases, then listing details
