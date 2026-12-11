import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { figure, Fundamentals, WatchToggle } from "./TickerFundamentals";
import type { CoverageStatus, FundamentalsResponse } from "../fundamentalsTypes";

const ID = "00000000-0000-0000-0000-00000000000a";
const body = (basis: FundamentalsResponse["basis"], over: Partial<FundamentalsResponse> = {}): FundamentalsResponse => ({
  kind: "listing", id: ID, entity_id: "e", symbol: "ACME", name: "Acme", basis, as_of: "2026-01-01T00:00:00Z",
  known_at: "2025-11-15T21:00:00Z", mapping: "us-gaap-1", currency: "USD",
  periods: ["2025-06-30", "2025-09-30"], labels: basis === "annual" ? ["FY2024", "FY2025"] : ["FY2025 Q3", "FY2025 Q4"],
  statements: [
    { statement: "income", rows: [
      { metric: "revenue", label: "Revenue", unit: "currency", values: [120e9, 130e9], methods: ["ytd_difference", "fy_minus_9m"] },
      { metric: "eps_diluted", label: "EPS (diluted)", unit: "per_share", values: [1.5, null], methods: ["reported", null] },
    ] },
    { statement: "balance", rows: [{ metric: "total_assets", label: "Total assets", unit: "currency", values: [4.8e12, 5e12], methods: ["reported", "reported"] }] },
  ],
  chart: ["revenue", "eps_diluted"],
  ...over,
});
const response = (data: unknown, status = 200) => ({ ok: status < 400, status, json: async () => data });
const coverage = (over: Partial<CoverageStatus> = {}): CoverageStatus => ({
  listing_id: ID, symbol: "ACME", covered: false, reasons: [], policy: ["holding", "watchlist"], watchlist: false,
  note: "", added_at: null, updated_at: null, fundamentals_supported: true, ...over,
});
const route = (fundamentals: (url: string) => unknown) => vi.fn(async (url: string, init?: RequestInit) => {
  if (url.includes("/watchlist/")) return response(coverage({ watchlist: init?.method === "PUT", covered: init?.method === "PUT", reasons: init?.method === "PUT" ? ["watchlist"] : [] }));
  if (url.includes("/coverage/")) return response(coverage());
  return response(fundamentals(url));
});

afterEach(() => vi.unstubAllGlobals());

it("shows a statement table with fiscal labels and derivation hints, and switches basis and statement", async () => {
  const fetcher = route(url => body(new URL(url, "http://x").searchParams.get("basis") as FundamentalsResponse["basis"]));
  vi.stubGlobal("fetch", fetcher);
  render(<Fundamentals listingId={ID} />);
  const table = await screen.findByRole("table", { name: "Income statement" });
  expect(within(table).getByRole("columnheader", { name: "FY2025 Q4" })).toBeInTheDocument();
  const q4 = within(table).getByText("130B");
  expect(q4).toHaveAttribute("title", "Fiscal year minus nine months");
  expect(within(table).getByText("1.50")).toBeInTheDocument();
  expect(screen.getByRole("list", { name: "Revenue by period" })).toBeInTheDocument();
  expect(screen.getByText(/known as of/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Balance sheet" }));
  expect(await screen.findByRole("table", { name: "Balance sheet statement" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Annual" }));
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith(expect.stringContaining("basis=annual"), expect.anything()));
  expect(await screen.findByRole("columnheader", { name: "FY2025" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "EPS (diluted)" }));
  expect(screen.getByRole("list", { name: "EPS (diluted) by period" })).toBeInTheDocument();
});

it("explains the coverage list when nothing is standardized yet", async () => {
  vi.stubGlobal("fetch", route(() => body("quarter", { periods: [], labels: [], statements: [], chart: [], known_at: null })));
  render(<Fundamentals listingId={ID} />);
  expect(await screen.findByText(/collected for the coverage list/)).toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it("formats figures by unit", () => {
  expect(figure(null, "currency")).toBe("—");
  expect(figure(2.345, "per_share")).toBe("2.35");
  expect(figure(0.256, "ratio")).toBe("25.6%");
  expect(figure(15_300_000, "shares")).toBe("15.3M");
});

it("adds to and removes from the watchlist", async () => {
  const fetcher = route(() => body("quarter"));
  vi.stubGlobal("fetch", fetcher);
  render(<WatchToggle listingId={ID} />);
  fireEvent.click(await screen.findByRole("button", { name: "☆ Add to watchlist" }));
  const on = await screen.findByRole("button", { name: "★ On watchlist" });
  expect(on).toHaveAttribute("aria-pressed", "true");
  expect(fetcher).toHaveBeenCalledWith(`/hub/api/v1/market-data/watchlist/${ID}`, expect.objectContaining({ method: "PUT" }));
  fireEvent.click(on);
  expect(await screen.findByRole("button", { name: "☆ Add to watchlist" })).toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledWith(`/hub/api/v1/market-data/watchlist/${ID}`, expect.objectContaining({ method: "DELETE" }));
});

it("marks holdings and reports a refused write", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => url.includes("/watchlist/")
    ? response({ detail: "Cross-site watchlist writes are not allowed" }, 403)
    : response(coverage({ reasons: ["holding"], covered: true }))));
  render(<WatchToggle listingId={ID} />);
  expect(await screen.findByText("Held")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "☆ Add to watchlist" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Cross-site watchlist writes are not allowed");
});

it("shows rupee amounts in crore with Indian grouping", () => {
  expect(figure(3_328_610_000_000, "currency", "INR")).toBe("3,32,861 cr");
  expect(figure(18.88, "per_share", "INR")).toBe("18.88");
  expect(figure(130e9, "currency", "USD")).toBe("130B");
});
