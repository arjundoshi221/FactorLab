// GET /hub/api/v1/market-data/instruments/{kind}/{id}/earnings
// (components/api/.../earnings.py, F-053).

export type ReportTime = "bmo" | "amc" | "dmh" | "unknown";

export interface EarningsEvent {
  /** Fiscal label, "FY2026 Q4"; null for an SEC release no statement period places. */
  label: string | null;
  fiscal_year: number | null;
  fiscal_quarter: number | null;
  period_end: string | null;
  report_date: string | null;
  /** Before the open, after the close, during market hours. */
  report_time: ReportTime;
  status: "scheduled" | "reported";
  eps_actual: number | null;
  eps_estimate: number | null;
  eps_surprise_pct: number | null;
  revenue_actual: number | null;
  revenue_estimate: number | null;
  revenue_surprise_pct: number | null;
  /** "adjusted" = the vendor's non-GAAP EPS. */
  eps_basis: string;
  accession_number: string | null;
  filing_url: string | null;
  sources: string[];
}

export interface Consensus {
  label: string;
  fiscal_year: number;
  fiscal_period: string;
  metric: "eps" | "revenue";
  value: number;
  basis: string;
  source: string;
  observed_at: string;
}

export interface Recommendation {
  period: string;
  strong_buy: number;
  buy: number;
  hold: number;
  sell: number;
  strong_sell: number;
  source: string;
}

export interface EarningsResponse {
  kind: "listing" | "contract";
  id: string;
  entity_id: string;
  symbol: string;
  name: string;
  as_of: string;
  known_at: string | null;
  next: EarningsEvent | null;
  /** Reported quarters, newest first. */
  history: EarningsEvent[];
  /** Consensus for quarters not yet reported. */
  consensus: Consensus[];
  /** Newest month first. */
  recommendations: Recommendation[];
  sources: string[];
}
