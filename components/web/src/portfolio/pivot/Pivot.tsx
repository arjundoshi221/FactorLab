import { useEffect, useState, type ReactNode } from "react";

import { applyFilters, applySearch, columnBuckets, pivotMatrix, splitCells, type Field, type Measure, type MatrixNode } from "./engine";
import { PivotBar, type PivotBarOptions } from "./PivotBar";
import { allKeys, initialOpen, PivotGrid, type LeafSpec, type PivotSection } from "./PivotGrid";
import type { PivotController } from "./state";
import "./Pivot.css";

const PREFS = "factorlab.portfolio.pivot";

/** Compact numbers and heat tint, remembered in this browser for every pivot. */
function useDisplayPrefs(): [{ compact: boolean; heatmap: boolean }, (change: Partial<{ compact: boolean; heatmap: boolean }>) => void] {
  const [prefs, setPrefs] = useState(() => {
    try { return { compact: false, heatmap: true, ...JSON.parse(localStorage.getItem(PREFS) ?? "{}") as object }; }
    catch { return { compact: false, heatmap: true }; }
  });
  return [prefs, change => setPrefs(previous => {
    const next = { ...previous, ...change };
    try { localStorage.setItem(PREFS, JSON.stringify(next)); } catch { /* private mode: keep it for this page */ }
    return next;
  })];
}

export interface PivotProps<T, A> {
  /** Accessible name of the grid. */
  label: string;
  rows: T[];
  fields: Field<T>[];
  measures: Measure<A>[];
  aggregate: (rows: T[]) => A;
  pivot: PivotController;
  /** Text searched besides the grouping labels (symbol, name). */
  searchText: (row: T) => string;
  /**
   * Split rows into sections that never add up (currencies, account modes). The default is
   * one section. `build` gives the standard node tree for a section's rows.
   */
  sections?: (rows: T[], build: (rows: T[], prefix: string) => MatrixNode<T, A>[]) => Omit<PivotSection<T, A>, "cells">[];
  leaf?: LeafSpec<T, A>;
  nodeMeta?: (node: MatrixNode<T, A>, level: Field<T>) => ReactNode;
  leafNoun?: string;
  totalLabel?: string;
  options?: PivotBarOptions;
  /** Notes under the toolbar (classification failures, labelling in progress). */
  notices?: ReactNode;
  /** One line under the grid (units, sources). */
  footnote?: ReactNode;
  /** Extra tools in the toolbar (refresh). */
  tools?: ReactNode;
  /** Render only the toolbar (the page shows the result its own way, e.g. a treemap). */
  barOnly?: boolean;
  /** Field ids that are unavailable right now; they are dropped from the layout. */
  unavailable?: string[];
}

/** Resolve the layout's field ids against the catalogue, dropping unknown or unavailable ones. */
export function pivotLevels<T>(pivot: PivotController, fields: Field<T>[], unavailable: string[] = []): { levels: Field<T>[]; column: Field<T> | null } {
  const usable = (id: string) => !unavailable.includes(id) ? fields.find(field => field.id === id) ?? null : null;
  const levels = pivot.rows.map(usable).filter((field): field is Field<T> => field !== null);
  const column = pivot.cols ? usable(pivot.cols) : null;
  return { levels, column: column && !levels.includes(column) ? column : null };
}

/** Rows after the layout's filters and search. */
export function pivotRowsFor<T>(rows: T[], pivot: PivotController, fields: Field<T>[], searchText: (row: T) => string, levels: Field<T>[]): T[] {
  return applySearch(applyFilters(rows, fields, pivot.filters), pivot.query, searchText, levels);
}

/**
 * The portfolio pivot: configuration bar, then the grid. Rows are filtered and searched,
 * grouped by the Rows fields, split by the Columns field and summarised with the page's
 * `aggregate`; the URL holds the whole layout.
 */
export function Pivot<T, A>(props: PivotProps<T, A>) {
  const { label, rows, fields, measures, aggregate, pivot, searchText, leaf, nodeMeta, leafNoun, totalLabel, options, notices, footnote, tools, barOnly, unavailable = [] } = props;
  const [prefs, setPrefs] = useDisplayPrefs();
  const { levels, column } = pivotLevels(pivot, fields, unavailable);
  const shownMeasures = measures.filter(measure => pivot.vals.includes(measure.id));
  const visibleMeasures = shownMeasures.length ? shownMeasures : measures.filter(measure => measure.defaultOn);
  // A few hundred rows at most: recomputing per render keeps every figure in step with the data.
  const filtered = pivotRowsFor(rows, pivot, fields, searchText, levels);
  const columns = columnBuckets(filtered, column);
  const build = (members: T[], prefix: string) => pivotMatrix(members, levels, column, aggregate, prefix);
  const sections: PivotSection<T, A>[] = (props.sections ? props.sections(filtered, build) : [{ key: "all", rows: filtered, totals: aggregate(filtered), nodes: build(filtered, "all") }])
    .map(section => ({ ...section, cells: splitCells(section.rows, column, aggregate) }));

  const layoutKey = `${levels.map(level => level.id).join(",")}|${column?.id ?? ""}`;
  const [open, setOpen] = useState<Set<string>>(() => initialOpen(sections, levels.length));
  const [openFor, setOpenFor] = useState(layoutKey);
  useEffect(() => { if (openFor !== layoutKey) { setOpen(initialOpen(sections, levels.length)); setOpenFor(layoutKey); } }, [layoutKey, openFor, sections, levels.length]);
  const keys = allKeys(sections);
  const weigh = (members: T[]) => options?.count ? members.reduce((total, row) => total + (options.count as (row: T) => number)(row), 0) : members.length;
  const filteredOut = weigh(rows) - weigh(filtered);

  const displayTools = <>
    {!barOnly && levels.length > 0 && <div className="pv-seg" role="group" aria-label="Expand rows">
      <button type="button" onClick={() => setOpen(new Set(keys))} disabled={keys.every(key => open.has(key))}>Expand all</button>
      <button type="button" onClick={() => setOpen(new Set())} disabled={open.size === 0}>Collapse all</button></div>}
    {!barOnly && <div className="pv-seg" role="group" aria-label="Number display">
      <button type="button" aria-pressed={!prefs.compact} onClick={() => setPrefs({ compact: false })}>Exact</button>
      <button type="button" aria-pressed={prefs.compact} onClick={() => setPrefs({ compact: true })}>Compact</button></div>}
    {!barOnly && column && <button type="button" className="pv-toggle-btn" aria-pressed={prefs.heatmap} onClick={() => setPrefs({ heatmap: !prefs.heatmap })}>Heatmap</button>}
    {tools}
  </>;

  return <div className={`pv${barOnly ? " pv--bar-only" : ""}`}>
    <PivotBar fields={fields.filter(field => !unavailable.includes(field.id))} measures={measures} pivot={pivot} rows={rows} options={options}>{displayTools}</PivotBar>
    {notices}
    {!barOnly && <>
      {filteredOut > 0 && <p className="pv-filter-note" role="status">Showing {weigh(filtered).toLocaleString()} of {weigh(rows).toLocaleString()}{leafNoun ? ` ${leafNoun}s` : ""} · {filteredOut.toLocaleString()} hidden by filters or search
        <button type="button" className="pv-link" onClick={() => pivot.set({ filters: {}, query: "" })}>Clear</button></p>}
      {filtered.length === 0 && rows.length > 0 ? <div className="pv-empty-state"><strong>No rows match</strong><p>Nothing passes the current filters or search.</p>
        <button type="button" className="pv-link" onClick={() => pivot.set({ filters: {}, query: "" })}>Clear filters and search</button></div>
        : <PivotGrid label={label} sections={sections} levels={levels} column={column} columns={columns} measures={visibleMeasures}
          sort={pivot.sort} onSort={sort => pivot.set({ sort })} leaf={leaf} nodeMeta={nodeMeta} weigh={weigh} leafNoun={leafNoun} totalLabel={totalLabel}
          compact={prefs.compact} heatmap={prefs.heatmap} open={open} onOpen={setOpen} />}
      {footnote && <p className="pv-footnote">{footnote}</p>}
    </>}
  </div>;
}
