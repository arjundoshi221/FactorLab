-- Generated from docs/architecture/06-schema-rehau.md.
-- Do not hand-edit: update the design or generator, then regenerate.
-- Wave 20 schema.

CREATE TABLE IF NOT EXISTS fundamentals.shareholding_patterns (
    entity_id          UUID,                          -- issuer, FK ref.entities
    period_end         Date,                          -- quarter end the pattern describes
    category           LowCardinality(String),        -- 'promoter','public','employee_trusts',...
    percent            Nullable(Decimal(9,4)),        -- of total shares, 0..100
    shares             Nullable(Decimal(38,0)),
    holders            Nullable(UInt64),
    pledged_percent    Nullable(Decimal(9,4)),        -- of the category's own shares
    filing_key         String,                        -- the source's id for the filing
    revised            Bool,
    observed_at        DateTime64(3, 'UTC'),          -- exchange dissemination time
    source                   LowCardinality(String),
    raw_id                   Nullable(UUID),
    as_of_time               DateTime64(3, 'UTC'),
    ingested_at              DateTime64(3, 'UTC'),
    version                  UInt64
)
ENGINE = ReplacingMergeTree(version)
PARTITION BY toYear(period_end)
ORDER BY (entity_id, period_end, category, source, observed_at);
