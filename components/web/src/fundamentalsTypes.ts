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
  /** US (SEC filings) and India (NSE filings) listings. */
  fundamentals_supported: boolean;
}

// GET /hub/api/v1/market-data/instruments/{kind}/{id}/ownership
// (components/api/.../ownership.py, F-056). India listings today; otherwise empty.
export interface ShareholdingPeriod {
  period_end: string;
  /** Newest exchange dissemination among the categories shown (point in time). */
  observed_at: string;
  revised: boolean;
  /** Category -> % of total shares ('promoter', 'public', 'employee_trusts', ...). */
  percent: Record<string, number | null>;
}

export interface CorporateAction {
  ex_date: string;
  action_type: "dividend" | "split" | "rights" | "spinoff" | "merger" | "delisting";
  record_date: string | null;
  /** A bonus a:b is stored as the split (a+b):b. */
  split_from: number | null;
  split_to: number | null;
  cash_amount: number | null;
  currency: string | null;
  description: string;
}

export interface OwnershipResponse {
  kind: "listing" | "contract";
  id: string;
  entity_id: string;
  symbol: string;
  as_of: string;
  categories: string[];
  shareholding: ShareholdingPeriod[];
  corporate_actions: CorporateAction[];
}
