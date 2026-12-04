-- Wave 18: yearly partitions and corrected sort keys for fundamentals (hand-written forward
-- wave, F-052). The wave 5 tables partition by month (filings) and by statement and month
-- (line items), so one company's companyfacts history spans hundreds of partitions: the
-- part-count pattern that OOM-killed ClickHouse in 2026-10 (docs/operations/clickhouse-memory.md).
-- Two key fixes ride along:
--   * line items: a 10-Q reports the same tag for the same period end twice (3 months and
--     year to date) and may report it in more than one unit. The wave 5 key
--     (entity_id, tag, period_end, filing_id) collapsed those rows on merge; the key now
--     also carries period_start and the unit/dimension payload.
--   * filings: filed_at left the key, so learning a filing's exact acceptance time later
--     replaces the row instead of adding a second one.
-- Columns are identical to wave 5, so `factorlab-db repartition apply` copies the live rows
-- in, verifies them and swaps the names with EXCHANGE TABLES; the *_v18 names then hold the
-- pre-swap data as the rollback until an operator drops them.

CREATE TABLE IF NOT EXISTS fundamentals.filings_v18 (
    filing_id          UUID,
    entity_id          UUID,                          -- FK ref.entities
    form_type          LowCardinality(String),        -- '10-K','10-Q','8-K','20-F','40-F',...
    filing_date        Date,                          -- when filed with regulator
    period_end         Nullable(Date),                -- reporting period end (for 10-K/Q)
    period_type        LowCardinality(String),        -- 'annual','quarterly','ytd','ttm','other'
    fiscal_year        Nullable(UInt16),
    fiscal_period      LowCardinality(Nullable(String)),  -- 'Q1','Q2','Q3','Q4','FY'
    filed_at           DateTime64(3, 'UTC'),          -- exact filing timestamp (acceptance when known)
    accepted_at        DateTime64(3, 'UTC'),          -- when regulator accepted
    accession_number   String,                        -- SEC-native
    amends_filing_id   Nullable(UUID),                -- immediate predecessor in restatement chain
    original_filing_id Nullable(UUID),                -- root of restatement chain (self if no amendments)
    amendment_seq      UInt8 DEFAULT 0,               -- 0 = original, 1 = first amendment, ...
    is_amended         Bool,                           -- has been superseded by a later filing
    is_amendment       Bool,                           -- this filing itself is an amendment
    filing_url         String,
    source             LowCardinality(String),
    raw_id             Nullable(UUID),
    as_of_time         DateTime64(3, 'UTC'),
    ingested_at        DateTime64(3, 'UTC'),
    version            UInt64
)
ENGINE = ReplacingMergeTree(version)
PARTITION BY toYear(filing_date)
ORDER BY (entity_id, filing_id);

CREATE TABLE IF NOT EXISTS fundamentals.line_items_v18 (
    filing_id          UUID,
    entity_id          UUID,
    tag                LowCardinality(String),        -- 'us-gaap:Revenues', or standardized 'revenue'
    tag_standard       LowCardinality(String),        -- 'us-gaap','ifrs-full','factorlab_standardized'
    statement          LowCardinality(String),        -- 'income','balance','cashflow','unclassified',...
    period_end         Date,
    period_start       Nullable(Date),                -- for range items (Q revenue: start=Apr 1, end=Jun 30)
    period_type        LowCardinality(String),        -- 'point','duration'
    value              Nullable(Decimal(38,4)),
    currency_code      Nullable(FixedString(3)),
    unit               LowCardinality(String),        -- 'currency','shares','ratio','count','usd_per_share'
    context_ref        String,                         -- XBRL context / frame
    dimensions         String,                         -- XBRL unit and segments as JSON
    source             LowCardinality(String),
    raw_id             Nullable(UUID),
    as_of_time         DateTime64(3, 'UTC'),
    ingested_at        DateTime64(3, 'UTC'),
    version            UInt64
)
ENGINE = ReplacingMergeTree(version)
PARTITION BY toYear(period_end)
ORDER BY (entity_id, tag, period_end, ifNull(period_start, toDate(0)), filing_id, dimensions);
