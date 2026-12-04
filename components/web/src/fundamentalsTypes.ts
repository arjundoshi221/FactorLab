// GET /hub/api/v1/market-data/instruments/{kind}/{id}/fundamentals
// (components/api/.../fundamentals.py, F-052).

export type FundamentalsBasis = "quarter" | "annual" | "ttm";
export type FundamentalUnit = "currency" | "per_share" | "shares" | "ratio";

export interface FundamentalRow {
  metric: string;
  label: string;
  unit: FundamentalUnit;
  /** Aligned with `periods`; null where the issuer reported nothing usable. */
  values: (number | null)[];
  /** How each value was derived: reported, ytd_difference, fy_minus_9m, sum_4q, formula. */
  methods: (string | null)[];
}

export interface StatementBlock {
  statement: "income" | "balance" | "cashflow";
  rows: FundamentalRow[];
}

export interface FundamentalsResponse {
  kind: "listing" | "contract";
  id: string;
  entity_id: string;
  symbol: string;
  name: string;
  basis: FundamentalsBasis;
  as_of: string;
  /** Newest acceptance time among the values shown (point in time). */
  known_at: string | null;
  mapping: string;
  currency: string | null;
  periods: string[];
  labels: string[];
  statements: StatementBlock[];
  /** Chartable metrics present, in display order. */
  chart: string[];
}

// GET /hub/api/v1/market-data/coverage/listing/{id}; PUT / DELETE .../watchlist/{id}
// (components/api/.../coverage.py, F-052).
export interface CoverageStatus {
  listing_id: string;
  symbol: string;
  /** Covered under the active policy (configs/research/coverage.yaml). */
  covered: boolean;
  reasons: ("holding" | "watchlist")[];
  policy: string[];
  watchlist: boolean;
  note: string;
  added_at: string | null;
  updated_at: string | null;
  /** US listings only for now (SEC filings). */
  fundamentals_supported: boolean;
}
