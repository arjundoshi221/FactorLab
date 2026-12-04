---
id: F-055
title: Per-ticker linked three-statement model, earnings model and DCF with editable, versioned assumptions
status: backlog
priority: P2
components: [api, web, schema]   # + new libs/valuation and research component once scaffolded
owner: unassigned
sprint: null
decisions: [ADR-0019]
links: [F-052, F-053, F-054]
created: 2026-12-04
updated: 2026-12-04
---

# F-055 Valuation models

## Problem

Fundamental analysis for holdings and watchlist names happens in ad-hoc spreadsheets that
go stale after every earnings report and never meet FactorLab's data. There is no model
code in the repo.

## Scope

- **Pure library `libs/valuation`** (no I/O, like `libs/indexes`) with the `ValuationModel`
  ABC and three models that chain:
  - `ThreeStatementModel`: driver-based linked income statement, balance sheet and cash
    flow for 8 quarters and 5 fiscal years from the last reported balance sheet. Drivers:
    revenue growth, gross margin, opex, stock-based compensation, D&A, capex, DSO/DIO/DPO,
    tax rate, debt schedule and interest, dividends, buybacks, share count. Cash balances
    the sheet with an automatic revolver; interest on average balances is solved by
    fixed-point iteration. Every run returns balance and cash checks; a failed run is not
    stored as valid. Non-financial companies first; banks, insurers and REITs get
    `applicable=false` and the earnings model only.
  - `EarningsModel`: the quarterly income-statement view (revenue → EPS), rolled forward
    after each 10-Q and scored against actuals, consensus and guidance.
  - `DcfFcffModel`: FCFF from the projected cash flow, CAPM WACC, Gordon or exit-multiple
    terminal value, bear/base/bull scenarios, WACC × terminal-growth sensitivity grid.
- **Assumptions** seeded from trailing three-year history (F-052) faded toward guidance
  and estimates (F-053, F-054); stored append-only and versioned in
  `research.model_assumptions` (`author` auto or user).
- **Outputs** `derived.valuations` and `derived.model_projections` with
  `derived.computations` lineage, persisted nightly and after each earnings report by the
  `research` runner.
- **API**: an interactive `POST .../valuation/preview` that runs the pure library, and a
  `same_origin` route to save assumptions.
- **UI**: a **Model** panel (income statement, balance sheet and cash flow tabs next to
  historical columns, driver cells editable inline, live balance-check badge) and a
  **Valuation** panel (scenario fair values against price, sensitivity heatmap, projections
  against guidance, estimates and actuals).

## Non-goals

- Bank, insurer and REIT model variants (later).
- Segment-level revenue builds (later driver option).
- Running models outside the coverage list.

## Acceptance criteria

- [ ] Golden tests match a hand-built spreadsheet for two companies (one with debt and
      buybacks, one net-cash).
- [ ] Property tests: for random driver sets the balance sheet balances and cash
      reconciles.
- [ ] DCF outputs match the spreadsheet.
- [ ] A point-in-time backtest of the earnings model against later actuals is recorded.
- [ ] Editing a driver on the ticker page updates the statements and fair value without a
      page reload, and saving creates a new assumptions version.

## Rollout

Schema wave; `libs/valuation` ships inside the API image (preview) and the `research`
component (persisted runs); then web.

## Log

- 2026-12-04: created; backlog until F-052 and F-053 land.
