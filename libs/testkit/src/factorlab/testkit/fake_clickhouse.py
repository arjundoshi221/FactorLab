"""A stateful stand-in for clickhouse-connect used by the sink conformance suite.

It keeps the latest version of each keyed row (``FINAL`` semantics) and
answers exactly the queries ``ClickHouseSinks``/``V2ReferenceWriter`` issue.
An unexpected query fails loudly so the fake cannot silently drift.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any

KEYS = {
    "ref.entities": ("entity_id",),
    "ref.securities": ("security_id",),
    "ref.listings": ("listing_id",),
    "ref.contracts": ("contract_id",),
    "ref.identifier_aliases": ("alias_kind", "alias_value", "target_kind", "target_id"),
    "meta.unresolved_entities": ("source", "alias_kind", "alias_value"),
    "ref.universes": ("universe_id",),
    "ref.universe_membership": ("universe_id", "effective_from", "listing_id"),
    "ref.security_sector_history": ("classification", "listing_id", "effective_from"),
    "ref.sectors": ("classification", "sector_id"),
    "fundamentals.shares_outstanding": ("listing_id", "as_of_date", "source"),
    # Wave 18 sort keys (F-052).
    "fundamentals.filings": ("entity_id", "filing_id"),
    "fundamentals.line_items": (
        "entity_id",
        "tag",
        "period_end",
        "period_start",
        "filing_id",
        "dimensions",
    ),
    "market.futures_quotes": ("country_code", "contract_id", "source", "observed_at"),
    # Wave 19 sort keys (F-053): append-only snapshots.
    "fundamentals.earnings_events": ("entity_id", "source", "event_key", "observed_at"),
    "fundamentals.estimates": (
        "entity_id",
        "metric",
        "estimate_kind",
        "bucket",
        "fiscal_year",
        "fiscal_period",
        "period_end",
        "source",
        "broker",
        "analyst",
        "observed_at",
    ),
    # Wave 20 (F-056) and the wave-01 corporate actions.
    "fundamentals.shareholding_patterns": (
        "entity_id",
        "period_end",
        "category",
        "source",
        "observed_at",
    ),
    "ref.corporate_actions": ("security_id", "ex_date", "action_id"),
    "ref.legislator_terms": ("bioguide_id", "term_start"),
    "alt.political_committees": ("committee_id", "effective_from"),
    "alt.political_committee_memberships": (
        "country_code",
        "congress_number",
        "committee_id",
        "bioguide_id",
        "effective_from",
    ),
    "alt.political_filings": ("country_code", "chamber", "filing_id"),
    # The real sort key: a version with another entity_id is a second row.
    "alt.political_trades": (
        "country_code",
        "chamber",
        "transaction_date",
        "entity_id",
        "political_trade_id",
    ),
}


class Result:
    def __init__(self, rows: list[tuple[Any, ...]], columns: list[str] | None = None) -> None:
        self.result_rows = rows
        self.column_names = columns or []


class FakeClickHouse:
    def __init__(self, exchanges: dict[str, tuple[str, str, str]] | None = None) -> None:
        self.exchanges = exchanges or {"NSE": ("XNSE", "IN", "INR"), "XNAS": ("XNAS", "US", "USD")}
        self.currencies = {currency for _, _, currency in self.exchanges.values()}
        self.tables: dict[str, dict[tuple[Any, ...], dict[str, Any]]] = defaultdict(dict)
        self.log: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.queries: list[str] = []

    # -- writes --------------------------------------------------------------
    def insert(self, table, rows, column_names):
        for row in rows:
            record = dict(zip(column_names, row, strict=True))
            self.log[table].append(record)
            if table in KEYS:
                self.tables[table][tuple(record[k] for k in KEYS[table])] = record

    def command(self, sql: str, parameters: dict[str, Any] | None = None) -> None:
        p = parameters or {}
        self.queries.append(sql)
        if sql.startswith("DELETE FROM alt.political_trades WHERE political_trade_id IN"):
            table = self.tables["alt.political_trades"]
            for key, row in list(table.items()):
                if row["political_trade_id"] in p["ids"] and row["version"] < p["version"]:
                    del table[key]
            return None
        if sql.startswith("DELETE FROM ") and sql.endswith(" IN {ids:Array(UUID)}"):
            # identity_repair.purge_retired_listings
            table, where = sql[len("DELETE FROM ") :].split(" WHERE ", 1)
            column = where.split()[-3]
            kinds = (
                {"listing"}
                if "target_kind = 'listing'" in where
                else {"security", "entity"}
                if "target_kind IN ('security', 'entity')" in where
                else None
            )

            def doomed(row: dict[str, Any]) -> bool:
                return row[column] in p["ids"] and (kinds is None or row["target_kind"] in kinds)

            if table in KEYS:
                for key, row in list(self.tables[table].items()):
                    if doomed(row):
                        del self.tables[table][key]
            else:
                self.log[table] = [row for row in self.log[table] if not doomed(row)]
            return None
        raise AssertionError(f"unexpected command: {sql}")

    def close(self):
        pass

    # -- helpers -------------------------------------------------------------
    def rows(self, table: str) -> list[dict[str, Any]]:
        return list(self.tables[table].values()) if table in KEYS else list(self.log[table])

    def _listing(self, listing_id: Any) -> dict[str, Any] | None:
        return self.tables["ref.listings"].get((listing_id,))

    def _security(self, security_id: Any) -> dict[str, Any] | None:
        return self.tables["ref.securities"].get((security_id,))

    def _scoped(self, listing: dict[str, Any], p: dict[str, Any]) -> bool:
        if "exchange" in p:
            codes = {
                code
                for code, row in self.exchanges.items()
                if code == p["exchange"] or row[0] == p["exchange"]
            }
            return listing["exchange_code"] in codes
        return listing["country_code"] == p["country"]

    def _aliases(self, kind, target_kind):
        return [
            a
            for a in self.rows("ref.identifier_aliases")
            if a["alias_kind"] == kind and a["target_kind"] == target_kind and a["valid_to"] is None
        ]

    # -- reads ---------------------------------------------------------------
    def query(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        column_formats: dict[str, str] | None = None,
    ) -> Result:
        p = parameters or {}
        self.queries.append(sql)
        if "FROM ref.exchanges FINAL" in sql and "FROM ref.listings" not in sql:
            if sql.startswith("SELECT exchange_code, mic"):
                return Result(
                    [
                        (code, *row)
                        for code, row in self.exchanges.items()
                        if row[0] == p["exchange"]
                    ]
                )
            row = self.exchanges.get(p["exchange"])
            return Result([row] if row else [])
        if "FROM ref.currencies FINAL" in sql:
            return Result([(p["currency"],)] if p["currency"] in self.currencies else [])
        if sql.startswith("SELECT first_seen, last_seen, legal_name FROM ref.entities"):
            row = self.tables["ref.entities"].get((p["id"],))
            return Result([(row["first_seen"], row["last_seen"], row["legal_name"])] if row else [])
        if sql.startswith("SELECT issue_date, isin"):
            row = self._security(p["id"])
            return Result(
                [
                    (
                        row["issue_date"],
                        row["isin"],
                        row["cusip"],
                        row["figi"],
                        row["share_class"],
                        row["sector_id"],
                        row["sector_classification"],
                    )
                ]
                if row
                else []
            )
        if sql.startswith("SELECT first_traded, local_symbol, is_primary"):
            row = self._listing(p["id"])
            return Result(
                [(row["first_traded"], row["local_symbol"], row["is_primary"])] if row else []
            )
        if "SELECT minOrNull(valid_from) FROM ref.identifier_aliases" in sql:
            kind = p.get("kind")
            target_kind = p.get("target_kind") or (
                "contract" if "target_kind = 'contract'" in sql else "listing"
            )
            dates = [
                a["valid_from"]
                for a in self._aliases(kind, target_kind)
                if a["alias_value"] == p["value"] and a["target_id"] == p["id"]
            ]
            return Result([(min(dates) if dates else None,)])
        if sql.startswith("SELECT exchange_code, country_code FROM ref.listings FINAL"):
            row = self._listing(p["listing_id"])
            return Result([(row["exchange_code"], row["country_code"])] if row else [])
        if sql.startswith("SELECT alias_value, target_id, valid_from FROM ref.identifier_aliases"):
            values = set(p["values"])
            return Result(
                [
                    (a["alias_value"], a["target_id"], a["valid_from"])
                    for a in self._aliases(p["kind"], p["target"])
                    if a["alias_value"] in values
                ]
            )
        if "WHERE s.isin = {isin:String}" in sql:
            return Result(
                [
                    (listing["listing_id"],)
                    for listing in self.rows("ref.listings")
                    if self._scoped(listing, p)
                    and listing["active"]
                    and (self._security(listing["security_id"]) or {}).get("isin") == p["isin"]
                ]
            )
        if "AND l.trading_symbol = {symbol:String}" in sql:
            return Result(
                [
                    (
                        listing["listing_id"],
                        (self._security(listing["security_id"]) or {}).get("isin"),
                    )
                    for listing in self.rows("ref.listings")
                    if self._scoped(listing, p)
                    and listing["active"]
                    and listing["trading_symbol"] == p["symbol"]
                ]
            )
        if sql.startswith("SELECT l.listing_id, l.security_id, s.entity_id"):
            out = []
            for listing_id in p["ids"]:
                listing = self._listing(listing_id)
                s = self._security(listing["security_id"]) if listing else None
                if listing and s:
                    out.append(
                        (
                            listing["listing_id"],
                            listing["security_id"],
                            s["entity_id"],
                            s["security_type"],
                            listing["country_code"],
                        )
                    )
            return Result(out)
        if sql.startswith("SELECT listing_id FROM ref.listings FINAL WHERE exchange_code"):
            return Result(
                [
                    (listing["listing_id"],)
                    for listing in self.rows("ref.listings")
                    if listing["exchange_code"] == p["exchange"] and listing["active"]
                ]
            )
        if sql.startswith("SELECT l.listing_id, l.exchange_code, l.trading_symbol"):
            out = []
            for listing_id in p["ids"]:
                listing = self._listing(listing_id)
                s = self._security(listing["security_id"]) if listing else None
                if listing and s:
                    out.append(
                        (
                            listing["listing_id"],
                            listing["exchange_code"],
                            listing["trading_symbol"],
                            listing["country_code"],
                            s["isin"],
                        )
                    )
            return Result(out)
        if sql.startswith("SELECT contract_id, underlying_listing_id, country_code"):
            return Result(
                [
                    (c["contract_id"], c["underlying_listing_id"], c["country_code"])
                    for c in self.rows("ref.contracts")
                    if c["contract_id"] in p["ids"]
                ]
            )
        if "AND contract_type = 'future'" in sql:
            return Result(
                [
                    (c["contract_id"],)
                    for c in self.rows("ref.contracts")
                    if c["underlying_listing_id"] == p["listing"]
                    and c["expiry"] == p["expiry"]
                    and c["contract_type"] == "future"
                    and c["strike"] is None
                ]
            )
        if sql.startswith("SELECT a.target_id, a.alias_value"):
            out = []
            for a in self._aliases(p["kind"], "listing"):
                if a["target_id"] not in p["ids"]:
                    continue
                listing = self._listing(a["target_id"])
                s = self._security(listing["security_id"]) if listing else None
                if listing and s:
                    out.append(
                        (
                            a["target_id"],
                            a["alias_value"],
                            a["valid_from"],
                            listing["exchange_code"],
                            listing["trading_symbol"],
                            listing["country_code"],
                            s["isin"],
                        )
                    )
            return Result(out)
        if "FROM ref.universe_membership FINAL WHERE universe_id = {universe:String}" in sql:
            return Result(
                [
                    (m["listing_id"], m["effective_from"])
                    for m in self.rows("ref.universe_membership")
                    if m["universe_id"] == p["universe"] and m["effective_to"] is None
                ]
            )
        if "FROM ref.security_sector_history FINAL" in sql and "effective_to IS NULL" in sql:
            return Result(
                [
                    (h["listing_id"], h["sector_id"], h["effective_from"])
                    for h in self.rows("ref.security_sector_history")
                    if h["classification"] == p["classification"] and h["effective_to"] is None
                ]
            )
        if sql.startswith("SELECT sector_id FROM ref.sectors FINAL"):
            return Result(
                [
                    (s["sector_id"],)
                    for s in self.rows("ref.sectors")
                    if s["classification"] == p["classification"]
                ]
            )
        if "FROM ref.universes FINAL WHERE universe_id" in sql:
            return Result([(int((p["universe"],) in self.tables["ref.universes"]),)])
        if sql.startswith("SELECT DISTINCT listing_id FROM ref.universe_membership"):
            day = p["day"]
            return Result(
                sorted(
                    {
                        (m["listing_id"],)
                        for m in self.rows("ref.universe_membership")
                        if m["universe_id"] in p["codes"]
                        and m["effective_from"] <= day
                        and (m["effective_to"] is None or m["effective_to"] >= day)
                    },
                    key=str,
                )
            )
        if sql.startswith("SELECT entity_id FROM ref.entities FINAL WHERE entity_id IN"):
            return Result(
                [(e["entity_id"],) for e in self.rows("ref.entities") if e["entity_id"] in p["ids"]]
            )
        if sql.startswith("SELECT alias_value, target_id FROM ref.identifier_aliases FINAL"):
            return Result(
                [
                    (a["alias_value"], a["target_id"])
                    for a in self._aliases(p["kind"], "entity")
                    if a["alias_value"] in p["values"]
                ]
            )
        if sql.startswith("SELECT target_id, alias_value FROM ref.identifier_aliases FINAL"):
            return Result(
                [
                    (a["target_id"], a["alias_value"])
                    for a in self._aliases("bioguide", "entity")
                    if a["target_id"] in p["ids"]
                ]
            )
        if (
            "FROM alt.political_filings FINAL WHERE country_code = {country:String} AND chamber"
            in sql
            and "filing_id IN" in sql
        ):
            from factorlab.storage.sinks.political import FILING_COLUMNS

            return Result(
                [
                    tuple(f[c] for c in FILING_COLUMNS)
                    for f in self.rows("alt.political_filings")
                    if f["country_code"] == p["country"]
                    and f["chamber"] == p["chamber"]
                    and f["filing_id"] in p["ids"]
                ]
            )
        for table in ("alt.political_committees", "alt.political_committee_memberships"):
            if sql.endswith(f"FROM {table} FINAL WHERE effective_to IS NULL"):
                columns = sql.removeprefix("SELECT ").split(" FROM ")[0].split(", ")
                return Result(
                    [
                        tuple(r[c] for c in columns)
                        for r in self.rows(table)
                        if r["effective_to"] is None
                    ]
                )
        for table in ("fundamentals.earnings_events", "fundamentals.estimates"):
            if sql.startswith("SELECT entity_id, ") and f"FROM {table} FINAL" in sql:
                # sinks/earnings.py STATE_SQL: a source's rows for some entities, oldest first
                columns = sql.removeprefix("SELECT ").split(" FROM ")[0].split(", ")
                found = sorted(
                    (
                        r
                        for r in self.rows(table)
                        if r["source"] == p["source"] and r["entity_id"] in p["entities"]
                    ),
                    key=lambda r: r["observed_at"],
                )
                return Result([tuple(r[c] for c in columns) for r in found])
        if sql.startswith("SELECT filing_id, ") and "FROM fundamentals.filings FINAL" in sql:
            from factorlab.storage.sinks.fundamentals import FILING_MERGE_COLUMNS

            return Result(
                [
                    (f["filing_id"], *(f[c] for c in FILING_MERGE_COLUMNS))
                    for f in self.rows("fundamentals.filings")
                    if f["filing_id"] in p["ids"]
                ]
            )
        if sql.startswith("SELECT filing_id, filing_year, filing_url FROM alt.political_filings"):
            found = sorted(
                (
                    f
                    for f in self.rows("alt.political_filings")
                    if f["country_code"] == p["country"]
                    and f["chamber"] == p["chamber"]
                    and ("year" not in p or f["filing_year"] == p["year"])
                ),
                key=lambda f: (f["filing_date"], f["filing_id"]),
                reverse=True,
            )
            return Result(
                [(f["filing_id"], f["filing_year"], f["filing_url"]) for f in found[: p["limit"]]]
            )
        if sql.startswith("SELECT l.listing_id, l.trading_symbol, l.exchange_code, ifNull(s.isin"):
            # identity_repair.plan_duplicate_listings
            retired = {
                m["old_listing_id"]
                for m in self.rows("ref.listing_migrations")
                if m["migration_type"] == "duplicate_identity"
            }
            canonical = {
                a["target_id"]
                for a in self.rows("ref.identifier_aliases")
                if a["alias_kind"] == p["kind"]
                and a["target_kind"] == "listing"
                and a["valid_to"] is None
            }
            active = [
                listing
                for listing in self.rows("ref.listings")
                if listing["country_code"] == p["country"] and listing["active"]
            ]
            counts: dict[str, int] = defaultdict(int)
            for listing in active:
                counts[listing["trading_symbol"]] += 1
            securities = {row["security_id"]: row for row in self.rows("ref.securities")}
            out: list[tuple[Any, ...]] = []
            for listing in active:
                if listing["listing_id"] in retired or counts[listing["trading_symbol"]] < 2:
                    continue
                security = securities.get(listing["security_id"], {})
                out.append(
                    (
                        listing["listing_id"],
                        listing["trading_symbol"],
                        listing["exchange_code"],
                        security.get("isin") or "",
                        listing["listing_id"] in canonical,
                    )
                )
            return Result(sorted(out, key=lambda row: (row[1], str(row[0]))))
        if sql.startswith("SELECT alias_kind, alias_value,") and "target_kind IN (" in sql:
            # identity_repair.purge_retired_listings: security/entity aliases, any validity
            columns = sql[len("SELECT ") : sql.index(" FROM ")].split(", ")
            return Result(
                [
                    tuple(a[c] for c in columns)
                    for a in self.rows("ref.identifier_aliases")
                    if a["target_kind"] in {"security", "entity"} and a["target_id"] in p["ids"]
                ]
            )
        if sql.startswith("SELECT alias_kind, alias_value,") and "target_id IN" in sql:
            columns = sql[len("SELECT ") : sql.index(" FROM ")].split(", ")
            return Result(
                [
                    tuple(a[c] for c in columns)
                    for a in self.rows("ref.identifier_aliases")
                    if a["target_kind"] == "listing"
                    and a["target_id"] in p["ids"]
                    and a["valid_to"] is None
                ]
            )
        if sql.startswith("SELECT listing_id, security_id,") and "WHERE listing_id IN" in sql:
            columns = sql[len("SELECT ") : sql.index(" FROM ")].split(", ")
            return Result(
                [
                    tuple(listing[c] for c in columns)
                    for listing in self.rows("ref.listings")
                    if listing["listing_id"] in p["ids"]
                ]
            )
        if sql.startswith("SELECT political_trade_id, version, count() AS rows"):
            grouped: dict[tuple[Any, Any], int] = defaultdict(int)
            for t in self.rows("alt.political_trades"):
                grouped[(t["political_trade_id"], t["version"])] += 1
            return Result([(*key, count) for key, count in grouped.items()])
        if sql.startswith("SELECT political_trade_id,") and "ifNull(ticker_raw, '')" in sql:
            columns = sql[len("SELECT ") : sql.index(" FROM ")].split(", ")
            retired = {
                m["old_listing_id"]
                for m in self.rows("ref.listing_migrations")
                if m["migration_type"] == "duplicate_identity"
            }
            newest: dict[Any, Any] = {}
            for t in self.rows("alt.political_trades"):
                newest[t["political_trade_id"]] = max(
                    t["version"], newest.get(t["political_trade_id"], t["version"])
                )
            return Result(
                [
                    tuple(t[c] for c in columns)
                    for t in self.rows("alt.political_trades")
                    if t["version"] == newest[t["political_trade_id"]]
                    and t["contract_id"] is None
                    and t["ticker_raw"]
                    and (t["listing_id"] is None or t["listing_id"] in retired)
                ]
            )
        if sql.startswith("SELECT DISTINCT l.listing_id, l.security_id, s.entity_id"):
            retired = {
                m["old_listing_id"]
                for m in self.rows("ref.listing_migrations")
                if m["migration_type"] == "duplicate_identity"
            }
            out = []
            for listing in self.rows("ref.listings"):
                s_ = self._security(listing["security_id"])
                if (
                    s_
                    and listing["trading_symbol"] in p["tickers"]
                    and listing["country_code"] == p["country"]
                    and (listing["last_traded"] is None or listing["last_traded"] >= p["day"])
                    and listing["listing_id"] not in retired
                ):
                    out.append(
                        (
                            listing["listing_id"],
                            listing["security_id"],
                            s_["entity_id"],
                            s_["security_type"],
                        )
                    )
            return Result(out)
        if sql.startswith("SELECT o.trading_symbol, m.old_listing_id"):
            # identity_repair.purge_retired_listings
            out = []
            for m in self.rows("ref.listing_migrations"):
                orphan, new = self._listing(m["old_listing_id"]), self._listing(m["new_listing_id"])
                if m["migration_type"] != "duplicate_identity" or not orphan or not new:
                    continue
                security = self._security(new["security_id"])
                if security is None or orphan["country_code"] != p["country"]:
                    continue
                out.append(
                    (
                        orphan["trading_symbol"],
                        orphan["listing_id"],
                        new["listing_id"],
                        orphan["active"],
                        orphan["security_id"],
                        new["security_id"],
                        security["entity_id"],
                    )
                )
            return Result(sorted(out, key=lambda row: (row[0], str(row[1]))))
        if sql.startswith("SELECT listing_id, count() FROM market.bars"):
            bar_counts: dict[Any, int] = defaultdict(int)
            for bar in self.log["market.bars"]:
                if bar["country_code"] == p["country"] and bar["listing_id"] in p["ids"]:
                    bar_counts[bar["listing_id"]] += 1
            return Result(list(bar_counts.items()))
        if sql.startswith("SELECT * FROM market.bars FINAL"):
            bars = self.log["market.bars"]
            held = {
                (b["resolution"], b["source"], b["bar_time"])
                for b in bars
                if b["listing_id"] == p["canonical"]
            }
            found = [
                b
                for b in bars
                if b["listing_id"] == p["orphan"]
                and (b["resolution"], b["source"], b["bar_time"]) not in held
            ]
            columns = list(found[0]) if found else []
            return Result([tuple(b.values()) for b in found], columns)
        if sql.startswith("SELECT count() FROM meta.recovery_state FINAL"):
            return Result(
                [(sum(r["listing_id"] in p["ids"] for r in self.log["meta.recovery_state"]),)]
            )
        if sql.startswith("SELECT entity_id, accession_number FROM fundamentals.filings FINAL"):
            # FundamentalsStore.accessions_for: stored accession numbers per entity.
            return Result(
                [
                    (f["entity_id"], f["accession_number"])
                    for f in self.rows("fundamentals.filings")
                    if f["entity_id"] in p["entities"]
                ]
            )
        if sql.startswith("SELECT l.listing_id, s.isin FROM (SELECT listing_id, security_id"):
            # FundamentalsStore.isins_for: listing -> its security's ISIN.
            securities = {s_["security_id"]: s_ for s_ in self.rows("ref.securities")}
            return Result(
                [
                    (listing["listing_id"], security["isin"])
                    for listing in self.rows("ref.listings")
                    if listing["listing_id"] in p["ids"]
                    and (security := securities.get(listing["security_id"])) is not None
                    and security.get("isin") is not None
                ]
            )
        if sql.startswith("SELECT security_id, entity_id FROM ref.securities FINAL"):
            return Result(
                [
                    (s_["security_id"], s_["entity_id"])
                    for s_ in self.rows("ref.securities")
                    if s_["security_id"] in p["ids"]
                ]
            )
        if sql.startswith("SELECT DISTINCT security_id FROM ref.listings FINAL"):
            return Result(
                [
                    (sid,)
                    for sid in {
                        listing["security_id"]
                        for listing in self.rows("ref.listings")
                        if listing["security_id"] in p["sids"]
                        and listing["listing_id"] not in p["ids"]
                    }
                ]
            )
        if sql.startswith("SELECT DISTINCT entity_id FROM ref.securities FINAL"):
            return Result(
                [
                    (eid,)
                    for eid in {
                        s_["entity_id"]
                        for s_ in self.rows("ref.securities")
                        if s_["entity_id"] in p["eids"] and s_["security_id"] not in p["sids"]
                    }
                ]
            )
        if "max(bar_time)" in sql:
            table = "market.bars" if "FROM market.bars " in sql else "market.futures_contract_bars"
            key = "listing_id" if table == "market.bars" else "contract_id"
            marks: dict[uuid.UUID, Any] = {}
            for bar in self.log[table]:
                if (
                    bar["resolution"] == p["resolution"]
                    and bar["source"] == p["source"]
                    and bar[key] in p["ids"]
                ):
                    marks[bar[key]] = max(marks.get(bar[key], bar["bar_time"]), bar["bar_time"])
            return Result(list(marks.items()))
        if "FROM raw.archive WHERE raw_id" in sql:
            for row in self.log["raw.archive"]:
                if row["raw_id"] == p["id"]:
                    return Result(
                        [
                            (
                                row["source"],
                                row["source_channel"],
                                row["transport"],
                                row["source_url"],
                                row["request_key"],
                                row["status_code"],
                                row["response_headers"],
                                row["response_body"],
                                row["content_type"],
                                row["content_encoding"],
                                row["fetched_at"],
                                row["metadata_json"],
                            )
                        ]
                    )
            return Result([])
        if sql.startswith("SELECT bar_time, session, open") and "FROM market.bars FINAL" in sql:
            from factorlab.storage.v2_us import DAILY_BAR_VALUES

            latest: dict[Any, dict[str, Any]] = {}
            for row in self.rows("market.bars"):
                if (
                    row["listing_id"] == p["id"]
                    and row["source"] == p["source"]
                    and row["resolution"] == "daily"
                    and p["start"] <= row["bar_time"] <= p["end"]
                ):
                    latest[row["bar_time"]] = row
            return Result(
                [(t, *(r[c] for c in DAILY_BAR_VALUES)) for t, r in sorted(latest.items())]
            )
        if sql.startswith("SELECT raw_id FROM raw.archive WHERE source = {source:String}"):
            matches = [
                row
                for row in self.rows("raw.archive")
                if row["source"] == p["source"]
                and row["country_code"] == p["country"]
                and row["source_channel"] == p["channel"]
                and row["request_key"] == p["key"]
                and row["response_sha256"] == p["sha256"]
                and p["since"] <= row["fetched_at"] <= p["fetched"]
            ]
            archived = max(matches, key=lambda row: row["fetched_at"], default=None)
            return Result([(archived["raw_id"],)] if archived else [])
        if sql.startswith("SELECT trade_date, expected, actual FROM meta.session_coverage FINAL"):
            days: dict[Any, dict[str, Any]] = {}
            for row in self.rows("meta.session_coverage"):
                if (
                    row["listing_id"] == p["id"]
                    and row["source"] == p["source"]
                    and row["resolution"] == p["resolution"]
                    and p["first"] <= row["trade_date"] <= p["last"]
                ):
                    days[row["trade_date"]] = row
            return Result([(d, r["expected"], r["actual"]) for d, r in sorted(days.items())])
        raise AssertionError(f"FakeClickHouse does not understand: {sql}")
