-- Generated from docs/architecture/06-schema-rehau.md.
-- Do not hand-edit: update the design or generator, then regenerate.
-- Wave 19 schema.

CREATE TABLE IF NOT EXISTS fundamentals.earnings_events (
    entity_id          UUID,                          -- issuer, FK ref.entities
    event_key          String,                        -- 'FY2026Q3' or an accession number
    status             LowCardinality(String),        -- 'scheduled','reported'
    report_date        Nullable(Date),                -- New York date of the release
    report_time        LowCardinality(String),        -- 'bmo','amc','dmh','unknown'
    fiscal_year        Nullable(UInt16),
    fiscal_quarter     Nullable(UInt8),               -- 1..4
    period_end         Nullable(Date),
    eps_actual         Nullable(Decimal(38,4)),
    eps_estimate       Nullable(Decimal(38,4)),       -- consensus as the source reports it
    revenue_actual     Nullable(Decimal(38,4)),
    revenue_estimate   Nullable(Decimal(38,4)),
    eps_basis          LowCardinality(String),        -- 'gaap','adjusted','unknown'
    currency_code      Nullable(FixedString(3)),
    accession_number   Nullable(String),              -- SEC filing that announced it
    observed_at        DateTime64(3, 'UTC'),          -- when this became known
    source                   LowCardinality(String),
    raw_id                   Nullable(UUID),
    as_of_time               DateTime64(3, 'UTC'),
    ingested_at              DateTime64(3, 'UTC'),
    version                  UInt64
)
ENGINE = ReplacingMergeTree(version)
PARTITION BY toYear(observed_at)
ORDER BY (entity_id, source, event_key, observed_at);

CREATE TABLE IF NOT EXISTS fundamentals.estimates (
    entity_id          UUID,
    metric             LowCardinality(String),        -- 'eps','revenue','price_target','recommendation'
    estimate_kind      LowCardinality(String),        -- 'consensus_mean','guidance_low','analyst','count',...
    bucket             LowCardinality(String),        -- rating bucket for counts, else ''
    basis              LowCardinality(String),        -- 'gaap','adjusted','unknown'
    fiscal_year        UInt16,                        -- 0 = no fiscal period
    fiscal_period      LowCardinality(String),        -- 'Q1'..'Q4','FY' or ''
    period_end         Nullable(Date),
    value              Decimal(38,4),
    currency_code      Nullable(FixedString(3)),
    analyst_count      Nullable(UInt32),
    broker             String,                        -- '' for consensus rows
    analyst            String,
    document_id        Nullable(UUID),                -- research document it was extracted from
    observed_at        DateTime64(3, 'UTC'),
    source                   LowCardinality(String),
    raw_id                   Nullable(UUID),
    as_of_time               DateTime64(3, 'UTC'),
    ingested_at              DateTime64(3, 'UTC'),
    version                  UInt64
)
ENGINE = ReplacingMergeTree(version)
PARTITION BY toYear(observed_at)
ORDER BY (entity_id, metric, estimate_kind, bucket, fiscal_year, fiscal_period,
          ifNull(period_end, toDate(0)), source, broker, analyst, observed_at);
