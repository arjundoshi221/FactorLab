import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { actionDetail, Ownership } from "./TickerOwnership";
import type { CorporateAction, OwnershipResponse } from "../fundamentalsTypes";

const ID = "00000000-0000-0000-0000-00000000000b";
const action = (over: Partial<CorporateAction>): CorporateAction => ({
  ex_date: "2026-06-05", action_type: "dividend", record_date: null, split_from: null, split_to: null,
  cash_amount: null, currency: null, description: "", ...over,
});
const body = (over: Partial<OwnershipResponse> = {}): OwnershipResponse => ({
  kind: "listing", id: ID, entity_id: "e", symbol: "RELIANCE", as_of: "2026-12-01T00:00:00Z",
  categories: ["promoter", "public"],
  shareholding: [
    { period_end: "2026-09-30", observed_at: "2026-10-25T05:00:00Z", revised: true, percent: { promoter: 50.4, public: 49.6 } },
    { period_end: "2026-06-30", observed_at: "2026-07-16T05:00:00Z", revised: false, percent: { promoter: 50.48 } },
  ],
  corporate_actions: [
    action({ cash_amount: 6, currency: "INR", record_date: "2026-06-05", description: "Dividend - Rs 6 Per Share" }),
    action({ ex_date: "2024-10-28", action_type: "split", split_from: 2, split_to: 1, description: "Bonus 1:1" }),
  ],
  ...over,
});

afterEach(() => vi.unstubAllGlobals());

it("shows the shareholding pattern by quarter and the corporate actions", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, status: 200, json: async () => body() })));
  render(<Ownership listingId={ID} />);
  const table = await screen.findByRole("table", { name: "Shareholding pattern" });
  expect(within(table).getByText("Promoter & group")).toBeInTheDocument();
  expect(within(table).getByText("50.40%")).toBeInTheDocument();
  expect(within(table).getByText("—")).toBeInTheDocument();
  const actions = screen.getByRole("table", { name: "Corporate actions" });
  expect(within(actions).getByText("₹6.00 per share")).toBeInTheDocument();
  expect(within(actions).getByText("2-for-1")).toBeInTheDocument();
});

it("explains an empty view", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, status: 200, json: async () => body({ categories: [], shareholding: [], corporate_actions: [] }) })));
  render(<Ownership listingId={ID} />);
  expect(await screen.findByText(/collected with Indian fundamentals/)).toBeInTheDocument();
});

it("falls back to the exchange subject", () => {
  expect(actionDetail(action({ action_type: "rights", description: "Rights 1:15 @ Premium Rs 1247" }))).toBe("Rights 1:15 @ Premium Rs 1247");
});
