import { Fragment, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { toNumber } from "../../shared/market";
import { portfolioNumber } from "../PortfolioUI";
import { bucketKey, compareBy, formatMeasure, matrixKeys, measureNumber, measureScale, sortNodes, type ColumnBucket, type Field, type MatrixNode, type Measure, type PivotSort } from "./engine";

export interface PivotSection<T, A> {
  key: string;
  /** Shown as a band above the section when there are several sections. */
  title?: ReactNode;
  rows: T[];
  totals: A;
  /** Totals per column bucket over the whole section. */
  cells: Map<string, A>;
  nodes: MatrixNode<T, A>[];
}

export interface LeafSpec<T, A> {
  key: (row: T, index: number) => string;
  name: (row: T) => ReactNode;
  meta?: (row: T) => ReactNode;
  /** The row's own figures (defaults to the page aggregate of the single row). */
  totals: (row: T) => A;
  /** Leaf rows sort by this text when values tie. */
  sortText: (row: T) => string;
}

export interface PivotGridProps<T, A> {
  label: string;
  sections: PivotSection<T, A>[];
  levels: Field<T>[];
  column: Field<T> | null;
  columns: ColumnBucket[];
  measures: Measure<A>[];
  sort: PivotSort;
  onSort: (sort: PivotSort) => void;
  /** Leaves under the last level; omit for a grid of buckets only. */
  leaf?: LeafSpec<T, A>;
  /** Extra line under a group's name (badges, actions). */
  nodeMeta?: (node: MatrixNode<T, A>, level: Field<T>) => ReactNode;
  /** What a node's rows count for in its "N holdings" line (default: one each). */
  weigh?: (rows: T[]) => number;
  /** Unit for the count under a last-level group ("holding", "position"). */
  leafNoun?: string;
  compact: boolean;
  heatmap: boolean;
  totalLabel?: string;
  /** Open rows; owned by the caller so Expand/Collapse all can live in the toolbar. */
  open: Set<string>;
  onOpen: (open: Set<string>) => void;
}

/** Default open state: the first level open when there is more than one level. */
export function initialOpen<T, A>(sections: PivotSection<T, A>[], levels: number): Set<string> {
  return new Set(levels > 1 ? sections.flatMap(section => section.nodes.map(node => node.key)) : []);
}

export function allKeys<T, A>(sections: PivotSection<T, A>[]): string[] {
  return sections.flatMap(section => matrixKeys(section.nodes));
}

const plural = (count: number, noun: string) => `${count} ${noun}${count === 1 ? "" : "s"}`;

/** The figure in a cell: formatted value with tone, a bar or heat tint, or the measure's own content. */
function Cell<A>({ measure, totals, kind, compact, bar, heat, colKey, hover, start }: {
  measure: Measure<A>; totals: A | undefined; kind: "section" | "node" | "leaf" | "total"; compact: boolean;
  bar?: number; heat?: number; colKey?: string; hover?: boolean; start?: boolean;
}) {
  const raw = totals === undefined ? undefined : measure.value(totals);
  const number = toNumber(raw);
  const tone = measure.tone === "signed" && number !== null ? number > 0 ? "up" : number < 0 ? "down" : "flat" : "plain";
  const tint = heat !== undefined && number !== null && heat > 0
    ? `color-mix(in srgb, var(${measure.tone === "signed" ? number < 0 ? "--down" : "--up" : "--accent"}) ${Math.round(Math.min(1, Math.abs(number) / heat) * 32)}%, transparent)`
    : undefined;
  const content = totals !== undefined && measure.render
    ? measure.render(totals, { kind: kind === "total" ? "section" : kind, compact })
    : <span className={`pv-num pv-num--${tone}`} title={raw === null || raw === undefined ? "Unavailable" : String(raw)}>
      {formatMeasure(totals === undefined ? null : raw, measure.format, compact, value => portfolioNumber(value))}</span>;
  return <td className={`pv-cell${start ? " is-group-start" : ""}${hover ? " is-col-hover" : ""}${totals === undefined ? " is-empty" : ""}`} data-col={colKey} style={tint ? { background: tint } : undefined}>
    {totals === undefined ? <span className="pv-num pv-num--none" aria-label="No rows">·</span> : content}
    {bar !== undefined && number !== null && bar > 0 && (measure.bar === "diverging"
      ? <span className="pv-bar-d" aria-hidden="true"><i className={number < 0 ? "is-down" : "is-up"} style={number < 0 ? { right: "50%", width: `${Math.min(50, Math.abs(number) / bar * 50)}%` } : { left: "50%", width: `${Math.min(50, Math.abs(number) / bar * 50)}%` }} /></span>
      : <span className="pv-bar-m" aria-hidden="true"><i style={{ width: `${Math.min(100, Math.abs(number) / bar * 100)}%` }} /></span>)}
  </td>;
}

/**
 * The pivot as an accessible treegrid: sections, groups at any depth and their leaves, with
 * the same value columns everywhere. With a column field every measure is split per bucket
 * plus a Total. Arrow keys move between rows; → / ← open and close; Home/End jump.
 */
export function PivotGrid<T, A>(props: PivotGridProps<T, A>) {
  const { label, sections, levels, column, columns, measures, sort, onSort, leaf, nodeMeta, weigh = (rows: T[]) => rows.length, leafNoun = "holding", compact, heatmap, totalLabel = "Total", open, onOpen } = props;
  const [hoverCol, setHoverCol] = useState<string | null>(null);
  // Roving tab stop: the last focused row, else the first row.
  const [focused, setFocused] = useState<string | null>(null);
  const table = useRef<HTMLTableElement>(null);
  const matrix = column !== null && columns.length > 0;
  const ordinal = levels.map(level => Boolean(level.ordinal));

  // Bars scale per measure over all sections; heat per measure per column.
  const scales = useMemo(() => new Map(measures.map(measure => [measure.id, Math.max(0, ...sections.map(section => measureScale(section.nodes, measure)))])), [sections, measures]);
  const heats = useMemo(() => new Map(matrix && heatmap ? measures.flatMap(measure => columns.map(col => [`${measure.id}@${col.key}`, Math.max(0, ...sections.map(section => measureScale(section.nodes, measure, col.key)))] as const)) : []), [sections, measures, columns, matrix, heatmap]);

  const toggle = (key: string) => { const next = new Set(open); if (next.has(key)) next.delete(key); else next.add(key); onOpen(next); };
  const sortButton = (by: string, text: ReactNode, col?: string, title?: string) => {
    const active = sort.by === by && sort.col === col;
    return <button type="button" className={`pv-sort${active ? " is-active" : ""}`} title={title} onClick={() => onSort(active ? { by, col, desc: !sort.desc } : { by, col, desc: by !== "label" })}>
      {text}<span className="pv-sort__arrow" aria-hidden="true">{active ? sort.desc ? "↓" : "↑" : "↕"}</span></button>;
  };
  const ariaSort = (by: string, col?: string) => sort.by === by && sort.col === col ? sort.desc ? "descending" as const : "ascending" as const : undefined;

  const valueCells = (totals: A | undefined, cells: Map<string, A> | null, kind: "section" | "node" | "leaf" | "total", leafCol?: string) => matrix
    ? <>{columns.map(col => measures.map((measure, index) => <Cell key={`${col.key}/${measure.id}`} start={index === 0} measure={measure} kind={kind} compact={compact} colKey={col.key} hover={hoverCol === col.key}
        totals={kind === "leaf" ? (leafCol === col.key ? totals : undefined) : cells?.get(col.key)}
        heat={kind === "node" || kind === "leaf" ? heats.get(`${measure.id}@${col.key}`) : undefined} />))}
      {measures.map((measure, index) => <Cell key={`total/${measure.id}`} start={index === 0} measure={measure} kind={kind} compact={compact} totals={totals} colKey="__total" hover={hoverCol === "__total"} />)}</>
    : <>{measures.map(measure => <Cell key={measure.id} measure={measure} kind={kind} compact={compact} totals={totals}
        bar={(kind === "node" || kind === "leaf") && measure.bar ? scales.get(measure.id) : undefined} />)}</>;

  const leafCompare = (a: T, b: T) => {
    if (!leaf) return 0;
    const measure = measures.find(item => item.id === sort.by);
    if (sort.by === "label") return leaf.sortText(a).localeCompare(leaf.sortText(b)) * (sort.desc ? -1 : 1);
    const value = (row: T) => {
      const totals = leaf.totals(row);
      if (sort.col !== undefined && column && bucketKey(column.valueOf(row)) !== sort.col) return null;
      return measureNumber(measure, totals);
    };
    return compareBy(sort.desc)(value(a), value(b)) || leaf.sortText(a).localeCompare(leaf.sortText(b));
  };

  // With no row levels the grid is a flat list of leaves.
  const flat = levels.length === 0 && Boolean(leaf);
  const firstRow = flat && leaf
    ? sections.map(section => { const first = [...section.rows].sort(leafCompare)[0]; return first === undefined ? undefined : `${section.key}#${leaf.key(first, 0)}`; }).find(Boolean)
    : sections.map(section => sortNodes(section.nodes, sort, measures, ordinal[0])[0]?.key).find(Boolean);
  const topKeys = new Set(sections.flatMap(section => section.nodes.map(node => node.key)));
  const visible = (key: string): boolean => {
    if (flat) return true;
    const parent = key.includes("#") ? key.slice(0, key.indexOf("#")) : topKeys.has(key) ? null : key.slice(0, key.lastIndexOf("/"));
    return parent === null || (open.has(parent) && visible(parent));
  };
  const tabKey = focused && visible(focused) ? focused : firstRow;
  const guides = (depth: number) => Array.from({ length: depth }, (_, index) => <span key={index} className="pv-guide" aria-hidden="true" />);

  /** Leaves under `parent` (a node key, or a section key when there are no levels). */
  const leafRows = (rows: T[], parent: string, depth: number): ReactNode[] => !leaf ? [] : [...rows].sort(leafCompare).map((row, index) => {
    const key = `${parent}#${leaf.key(row, index)}`;
    return <tr key={key} data-key={key} data-parent={depth ? "1" : "0"} tabIndex={key === tabKey ? 0 : -1} onFocus={() => setFocused(key)} aria-level={depth + 1} className="pv-row pv-row--leaf">
      <th scope="row" className="pv-name"><div className="pv-name__inner">{guides(depth)}<span className="pv-toggle pv-toggle--none" aria-hidden="true" />
        <div className="pv-name__text"><span className="pv-name__label pv-name__label--leaf">{leaf.name(row)}</span>{leaf.meta && <span className="pv-name__meta">{leaf.meta(row)}</span>}</div></div></th>
      {valueCells(leaf.totals(row), null, "leaf", column ? bucketKey(column.valueOf(row)) : undefined)}
    </tr>;
  });

  const nodeRows = (node: MatrixNode<T, A>, path: string[], where: string): ReactNode[] => {
    const level = levels[node.depth];
    const isOpen = open.has(node.key);
    const hasLeaves = node.children.length === 0 && Boolean(leaf) && node.rows.length > 0;
    const expandable = node.children.length > 0 || hasLeaves;
    const name = [...path, node.value.label];
    const nextLevel = levels[node.depth + 1];
    const count = node.children.length && nextLevel ? plural(node.children.length, nextLevel.label.toLowerCase()) : plural(weigh(node.rows), leafNoun);
    const swatch = node.depth === 0 && node.value.id !== null ? (level?.order ?? []).findIndex(value => value.id === node.value.id) : -1;
    return [<tr key={node.key} data-key={node.key} data-parent={path.length ? "1" : "0"} tabIndex={node.key === tabKey ? 0 : -1} onFocus={() => setFocused(node.key)} aria-level={node.depth + 1} aria-expanded={expandable ? isOpen : undefined}
      className={`pv-row pv-row--d${Math.min(node.depth, 3)}${isOpen ? " is-open" : ""}${node.value.id === null ? " is-unclassified" : ""}`}>
      <th scope="row" className="pv-name">
        <div className="pv-name__inner">{guides(node.depth)}
          {expandable ? <button type="button" tabIndex={-1} className="pv-toggle" aria-expanded={isOpen} aria-label={`${isOpen ? "Collapse" : "Expand"} ${name.join(" › ")}${where ? ` (${where})` : ""}`} onClick={() => toggle(node.key)}>
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m9 5 7 7-7 7" /></svg></button>
            : <span className="pv-toggle pv-toggle--none" aria-hidden="true" />}
          {node.depth === 0 && <span className="pv-swatch" aria-hidden="true" style={{ background: swatch >= 0 ? `var(--series-${(swatch % 8) + 1})` : node.value.id === null ? "var(--line-3)" : "var(--accent)" }} />}
          <div className="pv-name__text"><span className="pv-name__label">{node.value.label}</span>
            <span className="pv-name__meta"><span>{count}</span>{level && nodeMeta?.(node, level)}</span></div>
        </div>
      </th>
      {valueCells(node.totals, node.cells, "node")}
    </tr>,
    ...(!isOpen ? [] : node.children.length
      ? sortNodes(node.children, sort, measures, ordinal[node.depth + 1]).flatMap(child => nodeRows(child, name, where))
      : leaf ? leafRows(node.rows, node.key, node.depth + 1) : [])];
  };

  /** Roving focus over the visible rows. */
  const onKeyDown = (event: KeyboardEvent<HTMLTableElement>) => {
    const row = (event.target as HTMLElement).closest<HTMLTableRowElement>("tr[data-key]");
    if (!row || !table.current || (event.target as HTMLElement).closest("button, a, input") && event.target !== row) return;
    const rows = [...table.current.querySelectorAll<HTMLTableRowElement>("tr[data-key]")];
    const index = rows.indexOf(row);
    const focus = (target: HTMLTableRowElement | undefined) => { if (target) { event.preventDefault(); target.focus(); } };
    const key = row.dataset.key!;
    const level = Number(row.getAttribute("aria-level"));
    switch (event.key) {
      case "ArrowDown": focus(rows[index + 1]); break;
      case "ArrowUp": focus(rows[index - 1]); break;
      case "Home": focus(rows[0]); break;
      case "End": focus(rows[rows.length - 1]); break;
      case "ArrowRight":
        if (row.getAttribute("aria-expanded") === "false") { event.preventDefault(); toggle(key); }
        else if (row.getAttribute("aria-expanded") === "true") focus(rows[index + 1]);
        break;
      case "ArrowLeft":
        if (row.getAttribute("aria-expanded") === "true") { event.preventDefault(); toggle(key); }
        else focus(rows.slice(0, index).reverse().find(item => Number(item.getAttribute("aria-level")) < level));
        break;
      case "Enter": case " ":
        if (row.hasAttribute("aria-expanded")) { event.preventDefault(); toggle(key); }
        break;
    }
  };

  const multi = sections.length > 1;
  const colCount = 1 + measures.length * (matrix ? columns.length + 1 : 1);

  return <div className="pv-scroll" role="region" aria-label={label} tabIndex={-1}>
    <table ref={table} className={`pv-grid${matrix ? " pv-grid--matrix" : ""}${compact ? " is-compact" : ""}`} role="treegrid" aria-label={label} onKeyDown={onKeyDown}
      onMouseOver={event => { if (!matrix) return; const col = (event.target as HTMLElement).closest<HTMLElement>("[data-col]")?.dataset.col ?? null; if (col !== hoverCol) setHoverCol(col); }}
      onMouseLeave={() => setHoverCol(null)}>
      <thead>
        <tr>
          <th scope="col" className="pv-head pv-name" rowSpan={matrix ? 2 : 1} aria-sort={ariaSort("label")}>{sortButton("label", levels.map(level => level.label).join(" › ") || label)}</th>
          {matrix ? <>{columns.map(col => <th key={col.key} scope="colgroup" colSpan={measures.length} className={`pv-head pv-head--group${hoverCol === col.key ? " is-col-hover" : ""}`} data-col={col.key}>
            <span className="pv-head__bucket">{col.value.label}</span></th>)}
            <th scope="colgroup" colSpan={measures.length} className="pv-head pv-head--group pv-head--total" data-col="__total"><span className="pv-head__bucket">Total</span></th></>
            : measures.map(measure => <th key={measure.id} scope="col" className="pv-head pv-head--num" aria-sort={ariaSort(measure.id)}>{sortButton(measure.id, measure.label, undefined, measure.title)}</th>)}
        </tr>
        {matrix && <tr className="pv-head-row2">
          {columns.map(col => measures.map((measure, index) => <th key={`${col.key}/${measure.id}`} scope="col" className={`pv-head pv-head--num${index === 0 ? " is-group-start" : ""}${hoverCol === col.key ? " is-col-hover" : ""}`} data-col={col.key} aria-sort={ariaSort(measure.id, col.key)}>
            {sortButton(measure.id, measure.label, col.key, `${col.value.label} · ${measure.title ?? measure.label}`)}</th>))}
          {measures.map((measure, index) => <th key={`total/${measure.id}`} scope="col" className={`pv-head pv-head--num pv-head--total${index === 0 ? " is-group-start" : ""}`} data-col="__total" aria-sort={ariaSort(measure.id)}>{sortButton(measure.id, measure.label, undefined, `Total · ${measure.title ?? measure.label}`)}</th>)}
        </tr>}
      </thead>
      {sections.map(section => <Fragment key={section.key}>
        <tbody aria-label={typeof section.title === "string" ? section.title : undefined}>
          {multi && <tr className="pv-section"><th scope="rowgroup" className="pv-name">{section.title}</th>{valueCells(section.totals, section.cells, "section")}</tr>}
          {flat ? leafRows(section.rows, section.key, 0) : sortNodes(section.nodes, sort, measures, ordinal[0]).flatMap(node => nodeRows(node, [], typeof section.title === "string" && multi ? section.title : ""))}
          {(flat ? section.rows.length : section.nodes.length) === 0 && <tr><td className="pv-empty" colSpan={colCount}>Nothing to show.</td></tr>}
        </tbody>
      </Fragment>)}
      {!multi && sections[0] && (flat ? sections[0].rows.length : sections[0].nodes.length) > 0 && <tfoot><tr className="pv-total"><th scope="row" className="pv-name">{totalLabel}</th>{valueCells(sections[0].totals, sections[0].cells, "total")}</tr></tfoot>}
    </table>
  </div>;
}
