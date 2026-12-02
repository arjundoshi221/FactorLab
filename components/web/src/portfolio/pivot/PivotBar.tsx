import { useState, type DragEvent, type ReactNode } from "react";

import { bucketCounts, type Field, type Measure } from "./engine";
import { groupedFields } from "./fields";
import { Popover } from "./Popover";
import type { PivotController } from "./state";

type Well = "rows" | "cols";

export interface PivotBarOptions {
  /** Offer a column field (default true). */
  columns?: boolean;
  /** Offer the measure picker (default true). */
  measures?: boolean;
  /** Offer filters and search (default true). */
  filters?: boolean;
  /** Offer the search box (default true; off where the page has its own ticker search). */
  search?: boolean;
  /** What a row counts for in filter value counts (default 1; e.g. trades in a cell). */
  count?: (row: never) => number;
  /** Fewest row levels (the tag pages keep one). */
  minRows?: number;
}

const Icon = ({ d }: { d: string }) => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>;
const ICONS = {
  rows: "M4 6h16M4 12h10M4 18h6", cols: "M6 4v16M12 4v10M18 4v6", values: "M5 19V9M12 19V5M19 19v-7",
  filter: "M4 5h16l-6 8v5l-4 2v-7z", search: "m16 16 4.5 4.5M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13z", plus: "M12 5v14M5 12h14",
};

/** Searchable, grouped list of fields; `onPick` adds one. */
function FieldList<T>({ fields, used, onPick, close }: { fields: Field<T>[]; used: string[]; onPick: (id: string) => void; close: () => void }) {
  const [query, setQuery] = useState("");
  const match = (field: Field<T>) => `${field.label} ${field.description ?? ""} ${field.group}`.toLowerCase().includes(query.trim().toLowerCase());
  const groups = groupedFields(fields.filter(match));
  return <div className="pv-fields">
    <label className="pv-fields__search"><Icon d={ICONS.search} /><input data-autofocus aria-label="Search fields" placeholder="Search fields" value={query} onChange={event => setQuery(event.target.value)} /></label>
    <div className="pv-fields__list">
      {groups.map(([group, members]) => <section key={group} aria-label={group}><h4>{group}</h4>
        <ul>{members.map(field => {
          const inUse = used.includes(field.id);
          return <li key={field.id}><button type="button" disabled={inUse} onClick={() => { onPick(field.id); close(); }}>
            <span className="pv-fields__name">{field.label}{inUse && <em>In use</em>}</span>
            {field.description && <span className="pv-fields__desc">{field.description}</span>}
          </button></li>;
        })}</ul></section>)}
      {groups.length === 0 && <p className="pv-muted">No field matches “{query}”.</p>}
    </div>
  </div>;
}

/** The values of one filtered field, with counts; at least one stays selected. */
function FilterValues<T>({ field, rows, selected, onChange, count }: { field: Field<T>; rows: T[]; selected: string[] | undefined; onChange: (keys: string[] | null) => void; count?: (row: T) => number }) {
  const buckets = bucketCounts(rows, field, count);
  const chosen = new Set(selected ?? buckets.map(bucket => bucket.key));
  const set = (keys: string[]) => onChange(keys.length === buckets.length && buckets.every(bucket => keys.includes(bucket.key)) ? null : keys);
  return <div className="pv-values">
    <div className="pv-values__head"><strong>{field.label}</strong>
      <span><button type="button" className="pv-link" onClick={() => onChange(null)}>All</button></span></div>
    <ul>{buckets.map(bucket => <li key={bucket.key}>
      <label><input type="checkbox" checked={chosen.has(bucket.key)} disabled={chosen.has(bucket.key) && chosen.size === 1}
        onChange={event => set(event.target.checked ? [...chosen, bucket.key] : [...chosen].filter(key => key !== bucket.key))} />
        <span className="pv-values__label">{bucket.value.label}</span><span className="pv-values__count">{bucket.count}</span></label>
      <button type="button" className="pv-link" aria-label={`Only ${bucket.value.label}`} onClick={() => set([bucket.key])}>Only</button>
    </li>)}</ul>
  </div>;
}

/**
 * The pivot's configuration strip: Rows and Columns wells (drag chips between them or use
 * the buttons), the measure picker, filter chips and search.
 */
export function PivotBar<T, A>({ fields, measures, pivot, rows, options = {}, children }: {
  fields: Field<T>[]; measures: Measure<A>[]; pivot: PivotController;
  /** Every row before filtering, for the filter menus' counts. */
  rows: T[];
  options?: PivotBarOptions;
  /** Extra tools at the end of the strip (display toggles, refresh). */
  children?: ReactNode;
}) {
  const { columns = true, measures: pickMeasures = true, filters = true, minRows = 0, search = true } = options;
  const count = options.count as ((row: T) => number) | undefined;
  const [dragging, setDragging] = useState<{ well: Well; id: string } | null>(null);
  const [over, setOver] = useState<Well | null>(null);
  const name = (id: string) => fields.find(field => field.id === id)?.label ?? id;
  const known = (ids: string[]) => ids.filter(id => fields.some(field => field.id === id));
  const rowIds = known(pivot.rows);
  const colId = pivot.cols && fields.some(field => field.id === pivot.cols) ? pivot.cols : null;
  const used = [...rowIds, ...(colId ? [colId] : [])];

  const moveRow = (from: number, to: number) => {
    if (to < 0 || to >= rowIds.length || from === to) return;
    const next = [...rowIds];
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    pivot.set({ rows: next });
  };
  const toColumns = (id: string) => pivot.set({ rows: rowIds.filter(item => item !== id), cols: id });
  const toRows = (id: string, at = rowIds.length) => {
    const next = rowIds.filter(item => item !== id);
    next.splice(Math.min(at, next.length), 0, id);
    pivot.set({ rows: next, cols: colId === id ? null : colId });
  };
  const canRemoveRow = rowIds.length > minRows;
  const drop = (well: Well, index?: number) => (event: DragEvent) => {
    event.preventDefault(); setOver(null);
    if (!dragging) return;
    if (well === "cols" && columns) { if (dragging.well === "rows" && rowIds.length - 1 < minRows) return; toColumns(dragging.id); }
    else if (well === "rows") {
      if (dragging.well === "rows") moveRow(rowIds.indexOf(dragging.id), index ?? rowIds.length - 1);
      else toRows(dragging.id, index);
    }
    setDragging(null);
  };
  const dragProps = (well: Well, id: string) => ({
    draggable: true,
    onDragStart: (event: DragEvent) => { setDragging({ well, id }); event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", id); },
    onDragEnd: () => { setDragging(null); setOver(null); },
  });
  const wellProps = (well: Well) => ({
    onDragOver: (event: DragEvent) => { if (dragging) { event.preventDefault(); setOver(well); } },
    onDragLeave: () => setOver(null),
    onDrop: drop(well),
  });

  const activeFilters = Object.entries(pivot.filters).filter(([id]) => fields.some(field => field.id === id));
  const chosen = measures.filter(measure => pivot.vals.includes(measure.id));

  return <div className="pv-bar" role="toolbar" aria-label="Pivot layout">
    <div className="pv-bar__layout">
      <div className={`pv-well${over === "rows" ? " is-over" : ""}`} {...wellProps("rows")}>
        <span className="pv-well__label" id="pv-rows-label"><Icon d={ICONS.rows} />Rows</span>
        <ol className="pv-chips" aria-labelledby="pv-rows-label">
          {rowIds.map((id, index) => <li key={id} className={`pv-chip${dragging?.id === id ? " is-dragging" : ""}`} {...dragProps("rows", id)}
            onDragOver={event => { if (dragging) { event.preventDefault(); event.stopPropagation(); setOver("rows"); } }} onDrop={event => { event.stopPropagation(); drop("rows", index)(event); }}>
            {index > 0 && <span className="pv-chip__sep" aria-hidden="true">›</span>}
            <span className="pv-chip__grip" aria-hidden="true" />
            <span className="pv-chip__name">{name(id)}</span>
            <span className="pv-chip__tools">
              <button type="button" aria-label={`Move ${name(id)} earlier`} disabled={index === 0} onClick={() => moveRow(index, index - 1)}>‹</button>
              <button type="button" aria-label={`Move ${name(id)} later`} disabled={index === rowIds.length - 1} onClick={() => moveRow(index, index + 1)}>›</button>
              {columns && <button type="button" aria-label={`Move ${name(id)} to columns`} disabled={!canRemoveRow} onClick={() => toColumns(id)}>⇥</button>}
              <button type="button" aria-label={`Remove ${name(id)}`} disabled={!canRemoveRow} onClick={() => pivot.set({ rows: rowIds.filter(item => item !== id) })}>×</button>
            </span>
          </li>)}
          {rowIds.length === 0 && <li className="pv-chips__empty">No grouping</li>}
        </ol>
        {used.length < fields.length && <Popover label="Add row level" className="pv-add" panelClassName="pv-panel--fields" button={<><Icon d={ICONS.plus} />Add</>}>
          {close => <FieldList fields={fields} used={used} onPick={id => pivot.set({ rows: [...rowIds, id] })} close={close} />}
        </Popover>}
      </div>

      {columns && <div className={`pv-well pv-well--cols${over === "cols" ? " is-over" : ""}`} {...wellProps("cols")}>
        <span className="pv-well__label"><Icon d={ICONS.cols} />Columns</span>
        {colId ? <span className={`pv-chip pv-chip--col${dragging?.id === colId ? " is-dragging" : ""}`} {...dragProps("cols", colId)}>
          <span className="pv-chip__grip" aria-hidden="true" />
          <span className="pv-chip__name">{name(colId)}</span>
          <span className="pv-chip__tools">
            <button type="button" aria-label={`Move ${name(colId)} to rows`} onClick={() => toRows(colId)}>⇤</button>
            <button type="button" aria-label={`Remove ${name(colId)} from columns`} onClick={() => pivot.set({ cols: null })}>×</button>
          </span>
        </span> : <Popover label="Split columns by" className="pv-add" panelClassName="pv-panel--fields" button={<><Icon d={ICONS.plus} />Split</>}>
          {close => <FieldList fields={fields} used={used} onPick={id => pivot.set({ cols: id })} close={close} />}
        </Popover>}
      </div>}

      {pickMeasures && measures.length > 1 && <Popover label="Choose values" className="pv-measures" panelClassName="pv-panel--values"
        button={<><Icon d={ICONS.values} />Values <span className="pv-count">{chosen.length}</span></>}>
        {() => <fieldset className="pv-measure-list"><legend>Values</legend>
          {measures.map(measure => {
            const on = pivot.vals.includes(measure.id);
            return <label key={measure.id} title={measure.title}><input type="checkbox" checked={on} disabled={on && chosen.length === 1}
              onChange={() => pivot.set({ vals: measures.filter(item => item.id === measure.id ? !on : pivot.vals.includes(item.id)).map(item => item.id) })} />{measure.label}</label>;
          })}
          <button type="button" className="pv-link" onClick={() => pivot.set({ vals: measures.filter(measure => measure.defaultOn).map(measure => measure.id) })}>Default values</button>
        </fieldset>}
      </Popover>}
      {children && <div className="pv-bar__tools">{children}</div>}
    </div>

    {filters && <div className="pv-bar__filters">
      {search && <label className="pv-search"><Icon d={ICONS.search} /><input aria-label="Search the pivot" placeholder="Search symbols and groups" value={pivot.query} onChange={event => pivot.set({ query: event.target.value })} />
        {pivot.query && <button type="button" aria-label="Clear search" onClick={() => pivot.set({ query: "" })}>×</button>}</label>}
      {activeFilters.map(([id, keys]) => {
        const field = fields.find(item => item.id === id)!;
        const total = bucketCounts(rows, field).length;
        const label = keys.length === 1 ? (bucketCounts(rows, field).find(bucket => bucket.key === keys[0])?.value.label ?? keys[0]) : `${keys.length} of ${total}`;
        return <span key={id} className="pv-filter">
          <Popover label={`Filter ${field.label}`} className="pv-filter__pop" panelClassName="pv-panel--filter" button={<><span className="pv-filter__field">{field.label}</span><span className="pv-filter__value">{label}</span></>}>
            {() => <FilterValues field={field} rows={rows} count={count} selected={keys} onChange={next => pivot.set({ filters: withFilter(pivot.filters, id, next) })} />}
          </Popover>
          <button type="button" className="pv-filter__remove" aria-label={`Remove ${field.label} filter`} onClick={() => pivot.set({ filters: withFilter(pivot.filters, id, null) })}>×</button>
        </span>;
      })}
      <AddFilter fields={fields} rows={rows} pivot={pivot} count={count} />
      {pivot.customised && <button type="button" className="pv-link pv-reset" onClick={pivot.reset}>Reset view</button>}
    </div>}
  </div>;
}

function withFilter(filters: Record<string, string[]>, id: string, keys: string[] | null) {
  const next = { ...filters };
  if (keys === null) delete next[id]; else next[id] = keys;
  return next;
}

/** "+ Filter": pick a field, then its values, in one popover. */
function AddFilter<T>({ fields, rows, pivot, count }: { fields: Field<T>[]; rows: T[]; pivot: PivotController; count?: (row: T) => number }) {
  const [field, setField] = useState<Field<T> | null>(null);
  const available = fields.filter(item => !(item.id in pivot.filters));
  if (!available.length) return null;
  return <Popover label="Add filter" className="pv-add pv-add--filter" panelClassName={field ? "pv-panel--filter" : "pv-panel--fields"} button={<><Icon d={ICONS.filter} />Filter</>}>
    {close => field
      ? <div><button type="button" className="pv-link pv-back" onClick={() => setField(null)}>‹ Fields</button>
        <FilterValues field={field} rows={rows} count={count} selected={pivot.filters[field.id]} onChange={keys => { pivot.set({ filters: withFilter(pivot.filters, field.id, keys) }); if (keys === null) { setField(null); close(); } }} /></div>
      : <FieldList fields={available} used={[]} onPick={id => setField(available.find(item => item.id === id) ?? null)} close={() => undefined} />}
  </Popover>;
}
