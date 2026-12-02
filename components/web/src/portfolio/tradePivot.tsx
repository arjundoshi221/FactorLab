/**
 * The Trades views' pivot. The API groups every filtered trade or order by all pivot fields at
 * once (`cube=true` → `cells`), so the shared pivot covers full matching history, not just the
 * loaded page. The pivot's filters are sent as `filter=` and narrow the list on the server too;
 * the cells are built before that filter, so every filter value stays on offer.
 */
import type { ReactNode } from "react";

import { sumDecimals, UNCLASSIFIED, useDimensions } from "./pivot";
import { bucketKey, type Field, type MatrixNode, type Measure } from "./pivot/engine";
import { apiDims, dimensionField, HOLDING_BUCKETS, LONG, plainValue, productValue, rowField, SHORT, tagFields } from "./pivot/fields";
import { Pivot, pivotLevels } from "./pivot/Pivot";
import { usePivotState, type PivotController, type PivotDefaults } from "./pivot/state";
import type { AttrValue, Attributed, CatalogEntry, CatalogKind, Dimension, OrderAssignment, OrderCell, TradeCell } from "./types";

type Cell = Attributed & OrderAssignment & { currency: string; account_mode: string; simulated: boolean };

/** Tag names per tag field; null while that catalog loads. */
export function tagNames(catalogs: Record<CatalogKind, CatalogEntry[]>, loaded: boolean) {
  const names = (kind: CatalogKind) => loaded ? new Map(catalogs[kind].map(entry => [entry.id, entry.name])) : null;
  return { theme: names("themes"), strategy: names("strategies"), trade_name: names("trade-names") };
}

export interface CubePivot<C> {
  pivot: PivotController;
  fields: Field<C>[];
  /** API parameters: `cube`, `dims` for the dimensions in use and `filter`. */
  query: Record<string, string>;
  /** The first row level when it is an API dimension: the list shows each row's label. */
  dimension: Dimension | undefined;
}

/** The pivot layout (URL) and what to ask the API for. `failed` = dimensions the API could not label. */
export function useCubePivot<C extends Cell>(rowFields: Field<C>[], defaults: PivotDefaults, names: ReturnType<typeof tagNames>, failed: string[]): CubePivot<C> {
  const dimensions = useDimensions();
  // Older links: `pivot=sector` opens a sector pivot; `bucket=` is dropped on the first change.
  const pivot = usePivotState(defaults, { extraLegacy: ["bucket"] });
  const fields = [...tagFields<C>(names), ...rowFields, ...dimensions.map(dimension => dimensionField<C>(dimension))];
  const used = [...pivot.rows, ...(pivot.cols ? [pivot.cols] : []), ...Object.keys(pivot.filters)];
  const dims = apiDims(fields, used);
  const query: Record<string, string> = { cube: "true" };
  if (dims.length) query.dims = dims.join(",");
  // Keys go as they are (the API reads `~` as Unclassified/Untagged).
  const filter = Object.entries(pivot.filters).filter(([id, keys]) => keys.length && !failed.includes(id) && fields.some(field => field.id === id))
    .map(([id, keys]) => `${id}:${keys.join(",")}`).join(";");
  if (filter) query.filter = filter;
  const first = pivotLevels(pivot, fields, failed).levels.find(level => level.source === "api");
  return { pivot, fields, query, dimension: dimensions.find(dimension => dimension.id === first?.id) };
}

/** Sections that never add up: one per currency, account mode and simulation. */
function sections<C extends Cell, A>(aggregate: (rows: C[]) => A, money: boolean) {
  return (rows: C[], build: (rows: C[], prefix: string) => MatrixNode<C, A>[]) => {
    if (!money) return [{ key: "all", rows, totals: aggregate(rows), nodes: build(rows, "all") }];
    const groups = new Map<string, C[]>();
    for (const row of rows) {
      const key = JSON.stringify([row.currency, row.account_mode, row.simulated]);
      groups.set(key, [...groups.get(key) ?? [], row]);
    }
    return [...groups.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([key, members]) => ({
      key, rows: members, totals: aggregate(members), nodes: build(members, key),
      title: `${members[0].currency}${members[0].account_mode && members[0].account_mode !== "live" ? ` · ${members[0].account_mode}` : ""}${members[0].simulated ? " · simulated" : ""}`,
    }));
  };
}

/** Filters that keep exactly the rows under `node` (each level up to its depth), merged with the current ones. */
function filtersFor<C>(node: MatrixNode<C, unknown>, levels: Field<C>[], pivot: PivotController) {
  const filters = { ...pivot.filters };
  const row = node.rows[0];
  if (row === undefined) return filters;
  for (const level of levels.slice(0, node.depth + 1)) filters[level.id] = [bucketKey(level.valueOf(row))];
  return filters;
}

/** The shared pivot over the API's cells; empty row levels show only the configuration bar. */
function CubeGrid<C extends Cell, A>({ view, cells, measures, aggregate, weight, noun, label, money, failed, notices }: {
  view: CubePivot<C>; cells: C[]; measures: Measure<A>[]; aggregate: (rows: C[]) => A; weight: (row: C) => number;
  noun: string; label: string; money: boolean; failed: string[]; notices?: ReactNode;
}) {
  const { pivot, fields } = view;
  const { levels } = pivotLevels(pivot, fields, failed);
  const weigh = (rows: C[]) => rows.reduce((total, row) => total + weight(row), 0);
  return <Pivot label={label} rows={cells} fields={fields} measures={measures} aggregate={aggregate} pivot={pivot} searchText={() => ""}
    sections={sections(aggregate, money)} leafNoun={noun} totalLabel={`All ${noun}s`} unavailable={failed} barOnly={levels.length === 0}
    options={{ search: false, count: weight as (row: never) => number }} notices={notices}
    nodeMeta={node => <button type="button" className="pv-link trade-pivot__show" onClick={() => pivot.set({ filters: filtersFor(node, levels, pivot) })}
      title={`List only these ${noun}s`}>Show {weigh(node.rows) === 1 ? noun : `${noun}s`}</button>}
    footnote={levels.length ? `Covers every ${noun} matching the filters above, all statuses; “Show” filters the list below.` : undefined} />;
}

const failedNotice = (failed: string[], dimensions: Field<unknown>[]) => failed.length > 0 && <p className="portfolio-notice portfolio-notice--error" role="alert">
  {failed.map(id => dimensions.find(field => field.id === id)?.label ?? id).join(", ")} classification is unavailable right now, so the pivot leaves it out.</p>;

/* ---------- Open & closed trades ---------- */

export const TRADE_DEFAULTS: PivotDefaults = { rows: [], vals: ["trades", "open", "closed", "win_rate", "net", "unrealized"], sort: { by: "trades", desc: true } };

export const tradeRowFields: Field<TradeCell>[] = [
  rowField("side", "Side", "Position", cell => cell.direction === "short" ? SHORT : LONG, { order: [LONG, SHORT], description: "Long or short" }),
  rowField("holding", "Holding period", "Position", cell => HOLDING_BUCKETS.find(bucket => bucket.id === cell.holding) ?? UNCLASSIFIED,
    { order: HOLDING_BUCKETS, ordinal: true, description: "From the first fill to flat (or now, while open)" }),
  rowField("account", "Account", "Position", cell => plainValue(cell.account_id, `${cell.broker_code.toUpperCase()} · ${cell.account_id}`), { description: "Broker account" }),
  rowField("currency", "Currency", "Position", cell => plainValue(cell.currency), { description: "Currency the trade is in" }),
  rowField("asset_type", "Product type", "Instrument", cell => productValue(cell.product_type), { description: "Broker product type: stock, ETF, option, future…" }),
];

export interface TradeTotals {
  trades: number; open: number; closed: number; valued: number; wins: number; losses: number;
  winRate: number | null; realized: string | null; net: string | null; unrealized: string | null;
}

/** Exact sums; a result is unavailable when any trade in it is unknown, and absent when none applies. */
export function tradeTotals(cells: TradeCell[]): TradeTotals {
  const count = (key: "open" | "closed" | "valued" | "wins" | "losses") => cells.reduce((total, cell) => total + cell[key], 0);
  const valued = cells.filter(cell => cell.valued > 0);
  const opened = cells.filter(cell => cell.open > 0);
  const totals = { open: count("open"), closed: count("closed"), valued: count("valued"), wins: count("wins"), losses: count("losses") };
  return {
    ...totals, trades: totals.open + totals.closed, winRate: totals.valued ? totals.wins / totals.valued : null,
    realized: valued.length ? sumDecimals(valued.map(cell => cell.realized)) : null,
    net: valued.length ? sumDecimals(valued.map(cell => cell.net)) : null,
    unrealized: opened.length ? sumDecimals(opened.map(cell => cell.unrealized)) : null,
  };
}

const TRADE_MEASURES: Measure<TradeTotals>[] = [
  { id: "trades", label: "Trades", value: totals => totals.trades, format: "count", defaultOn: true },
  { id: "open", label: "Open", value: totals => totals.open, format: "count", defaultOn: true },
  { id: "closed", label: "Closed", value: totals => totals.closed, format: "count", defaultOn: true },
  { id: "win_rate", label: "Win rate", title: "Closed trades with a positive realized result ÷ closed trades with a known result", value: totals => totals.winRate, format: "pct", defaultOn: true },
  { id: "realized", label: "Realized", title: "Closed trades, FIFO within the trade, before fees", value: totals => totals.realized, format: "money", tone: "signed" },
  { id: "net", label: "Closed net", title: "Realized minus fees in the trade's currency", value: totals => totals.net, format: "money", tone: "signed", bar: "diverging", defaultOn: true },
  { id: "unrealized", label: "Unrealized", title: "Open trades at the latest mark", value: totals => totals.unrealized, format: "money", tone: "signed", defaultOn: true },
];

export function TradePivotGrid({ view, cells, failed }: { view: CubePivot<TradeCell>; cells: TradeCell[]; failed: string[] }) {
  return <section className="trade-pivot" aria-label="Trades pivot">
    <CubeGrid view={view} cells={cells} measures={TRADE_MEASURES} aggregate={tradeTotals} weight={cell => cell.open + cell.closed}
      noun="trade" label="Trades pivot" money failed={failed} notices={failedNotice(failed, view.fields as Field<unknown>[])} />
  </section>;
}

/* ---------- Orders ---------- */

export const ORDER_DEFAULTS: PivotDefaults = { rows: [], vals: ["orders", "tagged", "untagged", "coverage"], sort: { by: "orders", desc: true } };

const BUY: AttrValue = { id: "buy", label: "Buy" };
const SELL: AttrValue = { id: "sell", label: "Sell" };

export const orderRowFields: Field<OrderCell>[] = [
  rowField("side", "Side", "Position", cell => cell.side === "buy" ? BUY : cell.side === "sell" ? SELL : UNCLASSIFIED, { order: [BUY, SELL], description: "Buy or sell" }),
  rowField("account", "Account", "Position", cell => plainValue(cell.account_id, `${cell.broker_code.toUpperCase()} · ${cell.account_id}`), { description: "Broker account" }),
  rowField("currency", "Currency", "Position", cell => plainValue(cell.currency), { description: "Currency the order traded in" }),
  rowField("asset_type", "Product type", "Instrument", cell => productValue(cell.product_type), { description: "Broker product type: stock, ETF, option, future…" }),
];

export interface OrderTotals { orders: number; tagged: number; untagged: number; notTaggable: number; coverage: number | null }

export function orderTotals(cells: OrderCell[]): OrderTotals {
  const count = (key: "orders" | "tagged" | "untagged" | "not_taggable") => cells.reduce((total, cell) => total + cell[key], 0);
  const tagged = count("tagged"), untagged = count("untagged");
  return { orders: count("orders"), tagged, untagged, notTaggable: count("not_taggable"), coverage: tagged + untagged ? tagged / (tagged + untagged) : null };
}

const ORDER_MEASURES: Measure<OrderTotals>[] = [
  { id: "orders", label: "Orders", value: totals => totals.orders, format: "count", bar: "magnitude", defaultOn: true },
  { id: "tagged", label: "Tagged", value: totals => totals.tagged, format: "count", defaultOn: true },
  { id: "untagged", label: "Needs tags", value: totals => totals.untagged, format: "count", defaultOn: true },
  { id: "not_taggable", label: "Not taggable", value: totals => totals.notTaggable, format: "count" },
  { id: "coverage", label: "Tagged share", title: "Tagged ÷ taggable orders", value: totals => totals.coverage, format: "pct", defaultOn: true },
];

export function OrderPivotGrid({ view, cells, failed }: { view: CubePivot<OrderCell>; cells: OrderCell[]; failed: string[] }) {
  return <section className="trade-pivot" aria-label="Orders pivot">
    <CubeGrid view={view} cells={cells} measures={ORDER_MEASURES} aggregate={orderTotals} weight={cell => cell.orders}
      noun="order" label="Orders pivot" money={false} failed={failed} notices={failedNotice(failed, view.fields as Field<unknown>[])} />
  </section>;
}

/** The row's label for the first API dimension in the layout, shown under the ticker. */
export function BucketLabel({ row, dimension }: { row: Attributed; dimension: Dimension | undefined }) {
  const value = dimension ? row.attributes?.[dimension.id] : undefined;
  return value ? <small className="trade-bucket-label">{value.label}</small> : null;
}
