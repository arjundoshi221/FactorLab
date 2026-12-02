/**
 * Open positions in the account's base currency, for the overview's pivot, treemap and
 * Exposure grid. A position that cannot be converted makes every total that includes it
 * unavailable (never a partial or cross-currency sum); it still counts as a position.
 */
import { attributeOf, pivotRows } from "./pivot";
import { positionRate } from "./riskModel";
import type { AttrValue, Attributed, BrokerRow } from "./types";

export interface ExposureHolding extends Attributed { row: BrokerRow; symbol: string; value: number | null; unrealized: number | null }

/** Totals of a set of holdings. */
export interface HoldingTotals {
  positions: number;
  /** Σ|converted value|: the treemap area, also when some positions are unconverted. */
  size: number;
  /** Σ|value| and its share of the account's gross; null if any position is unconverted. */
  gross: number | null; share: number | null;
  /** Net Σ value; null if any position is unconverted. */
  net: number | null;
  unrealized: number | null;
  /** Unrealized ÷ |cost| (cost = value − unrealized); null when unknown. */
  ret: number | null;
  unconverted: string[];
}

export interface ExposureBucket extends HoldingTotals { key: string; value: AttrValue; holdings: ExposureHolding[] }

const num = (value: unknown): number | null => {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};

/** Each position converted to the base currency at the broker's rate. */
export function baseHoldings(positions: BrokerRow[], balances: BrokerRow[], base: string): ExposureHolding[] {
  return positions.map(row => {
    const fx = positionRate(base, balances, String(row.currency ?? ""), row);
    const toBase = (value: number | null) => value === null || fx === null ? null : value * fx;
    return { row, attributes: (row as Attributed).attributes, symbol: String(row.trading_symbol ?? "—"), value: toBase(num(row.market_value)), unrealized: toBase(num(row.unrealized_pnl)) };
  });
}

const isUnconverted = (holding: ExposureHolding) => holding.value === null && num(holding.row.market_value) !== null;

/** The account's gross in the base currency; null when any position cannot be converted. */
export function accountGross(holdings: ExposureHolding[]): number | null {
  return holdings.some(isUnconverted) ? null : holdings.reduce((total, holding) => total + Math.abs(holding.value ?? 0), 0);
}

export function holdingTotals(rows: ExposureHolding[], gross: number | null): HoldingTotals {
  const unconverted = rows.filter(isUnconverted).map(holding => holding.symbol);
  const size = rows.reduce((total, holding) => total + Math.abs(holding.value ?? 0), 0);
  const bucketGross = unconverted.length ? null : size;
  const net = unconverted.length ? null : rows.reduce((total, holding) => total + (holding.value ?? 0), 0);
  const reported = rows.filter(holding => holding.unrealized !== null);
  const unrealized = unconverted.length || reported.length === 0 ? null : reported.reduce((total, holding) => total + (holding.unrealized ?? 0), 0);
  const cost = reported.reduce((total, holding) => total + Math.abs((holding.value ?? 0) - (holding.unrealized ?? 0)), 0);
  return {
    positions: rows.length, size, gross: bucketGross, net, unrealized, unconverted,
    share: bucketGross === null || !gross ? null : bucketGross / gross,
    ret: unrealized === null || !cost ? null : unrealized / cost,
  };
}

/** Holdings grouped by any bucket function, in `order`, Unclassified last. */
export function exposureByLevel(holdings: ExposureHolding[], valueOf: (holding: ExposureHolding) => AttrValue, order: AttrValue[] = []): ExposureBucket[] {
  const gross = accountGross(holdings);
  return pivotRows(holdings, valueOf, order).map(bucket => ({ key: bucket.key, value: bucket.value, holdings: bucket.rows, ...holdingTotals(bucket.rows, gross) }));
}

export function exposureBy(positions: BrokerRow[], balances: BrokerRow[], base: string, dim: string, order: AttrValue[]): ExposureBucket[] {
  return exposureByLevel(baseHoldings(positions, balances, base), holding => attributeOf(holding.row as Attributed, dim), order);
}
