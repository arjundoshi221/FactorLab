/**
 * The shared portfolio pivot: rows grouped by any number of fields, optionally split by
 * one column field, with page-supplied measures, filters, search and sorting. Figures are
 * never computed here: each page's `aggregate` (exact decimal sums, unavailable-is-null)
 * produces the totals and a measure only reads one value out of them.
 */
import type { ReactNode } from "react";

import { toNumber } from "../../shared/market";
import { pivotRows, type Level } from "../pivot";
import type { AttrValue } from "../types";

/** Field-list categories, in display order. */
export const FIELD_GROUPS = ["Tags", "Position", "Instrument", "Classification", "Size & style"] as const;
export type FieldGroup = (typeof FIELD_GROUPS)[number];

/** A field the pivot can group, split or filter by. */
export interface Field<T> extends Level<T> {
  group: FieldGroup;
  description?: string;
  /** "api" fields need `dims=` on the request; the rest are read from the rows. */
  source: "tag" | "api" | "row";
  /** Buckets keep their order in menus (size buckets) rather than sorting by label. */
  ordinal?: boolean;
}

export type MeasureFormat = "money" | "pct" | "count" | "beta" | "qty";

/** One value column. `value` reads it from the page's totals type `A`. */
export interface Measure<A> {
  id: string;
  label: string;
  /** Header tooltip. */
  title?: string;
  value: (totals: A) => string | number | null | undefined;
  format: MeasureFormat;
  /** Signed values get up/down colour and a sign; neutral ones stay ink. */
  tone?: "signed" | "neutral";
  /** Inline bar in the single-column layout. */
  bar?: "diverging" | "magnitude";
  /** Shown until the user picks measures. */
  defaultOn?: boolean;
  /** Custom cell content (it replaces the formatted figure); `ctx` says where the cell is. */
  render?: (totals: A, ctx: CellContext) => ReactNode;
}

export interface CellContext { kind: "section" | "node" | "leaf"; compact: boolean }

export interface MatrixNode<T, A> {
  /** Unique within the grid: the path of bucket keys. */
  key: string;
  value: AttrValue;
  depth: number;
  rows: T[];
  totals: A;
  /** Totals per column bucket key (only buckets with rows). */
  cells: Map<string, A>;
  children: MatrixNode<T, A>[];
}

export interface ColumnBucket { key: string; value: AttrValue }

/** Bucket key: the bucket id, or "~" for Unclassified/Untagged. */
export const bucketKey = (value: AttrValue) => value.id ?? "~";

/** Column buckets for `level` over `rows`, in the level's order with Unclassified last. */
export function columnBuckets<T>(rows: T[], level: Level<T> | null): ColumnBucket[] {
  if (!level) return [];
  return pivotRows(rows, level.valueOf, level.order).map(bucket => ({ key: bucketKey(bucket.value), value: bucket.value }));
}

/** Totals of `rows` per column bucket. */
export function splitCells<T, A>(rows: T[], level: Level<T> | null, aggregate: (rows: T[]) => A): Map<string, A> {
  const cells = new Map<string, A>();
  if (!level) return cells;
  const split = new Map<string, T[]>();
  for (const row of rows) {
    const key = bucketKey(level.valueOf(row));
    split.set(key, [...(split.get(key) ?? []), row]);
  }
  for (const [key, members] of split) cells.set(key, aggregate(members));
  return cells;
}

/**
 * Rows grouped level by level, every node carrying its totals and, when `column` is set,
 * its totals per column bucket. Keys start with `prefix` so sections never collide.
 */
export function pivotMatrix<T, A>(rows: T[], levels: Level<T>[], column: Level<T> | null, aggregate: (rows: T[]) => A, prefix = "", depth = 0): MatrixNode<T, A>[] {
  const [level, ...rest] = levels;
  if (!level) return [];
  return pivotRows(rows, level.valueOf, level.order).map(bucket => {
    const key = `${prefix}/${level.id}:${bucketKey(bucket.value)}`;
    return {
      key, value: bucket.value, depth, rows: bucket.rows, totals: aggregate(bucket.rows),
      cells: splitCells(bucket.rows, column, aggregate),
      children: pivotMatrix(bucket.rows, rest, column, aggregate, key, depth + 1),
    };
  });
}

/** Every node key, for "Expand all". */
export function matrixKeys<T, A>(nodes: MatrixNode<T, A>[]): string[] {
  return nodes.flatMap(node => [node.key, ...matrixKeys(node.children)]);
}

/** Selected bucket keys per field id; a field absent from the map is not filtered. */
export type PivotFilters = Record<string, string[]>;

/** Rows whose bucket is selected in every filtered field. Unknown fields are ignored. */
export function applyFilters<T>(rows: T[], fields: Field<T>[], filters: PivotFilters): T[] {
  const active = Object.entries(filters).flatMap(([id, keys]) => {
    const field = fields.find(item => item.id === id);
    return field ? [{ field, keys: new Set(keys) }] : [];
  });
  if (!active.length) return rows;
  return rows.filter(row => active.every(({ field, keys }) => keys.has(bucketKey(field.valueOf(row)))));
}

/** Rows matching every word of `query` in their own text or any grouping label. */
export function applySearch<T>(rows: T[], query: string, text: (row: T) => string, fields: Field<T>[] = []): T[] {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return rows;
  return rows.filter(row => {
    const haystack = [text(row), ...fields.map(field => field.valueOf(row).label)].join(" ").toLowerCase();
    return words.every(word => haystack.includes(word));
  });
}

/** Buckets present in `rows` for `field`, with row counts, for the filter menu. */
export function bucketCounts<T>(rows: T[], field: Field<T>, weight?: (row: T) => number): { key: string; value: AttrValue; count: number }[] {
  return pivotRows(rows, field.valueOf, field.order).map(bucket => ({ key: bucketKey(bucket.value), value: bucket.value, count: weight ? bucket.rows.reduce((total, row) => total + weight(row), 0) : bucket.rows.length }));
}

export interface PivotSort { by: string; col?: string; desc: boolean }

/** Numeric sort value of a measure; strings are exact decimals. */
export function measureNumber<A>(measure: Measure<A> | undefined, totals: A | undefined): number | null {
  if (!measure || totals === undefined) return null;
  return toNumber(measure.value(totals));
}

/**
 * Compare two values for a sort: unavailable always last whatever the direction, and
 * Unclassified/Untagged (`id` null) after every classified bucket.
 */
export function compareBy(desc: boolean) {
  return (a: number | null, b: number | null) => a === null ? (b === null ? 0 : 1) : b === null ? -1 : desc ? b - a : a - b;
}

export function sortNodes<T, A>(nodes: MatrixNode<T, A>[], sort: PivotSort, measures: Measure<A>[], ordinal = false): MatrixNode<T, A>[] {
  const measure = measures.find(item => item.id === sort.by);
  const compare = compareBy(sort.desc);
  const value = (node: MatrixNode<T, A>) => measureNumber(measure, sort.col ? node.cells.get(sort.col) : node.totals);
  return nodes.map((node, index) => ({ node, index })).sort((a, b) =>
    Number(a.node.value.id === null) - Number(b.node.value.id === null)
    || (sort.by === "label" ? (ordinal ? a.index - b.index : a.node.value.label.localeCompare(b.node.value.label)) * (sort.desc ? -1 : 1) : 0)
    || compare(value(a.node), value(b.node))
    || a.index - b.index).map(item => item.node);
}

const COMPACT = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

/**
 * Display text for a measure value. Money keeps the exact decimal string (rounded to cents)
 * unless `compact`; unavailable is an em dash, never 0.
 */
export function formatMeasure(value: string | number | null | undefined, format: MeasureFormat, compact: boolean, fullMoney: (value: string | number) => string): string {
  if (value === null || value === undefined || value === "") return "—";
  const number = toNumber(value);
  if (number === null) return String(value);
  const sign = number < 0 ? "−" : "";
  switch (format) {
    case "pct": return `${sign}${Math.abs(number * 100).toFixed(1)}%`;
    case "count": return `${sign}${Math.abs(number).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
    case "beta": return `${sign}${Math.abs(number).toFixed(2)}`;
    case "qty": return compact ? `${sign}${COMPACT.format(Math.abs(number))}` : `${sign}${Math.abs(number).toLocaleString("en-US", { maximumFractionDigits: 6 })}`;
    default: return compact ? `${sign}${COMPACT.format(Math.abs(number))}` : fullMoney(value);
  }
}

/** Largest absolute value per measure (and column), to scale bars and heat tints. */
export function measureScale<T, A>(nodes: MatrixNode<T, A>[], measure: Measure<A>, col?: string): number {
  let max = 0;
  const visit = (list: MatrixNode<T, A>[]) => {
    for (const node of list) {
      const value = measureNumber(measure, col === undefined ? node.totals : node.cells.get(col));
      if (value !== null) max = Math.max(max, Math.abs(value));
      visit(node.children);
    }
  };
  visit(nodes);
  return max;
}
