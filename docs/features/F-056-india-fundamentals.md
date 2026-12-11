---
id: F-056
title: Point-in-time Indian fundamentals, shareholding, corporate actions and results calendar from NSE filings
status: review
priority: P1
components: [ingest, storage, schema, fundamentals, orchestration, nse, testkit, ingest-india, api, web, deploy]
owner: unassigned
sprint: null
decisions: [ADR-0019, ADR-0021]
links: [F-052, F-053]
created: 2026-12-11
updated: 2026-12-11
---

# F-056 Indian fundamentals

## Problem

FactorLab had point-in-time fundamentals only for US listings (SEC EDGAR, F-052). Indian
listings had prices only: no statements, ownership, corporate actions or results dates,
so Indian holdings and watchlist names showed an empty Fundamentals panel.

## Scope

- Statements from the XBRL that companies file with NSE under SEBI LODR Regulation 33
  (consolidated as taxonomy `ind-as`, standalone `ind-as-sa`), standardized by
  `IndAsMapper` (`ind-as-1`, April–March fiscal year, consolidated preferred, bank formats).
- Quarterly shareholding pattern (`fundamentals.shareholding_patterns`, wave 20),
  corporate actions (`ref.corporate_actions`) and the results calendar from board meetings
  (`fundamentals.earnings_events`).
- Companies: the India members of the coverage list (`configs/research/coverage.yaml`).
- Fetching through a PC relay (`deploy/nse-relay.ps1`), because NSE refuses the VPS and
  BSE refuses everyone (ADR-0021); `fundamentals-in` (ingest-india) stores from the
  relayed bundles.
- API: Ind-AS mapping for Indian listings on `/fundamentals`, new `/ownership` route,
  pipeline cards. Web: crore formatting and an Ownership panel on Indian tickers.

## Non-goals

- BSE as a source, Indian GAAP filings before April 2016, insider trading, SAST and
  bulk/block deals (still design only in `docs/data-sources/india/fundamentals-filings.md`).
- Analyst estimates for India.
- Fetching from the VPS.

## Acceptance criteria

- [x] RELIANCE and HDFCBANK fixtures standardize to the reported figures (Q2 FY2027
  revenue ₹3,32,861 cr consolidated; bank revenue from interest earned).
- [x] Quarters are labelled with April–March fiscal years before an annual filing exists.
- [x] A revised shareholding filing replaces the original only from its own dissemination.
- [x] A moved board meeting keeps its earlier notices' point-in-time history.
- [x] Bonus issues are stored as the equivalent split; dividends carry ₹ per share.
- [x] `/fundamentals` returns `ind-as-1` rows in INR for an Indian listing; `/ownership`
  returns shareholding and corporate actions.
- [ ] Wave 20 applied in production and `fundamentals-in` deployed.
- [ ] The PC relay task registered and a first relay run stored for the India coverage names.

## Rollout

1. Apply migration wave 20 (`fundamentals.shareholding_patterns`) on the VPS.
2. Push to `main`; the UI deploy carries the api and web changes once CI is green.
3. `./deploy/release-ui-trial.ps1 -Trial ingest -Scope fundamentals-in`; the service writes
   `wanted.json` into `/var/lib/factorlab/app-data/nse-relay`.
4. On the owner's PC: `./deploy/nse-relay.ps1 -Register` (13:00 and 22:30 local), then one
   manual run. Data appears after the next `fundamentals-in` cycle.
5. Make sure the coverage list has Indian names: holdings come from IBKR, so Upstox-held
   names need the watchlist.

## Log

- 2026-12-11: reachability spike (BSE 403 everywhere, NSE refuses the VPS); ADR-0021 drafted.
- 2026-12-11: implemented (provider `nse`, `IndAsMapper`, wave 20, `fundamentals-in`,
  `/ownership`, web panel); review. Not deployed.
