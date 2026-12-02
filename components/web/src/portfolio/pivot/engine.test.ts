import { describe, expect, it } from "vitest";

import { sumDecimals, type Level } from "../pivot";
import type { AttrValue } from "../types";
import { applyFilters, applySearch, bucketCounts, columnBuckets, formatMeasure, matrixKeys, pivotMatrix, sortNodes, type Field, type Measure } from "./engine";
import { betaBucket, holdingBucket, sideOf } from "./fields";
import { formatFilters, parseFilters, parsePivotState, parseSort, writePivotState, type PivotDefaults } from "./state";

interface Row { symbol: string; sector: AttrValue; side: AttrValue; value: string | null }
const tech = { id: "45", label: "Information Technology" }, energy = { id: "10", label: "Energy" }, none = { id: null, label: "Unclassified" };
const long = { id: "long", label: "Long" }, short = { id: "short", label: "Short" };
const rows: Row[] = [
  { symbol: "AAPL", sector: tech, side: long, value: "100.10" },
  { symbol: "MSFT", sector: tech, side: short, value: "-40" },
  { symbol: "XOM", sector: energy, side: long, value: "25.5" },
  { symbol: "ZZZ", sector: none, side: long, value: "7" },
];
const sector: Field<Row> = { id: "sector", label: "Sector", group: "Classification", source: "api", valueOf: row => row.sector, order: [energy, tech] };
const side: Field<Row> = { id: "side", label: "Side", group: "Position", source: "row", valueOf: row => row.side, order: [long, short] };
const sum = (list: Row[]) => ({ value: sumDecimals(list.map(row => row.value)) });
const value: Measure<{ value: string | null }> = { id: "value", label: "Value", value: totals => totals.value, format: "money" };

describe("pivotMatrix", () => {
  it("splits every node by the column field and reconciles with row totals", () => {
    const nodes = pivotMatrix(rows, [sector] as Level<Row>[], side, sum);
    expect(nodes.map(node => node.value.label)).toEqual(["Energy", "Information Technology", "Unclassified"]);
    const it = nodes[1];
    expect(it.totals.value).toBe("60.1");
    expect(it.cells.get("long")?.value).toBe("100.1");
    expect(it.cells.get("short")?.value).toBe("-40");
    expect(sumDecimals([...it.cells.values()].map(cell => cell.value))).toBe(it.totals.value);
    expect(columnBuckets(rows, side).map(bucket => bucket.key)).toEqual(["long", "short"]);
  });

  it("nests levels with unique keys and carries unavailable through", () => {
    const nodes = pivotMatrix([...rows, { symbol: "BAD", sector: tech, side: long, value: null }], [sector, side], null, sum, "usd");
    const it = nodes[1];
    expect(it.totals.value).toBeNull();
    expect(it.children.map(child => child.key)).toEqual(["usd/sector:45/side:long", "usd/sector:45/side:short"]);
    expect(it.children[1].totals.value).toBe("-40");
    expect(new Set(matrixKeys(nodes)).size).toBe(matrixKeys(nodes).length);
  });
});

describe("filters, search and sort", () => {
  it("filters before grouping, with ~ for Unclassified", () => {
    expect(applyFilters(rows, [sector, side], { sector: ["45", "~"] }).map(row => row.symbol)).toEqual(["AAPL", "MSFT", "ZZZ"]);
    expect(applyFilters(rows, [sector, side], { sector: ["45"], side: ["long"] }).map(row => row.symbol)).toEqual(["AAPL"]);
    expect(applyFilters(rows, [sector], { unknown: ["x"] })).toHaveLength(4);
    expect(bucketCounts(rows, sector).map(bucket => [bucket.key, bucket.count])).toEqual([["10", 1], ["45", 2], ["~", 1]]);
  });

  it("searches symbols and bucket labels", () => {
    expect(applySearch(rows, "energy", row => row.symbol, [sector]).map(row => row.symbol)).toEqual(["XOM"]);
    expect(applySearch(rows, "aa", row => row.symbol).map(row => row.symbol)).toEqual(["AAPL"]);
  });

  it("sorts by a measure with Unclassified and unavailable last", () => {
    const nodes = pivotMatrix(rows, [sector], side, sum);
    expect(sortNodes(nodes, { by: "value", desc: true }, [value]).map(node => node.value.label)).toEqual(["Information Technology", "Energy", "Unclassified"]);
    expect(sortNodes(nodes, { by: "value", desc: false }, [value]).map(node => node.value.label)).toEqual(["Energy", "Information Technology", "Unclassified"]);
    // By one column: Energy has no short cell, so it sorts after a real value.
    expect(sortNodes(nodes, { by: "value", col: "short", desc: false }, [value]).map(node => node.value.label)).toEqual(["Information Technology", "Energy", "Unclassified"]);
  });
});

describe("formatMeasure", () => {
  const full = (text: string | number) => `full:${text}`;
  it("formats each kind and never shows unavailable as zero", () => {
    expect(formatMeasure(null, "money", false, full)).toBe("—");
    expect(formatMeasure("1234.5", "money", false, full)).toBe("full:1234.5");
    expect(formatMeasure("-1234567", "money", true, full)).toBe("−1.2M");
    expect(formatMeasure(0.1234, "pct", false, full)).toBe("12.3%");
    expect(formatMeasure(1.234, "beta", false, full)).toBe("1.23");
  });
});

describe("row fields", () => {
  it("buckets side, beta and holding period", () => {
    expect(sideOf("-3").id).toBe("short");
    expect(sideOf("SELL").id).toBe("short");
    expect(sideOf("long").id).toBe("long");
    expect(sideOf("0").id).toBeNull();
    expect(betaBucket(1.2).id).toBe("1-1.5");
    expect(betaBucket(null).id).toBeNull();
    expect(holdingBucket("2026-01-01T00:00:00Z", "2026-01-03T00:00:00Z").id).toBe("lt1w");
    expect(holdingBucket("2026-01-01T00:00:00Z", null, Date.parse("2026-09-01T00:00:00Z")).id).toBe("gt6m");
  });
});

describe("URL state", () => {
  const defaults: PivotDefaults = { rows: ["theme"], vals: ["total"], sort: { by: "total", desc: true }, minRows: 1 };

  it("round-trips filters and sort", () => {
    const filters = { sector: ["45", "~"], account: ["U1,2"] };
    expect(parseFilters(formatFilters(filters))).toEqual(filters);
    expect(parseSort("gross@45:asc", defaults.sort)).toEqual({ by: "gross", col: "45", desc: false });
    expect(parseSort("nonsense", defaults.sort)).toBe(defaults.sort);
  });

  it("maps older links and keeps defaults out of the URL", () => {
    expect(parsePivotState(new URLSearchParams("pivot=sector&rows=attr"), defaults).rows).toEqual(["sector", "theme"]);
    expect(parsePivotState(new URLSearchParams("group=theme,sector"), defaults).rows).toEqual(["theme", "sector"]);
    expect(parsePivotState(new URLSearchParams("by=sector"), { ...defaults, rows: [] }, params => params.get("by") ? [params.get("by")!] : null).rows).toEqual(["sector"]);
    const params = new URLSearchParams("pivot=sector&user_id=u");
    writePivotState(params, { rows: ["theme"], cols: "side", vals: ["total"], filters: { side: ["long"] }, query: "", sort: defaults.sort }, defaults);
    expect(params.toString()).toBe("user_id=u&cols=side&filter=side%3Along");
  });
});
