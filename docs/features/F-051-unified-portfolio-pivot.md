---
id: F-051
title: One shared pivot on every portfolio page, with more attributes
status: in-progress
priority: P1
components: [api, web]
owner: unassigned
sprint: null
decisions: []
links: [F-048, F-036, F-040, F-049]
created: 2026-12-02
updated: 2026-12-02
---

# F-051 Unified portfolio pivot

## Problem

F-048 added sector grouping, but through three separate interfaces. Most pages used a native
"Pivot by" select. The tag pages and Risk used draggable "Group by" chips, and Trades used a
flat one-level bucket table. These used three URL keys (`pivot=`, `group=`, `by=`), and none
of them offered a column split, a choice of figures, filters or search. Sector was the only
attribute. People found the pivots dated and hard to use.

## Scope

**One component.** `src/portfolio/pivot/` holds:
- `engine.ts`: the matrix, filters, search, sort and formatting.
- `fields.ts`: the field catalogue.
- `state.ts`: the URL state.
- `Popover`, `PivotBar` and `PivotGrid`.
- `Pivot`, which combines them.

**Where it is used.** Every portfolio pivot now uses this component:
- Themes, Strategies and Trade names (PnL): sections per currency, mode and simulation.
- Risk: "Exposure & concentration" replaces "Exposure by group" and "Positions & concentration". The Composition donut follows the first row level.
- Overview: Exposure. The allocation treemap, the open-positions grouping and the account's trades follow the first row level, and a treemap tile click filters the pivot.
- Both Trades views (orders and open & closed trades).

**What the bar offers.**
- Rows: ordered levels that can be dragged, reordered with ‹ › or removed.
- Columns: zero or one field.
- Values: a measure picker.
- Filter chips per field, each with value counts and Only/All.
- Search.
- Expand all / Collapse all, Exact or Compact numbers, Heatmap (only when a column field is set) and Reset view.

**What the grid does.**
- It is an accessible treegrid: keyboard navigation and a roving tab stop.
- The header and the first column stay in place while scrolling.
- Columns sort by any measure or column cell. Unclassified and Untagged always sort last.
- Visual aids: indent guides, diverging bars for signed figures, magnitude bars for sizes, a heat tint and a swatch per bucket.

**URL.** One scheme everywhere: `group=` `cols=` `vals=` `filter=dim:k1,k2;dim2:~` `q=`
`sort=measure[@col]:desc`. Values equal to the page defaults are left out of the URL. Older
`pivot=`, `rows=attr` and `by=` links open the same view. Every `useUrlParams` reader on a
page now updates when any of them writes.

**New fields, read from the rows** (no API change):
- Side.
- Currency.
- Account.
- Product type.
- Beta bucket (Risk).
- Holding period (Trades).

The three tags join the same grouped field list.

**Trades API.** `/portfolio/trades` and `/portfolio/ledger` take `cube=true`. It returns
`cells`: every filtered trade or order grouped by all the fields at once, with counts,
results and win/loss tallies per currency, mode and simulation. `filter=` uses the same
format as the web pivot and narrows the list after the cells are built. The new code is in
`portfolio_cube.py`.

## Non-goals

- GICS industry and sub-industry: iShares supplies only level 2 of the classification.
- Value/growth style: `derived.factors` has no writer.

## Acceptance criteria

- [x] Every portfolio page uses the shared pivot, and no old pivot control or its CSS remains.
- [x] Totals reconcile across rows, columns and the grand total. Unavailable figures propagate as "—", and currencies, modes and simulations never merge.
- [x] Older `pivot=`, `by=` and `rows=attr` links open the same view.
- [x] The Trades pivots cover full matching history. "Show" on a row filters the list on the server.
- [ ] API attributes: asset class, exchange, country, index membership, market cap, liquidity (ADV) and volatility. Each takes bounded, listing-scoped queries, and `/dimensions` gains `group`, `ordinal` and `description`.
- [ ] Coverage check on production holdings: the share left Unclassified per new attribute.

## Rollout

`api` and `web` together: the Trades pivots need `cube=` and `filter=`. An older API simply
returns no cells, and the pivot is then empty. There is no migration.

## Log

- 2026-12-02: created. The shared pivot, the row fields and the Trades cells are implemented and tested locally. The API attribute classes are still to come.
