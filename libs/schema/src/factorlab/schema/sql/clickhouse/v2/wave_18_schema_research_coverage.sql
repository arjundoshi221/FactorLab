-- Generated from docs/architecture/06-schema-rehau.md.
-- Do not hand-edit: update the design or generator, then regenerate.
-- Wave 18 schema.

CREATE TABLE IF NOT EXISTS research.coverage (
    listing_id         UUID,
    entity_id          Nullable(UUID),                -- issuer, denormalized for joins
    reason             LowCardinality(String),        -- 'watchlist','manual'
    active             Bool,
    note               String,
    added_by           LowCardinality(String),        -- app user id or 'system'
    added_at           DateTime64(3, 'UTC'),
    updated_at         DateTime64(3, 'UTC'),
    version            UInt64
)
ENGINE = ReplacingMergeTree(version)
ORDER BY (listing_id, reason);
