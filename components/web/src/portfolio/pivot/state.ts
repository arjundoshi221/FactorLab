/**
 * URL-backed pivot layout, the same keys on every portfolio page:
 * `group=theme,sector` (rows; `none` for no grouping), `cols=market_cap`, `vals=gross,net`,
 * `filter=sector:45,40;side:long` (`~` is Unclassified), `q=` and `sort=total:desc`
 * (`sort=total@45:desc` sorts by one column). Values equal to the page defaults are left
 * out of the URL. Older links (`pivot=`, `rows=attr`, Risk's `by=`) open the same view.
 */
import { useCallback, useMemo } from "react";

import { useUrlParams } from "../../shared/urlState";
import type { PivotFilters, PivotSort } from "./engine";

export interface PivotState {
  rows: string[];
  cols: string | null;
  vals: string[];
  filters: PivotFilters;
  query: string;
  sort: PivotSort;
}

export interface PivotDefaults {
  rows: string[];
  vals: string[];
  sort: PivotSort;
  /** Fewest row levels the page allows (the tag pages need one). */
  minRows?: number;
}

/** URL keys the shared pivot owns, plus the older ones it replaces. */
const LEGACY = ["pivot", "rows", "by"];

const splitList = (text: string) => [...new Set(text.split(",").map(item => item.trim()).filter(Boolean))];

export function parseFilters(text: string | null): PivotFilters {
  const filters: PivotFilters = {};
  for (const part of (text ?? "").split(";")) {
    const at = part.indexOf(":");
    if (at <= 0) continue;
    const keys = part.slice(at + 1).split(",").filter(Boolean).map(decodeURIComponent);
    if (keys.length) filters[part.slice(0, at)] = [...new Set(keys)];
  }
  return filters;
}

export function formatFilters(filters: PivotFilters): string {
  return Object.entries(filters).filter(([, keys]) => keys.length > 0)
    .map(([id, keys]) => `${id}:${keys.map(key => encodeURIComponent(key)).join(",")}`).join(";");
}

export function parseSort(text: string | null, fallback: PivotSort): PivotSort {
  const match = /^([\w.-]+)(?:@([^:]*))?:(asc|desc)$/.exec(text ?? "");
  return match ? { by: match[1], col: match[2] ? decodeURIComponent(match[2]) : undefined, desc: match[3] === "desc" } : fallback;
}

export function formatSort(sort: PivotSort): string {
  return `${sort.by}${sort.col !== undefined ? `@${encodeURIComponent(sort.col)}` : ""}:${sort.desc ? "desc" : "asc"}`;
}

/** Row levels from `group=`, else from an older link, else the defaults. */
export function parseRows(params: URLSearchParams, defaults: PivotDefaults, legacy?: (params: URLSearchParams) => string[] | null): string[] {
  const group = params.get("group");
  if (group !== null) {
    if (group === "none") return (defaults.minRows ?? 0) > 0 ? defaults.rows : [];
    const ids = splitList(group);
    if (ids.length >= (defaults.minRows ?? 0) && ids.length) return ids;
  }
  const mapped = legacy?.(params);
  if (mapped?.length) return mapped;
  const pivot = params.get("pivot");
  if (pivot) {
    const first = defaults.rows[0];
    if (!first) return [pivot];
    if (pivot === first) return defaults.rows;
    return params.get("rows") === "attr" ? [pivot, first] : [first, pivot];
  }
  return defaults.rows;
}

export function parsePivotState(params: URLSearchParams, defaults: PivotDefaults, legacy?: (params: URLSearchParams) => string[] | null): PivotState {
  const vals = splitList(params.get("vals") ?? "");
  return {
    rows: parseRows(params, defaults, legacy),
    cols: params.get("cols") || null,
    vals: vals.length ? vals : defaults.vals,
    filters: parseFilters(params.get("filter")),
    query: params.get("q") ?? "",
    sort: parseSort(params.get("sort"), defaults.sort),
  };
}

/** Write `state` into `params`, leaving out what equals the defaults and dropping older keys. */
export function writePivotState(params: URLSearchParams, state: PivotState, defaults: PivotDefaults, extraLegacy: string[] = []) {
  // A new layout starts the page's list from its first page.
  for (const key of [...LEGACY, ...extraLegacy, "offset"]) params.delete(key);
  const same = (a: string[], b: string[]) => a.join(",") === b.join(",");
  const put = (key: string, value: string, isDefault: boolean) => { if (isDefault || !value) params.delete(key); else params.set(key, value); };
  if (state.rows.length === 0 && defaults.rows.length > 0) params.set("group", "none");
  else put("group", state.rows.join(","), same(state.rows, defaults.rows));
  put("cols", state.cols ?? "", false);
  put("vals", state.vals.join(","), same(state.vals, defaults.vals));
  put("filter", formatFilters(state.filters), false);
  put("q", state.query, false);
  put("sort", formatSort(state.sort), formatSort(state.sort) === formatSort(defaults.sort));
}

export interface PivotController extends PivotState {
  set: (change: Partial<PivotState>) => void;
  reset: () => void;
  /** True when anything differs from the page defaults. */
  customised: boolean;
}

/**
 * The page's pivot layout, kept in the URL so a reload or a shared link shows the same view.
 * `legacy` maps a page's own older parameter (e.g. Risk's `by=`) and `extraLegacy` names it
 * so the first change removes it.
 */
export function usePivotState(defaults: PivotDefaults, options: { legacy?: (params: URLSearchParams) => string[] | null; extraLegacy?: string[] } = {}): PivotController {
  const [params, update] = useUrlParams();
  const search = params.toString();
  const state = useMemo(() => parsePivotState(new URLSearchParams(search), defaults, options.legacy),
    [search, defaults.rows.join(","), defaults.vals.join(","), formatSort(defaults.sort)]);
  const set = useCallback((change: Partial<PivotState>) => update(next => writePivotState(next, { ...parsePivotState(next, defaults, options.legacy), ...change }, defaults, options.extraLegacy)),
    [update, defaults.rows.join(","), defaults.vals.join(",")]);
  const reset = useCallback(() => update(next => writePivotState(next, { rows: defaults.rows, cols: null, vals: defaults.vals, filters: {}, query: "", sort: defaults.sort }, defaults, options.extraLegacy)),
    [update, defaults.rows.join(","), defaults.vals.join(",")]);
  const customised = state.rows.join(",") !== defaults.rows.join(",") || state.cols !== null || state.vals.join(",") !== defaults.vals.join(",")
    || Object.keys(state.filters).length > 0 || state.query !== "" || formatSort(state.sort) !== formatSort(defaults.sort);
  return { ...state, set, reset, customised };
}
