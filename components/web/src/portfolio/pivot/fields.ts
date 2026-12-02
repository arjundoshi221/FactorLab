/**
 * The pivot's field catalogue: order tags, API dimensions (`/portfolio/dimensions`, labelled
 * with `dims=`) and fields read straight from the rows (side, currency, account, beta, …).
 */
import { attributeOf, UNCLASSIFIED } from "../pivot";
import { TAG_LEVELS, tagLevel } from "../pnlPivot";
import type { AttrValue, Attributed, Dimension, OrderAssignment } from "../types";
import { FIELD_GROUPS, type Field, type FieldGroup } from "./engine";

/** An API dimension as a field; rows carry it in `attributes` once requested with `dims=`. */
export function dimensionField<T extends Attributed>(dimension: Dimension): Field<T> {
  const group = (FIELD_GROUPS as readonly string[]).includes(dimension.group ?? "") ? dimension.group as FieldGroup : "Classification";
  return {
    id: dimension.id, label: dimension.label, group, source: "api", description: dimension.description,
    ordinal: dimension.ordinal, order: dimension.buckets, valueOf: row => attributeOf(row, dimension.id),
  };
}

/** The three order tags; `names` maps each tag kind's entry ids to names (null while loading). */
export function tagFields<T extends OrderAssignment>(names: Partial<Record<(typeof TAG_LEVELS)[number]["id"], Map<string, string> | null>>): Field<T>[] {
  return TAG_LEVELS.map(tag => ({ ...tagLevel<T>(tag, names[tag.id] ?? null), group: "Tags" as const, source: "tag" as const, description: `The ${tag.label.toLowerCase()} assigned to the order` }));
}

/** A field computed from the row itself. */
export function rowField<T>(id: string, label: string, group: FieldGroup, valueOf: (row: T) => AttrValue, options: { order?: AttrValue[]; description?: string; ordinal?: boolean } = {}): Field<T> {
  return { id, label, group, source: "row", valueOf, ...options };
}

export const LONG: AttrValue = { id: "long", label: "Long" };
export const SHORT: AttrValue = { id: "short", label: "Short" };

/** Long or short from a signed quantity (or a broker side / direction word). */
export function sideOf(value: string | number | null | undefined): AttrValue {
  if (value === null || value === undefined || value === "") return UNCLASSIFIED;
  if (typeof value === "string" && /^[a-z]/i.test(value)) {
    const word = value.toLowerCase();
    return word === "long" || word === "buy" ? LONG : word === "short" || word === "sell" ? SHORT : UNCLASSIFIED;
  }
  const number = Number(value);
  return !Number.isFinite(number) || number === 0 ? UNCLASSIFIED : number < 0 ? SHORT : LONG;
}

export const plainValue = (text: string | null | undefined, label = text): AttrValue =>
  text ? { id: text, label: label ?? text } : UNCLASSIFIED;

export const BETA_BUCKETS: AttrValue[] = [
  { id: "lt0.5", label: "β < 0.5" }, { id: "0.5-1", label: "β 0.5–1.0" },
  { id: "1-1.5", label: "β 1.0–1.5" }, { id: "gt1.5", label: "β > 1.5" },
];

/** A measured beta's bucket; an unmeasured one is Unclassified (never assumed 1.0 here). */
export function betaBucket(beta: number | null | undefined): AttrValue {
  if (beta === null || beta === undefined || !Number.isFinite(beta)) return UNCLASSIFIED;
  return BETA_BUCKETS[beta < 0.5 ? 0 : beta < 1 ? 1 : beta < 1.5 ? 2 : 3];
}

export const HOLDING_BUCKETS: AttrValue[] = [
  { id: "lt1w", label: "Under 1 week" }, { id: "1w-1m", label: "1 week – 1 month" },
  { id: "1m-6m", label: "1 – 6 months" }, { id: "gt6m", label: "Over 6 months" },
];

/** How long a trade has been (or was) held, from its open and close (or now). */
export function holdingBucket(openedAt: string | null | undefined, closedAt: string | null | undefined, now = Date.now()): AttrValue {
  const start = openedAt ? Date.parse(openedAt) : NaN;
  const end = closedAt ? Date.parse(closedAt) : now;
  if (!Number.isFinite(start) || !Number.isFinite(end)) return UNCLASSIFIED;
  const days = (end - start) / 86_400_000;
  return HOLDING_BUCKETS[days < 7 ? 0 : days < 31 ? 1 : days < 183 ? 2 : 3];
}

const PRODUCT_LABELS: Record<string, string> = {
  common: "Stock", stk: "Stock", etf: "ETF", etn: "ETN", adr: "ADR", option: "Option", opt: "Option", future: "Future", fut: "Future",
  index: "Index", forex: "FX", cash: "FX", bond: "Bond", fund: "Fund", preferred: "Preferred", reit: "REIT", warrant: "Warrant",
};

/** The broker's product type as a readable bucket. */
export function productValue(productType: string | null | undefined): AttrValue {
  if (!productType) return UNCLASSIFIED;
  const id = productType.toLowerCase();
  return { id, label: PRODUCT_LABELS[id] ?? productType };
}

/** Fields grouped for the field list, in catalogue order. */
export function groupedFields<T>(fields: Field<T>[]): [FieldGroup, Field<T>[]][] {
  return FIELD_GROUPS.map(group => [group, fields.filter(field => field.group === group)] as [FieldGroup, Field<T>[]]).filter(([, members]) => members.length > 0);
}

/** API dimension ids among `ids` (what to request with `dims=`). */
export function apiDims<T>(fields: Field<T>[], ids: string[]): string[] {
  return fields.filter(field => field.source === "api" && ids.includes(field.id)).map(field => field.id);
}
