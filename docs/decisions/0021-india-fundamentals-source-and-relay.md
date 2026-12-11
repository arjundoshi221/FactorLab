---
id: ADR-0021
title: Indian fundamentals come from NSE XBRL, fetched on a residential connection and relayed to the VPS
status: proposed
date: 2026-12-11
status_note: Drafted from the 2026-12-11 reachability spike; implementation in F-056.
status_confirmed: false
---
# ADR-0021 — Indian fundamentals come from NSE XBRL, fetched on a residential connection and relayed to the VPS

## Context

F-056 adds point-in-time fundamentals for Indian listings (statements, shareholding
pattern, corporate actions, results calendar) behind the ADR-0019 contracts. Listed
companies file their quarterly results in XBRL with both exchanges under SEBI LODR
Regulation 33. The design note `docs/data-sources/india/fundamentals-filings.md` assumed
the BSE API.

The reachability spike on 2026-12-11 (read-only probes from the owner's PC and the VPS)
found:

- **BSE** (`api.bseindia.com`): Akamai returns `403 Access Denied` on every endpoint we
  need (announcements, results, shareholding, corporate actions, board meetings), even
  from the residential connection.
- **NSE** (`www.nseindia.com/api`, `nsearchives.nseindia.in`): serves the residential
  connection with ordinary browser headers and no cookie session. Every row carries the
  ISIN, an exchange dissemination timestamp and a direct link to the XBRL instance. It also
  answers market-wide date-window queries (paged).
  - Results filed from April 2025 onward (SEBI "Integrated Filing") are in
    `integrated-filing-results`; earlier ones are in `corporates-financial-results`.
  - The XBRL uses SEBI's `in-capmkt` taxonomy (2026) and BSE's legacy `in-bse-fin`
    taxonomy, with the same element names. Values are absolute INR rounded to the crore.
- **From the VPS** (OVH datacenter IP): NSE redirects to `www.nseindia.in`, which returns
  `403`. The XBRL archive and BSE also return `403`. This is the same as iShares
  (`deploy/ishares-relay.ps1`).

## Decision

1. **NSE is the source** for all four India datasets. The provider is `providers/nse`
   (`factorlab.sources.nse`). BSE is not used.
2. **The ISIN is the issuer identity** (alias kind `isin`, `scope_country="IN"`,
   `CompanyRef(scheme="isin")`). The NSE symbol is only a request parameter; the row's ISIN
   is checked against the request. Accessions are namespaced as `NSE:<seq_id>`.
3. **Fetching happens on the owner's PC; parsing and storage happen on the VPS:**
   - `fundamentals-in` (ingest-india) writes `wanted.json` with the India coverage
     members' symbols, ISINs and watermarks into a host directory
     (`/var/lib/factorlab/app-data/nse-relay`: the `app-data` mount the deployer already allows, read-write at `/app/data/nse-relay`).
   - `deploy/nse-relay.ps1` runs as a scheduled task on the PC. It:
     1. copies `wanted.json` down;
     2. runs `python -m factorlab.sources.nse.relay`, which makes the live NSE requests and
        downloads only XBRL files it has not shipped before;
     3. uploads one immutable JSON bundle per symbol and dataset into `inbox/`, using
        write-then-rename so a partial upload is never read.
   - On the VPS, the NSE sources' `fetch` reads the newest bundle for the requested
     symbol, and `normalize` parses it. The engine archives the bundle as the raw capture,
     so replay and re-standardization never need NSE again.
4. **Point-in-time stamps come from the exchange, not the relay:**
   - Statements: `accepted_at` is the XBRL filing's dissemination time
     (`broadcast_Date` or `exchdisstime`, IST converted to UTC).
   - Results calendar: the board-meeting intimation time.
   - Shareholding: the broadcast date.
   - Corporate actions: they carry no dissemination time, so they use the first bundle
     time that contains them.

## Consequences

- India fundamentals only flow while the PC is on. A missed run is caught up on the next
  one, because the relay fetches each coverage member's full filing list, not only the
  last day. `monitor-services.yaml` alerts when `fundamentals-in` stops writing.
- The relay is a second process to keep healthy beside the iShares relay. Its log is
  `%LOCALAPPDATA%\FactorLab\nse-relay.log`.
- NSE's terms and pacing must be respected: about one request per second, XBRL downloaded
  once, and only coverage members backfilled.
- If NSE starts requiring a cookie session, only `factorlab.sources.nse.relay` changes.

## Alternatives considered

- **BSE API.** Blocked by Akamai even from the residential connection.
- **HTTP proxy on the PC over Tailscale.** It would keep live fetching in the daemon, but
  needs an always-on proxy on the PC that the VPS could use for any site, and every fetch
  fails while the PC is off. The file relay exposes nothing and degrades to "late" rather
  than "failing".
- **A paid vendor reachable from the VPS (EODHD, Finnhub).** Its values are restated
  rather than point-in-time, which risks look-ahead in backtests; the owner chose
  exchange XBRL.
- **Market-wide relay without a wanted list.** Shipping every filing disseminated each
  day avoids the `wanted.json` round trip, but moves hundreds of MB per day in results
  season, and backfilling a newly watched name still needs per-symbol requests.
  Market-wide windows remain available for `changed_since`.
