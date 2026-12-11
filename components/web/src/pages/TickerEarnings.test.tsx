import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Earnings, surprise } from "./TickerEarnings";
import type { EarningsEvent, EarningsResponse } from "../earningsTypes";

const ID = "00000000-0000-0000-0000-00000000000a";
const event = (over: Partial<EarningsEvent>): EarningsEvent => ({
  label: null, fiscal_year: null, fiscal_quarter: null, period_end: null, report_date: null, report_time: "unknown",
  status: "reported", eps_actual: null, eps_estimate: null, eps_surprise_pct: null, revenue_actual: null,
  revenue_estimate: null, revenue_surprise_pct: null, eps_basis: "unknown", accession_number: null, filing_url: null,
  sources: [], ...over,
});
const body = (over: Partial<EarningsResponse> = {}): EarningsResponse => ({
  kind: "listing", id: ID, entity_id: "e", symbol: "ACME", name: "Acme", as_of: "2026-12-07T00:00:00Z",
  known_at: "2026-12-06T21:00:00Z",
  next: event({ label: "FY2027 Q1", status: "scheduled", report_date: "2027-01-28", report_time: "amc", eps_estimate: 2.35, revenue_estimate: 138e9 }),
  history: [
    event({ label: "FY2026 Q4", report_date: "2026-10-30", report_time: "amc", eps_actual: 1.85, eps_estimate: 1.77, eps_surprise_pct: 4.52,
      revenue_actual: 102.5e9, revenue_surprise_pct: -0.5, eps_basis: "adjusted", accession_number: "0000320193-26-000101",
      filing_url: "https://www.sec.gov/Archives/edgar/data/320193/000032019326000101/", sources: ["edgar", "finnhub"] }),
    event({ label: "FY2026 Q3", report_date: "2026-07-31", report_time: "amc", eps_actual: 1.57, eps_estimate: 1.6, eps_surprise_pct: -1.88, sources: ["finnhub"] }),
  ],
  consensus: [{ label: "FY2027 Q1", fiscal_year: 2027, fiscal_period: "Q1", metric: "eps", value: 2.35, basis: "adjusted", source: "finnhub", observed_at: "2026-12-06T21:00:00Z" }],
  recommendations: [{ period: "2026-12-01", strong_buy: 13, buy: 24, hold: 7, sell: 0, strong_sell: 0, source: "finnhub" }],
  sources: ["edgar", "finnhub"],
  ...over,
});
const stub = (data: unknown) => vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, status: 200, json: async () => data })));

afterEach(() => vi.unstubAllGlobals());

it("shows the next report, reported quarters with surprises and the SEC release, consensus and ratings", async () => {
  stub(body());
  render(<Earnings listingId={ID} />);
  const next = await screen.findByLabelText("Next report");
  expect(within(next).getByText("FY2027 Q1")).toBeInTheDocument();
  expect(within(next).getByText(/after the close/)).toBeInTheDocument();
  const table = screen.getByRole("table", { name: "Reported quarters" });
  const q4 = within(table).getByRole("row", { name: /FY2026 Q4/ });
  expect(within(q4).getByText("+4.5%")).toHaveClass("t-num--up");
  expect(within(q4).getByText("-0.5%")).toHaveClass("t-num--down");
  expect(within(q4).getByRole("link", { name: "8-K" })).toHaveAttribute("href", expect.stringContaining("000032019326000101"));
  expect(screen.getByText("FY2027 Q1 EPS")).toBeInTheDocument();
  expect(screen.getByText(/44 analysts/)).toBeInTheDocument();
  expect(screen.getByText(/non-GAAP/)).toBeInTheDocument();
});

it("explains an empty view", async () => {
  stub(body({ next: null, history: [], consensus: [], recommendations: [], sources: [], known_at: null }));
  render(<Earnings listingId={ID} />);
  expect(await screen.findByText(/No earnings data yet/)).toBeInTheDocument();
});

it("formats surprises with a sign", () => {
  expect([surprise(4.52), surprise(-1.88), surprise(0), surprise(null)]).toEqual(["+4.5%", "-1.9%", "0.0%", "—"]);
});
