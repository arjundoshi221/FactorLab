---
id: ADR-0020
title: Research documents are stored as ClickHouse blobs and analysed by an LLM in a separate runner, under a cost cap
status: proposed
date: 2026-12-04
status_note: Drafted with F-054; nothing is built yet.
status_confirmed: false
---
# ADR-0020 — Research documents in ClickHouse blobs; LLM analysis in a separate runner under a cost cap

## Context

F-054 lets the owner upload sell-side and independent research PDFs (Argus through the
IBKR portal, Morningstar and similar) and pulls earnings press releases (8-K Exhibit 99.1)
from EDGAR. Claude then extracts figures and writes cited summaries and a per-ticker digest.

Constraints:

- ClickHouse is the only database ([ADR-0001](0001-local-docker-canonical-db.md)); there is
  no object store. Raw vendor payloads already live in `raw.archive.response_body` on the
  `raw_archive` storage policy and are backed up to the NAS.
- The API container is `read_only` with `mem_limit 512m`; long jobs already run in
  separate runners (`flex_runner.py` in `ingest-broker`).
- Research licences are personal and non-transferable. The hub is protected only by
  Cloudflare Access ([ADR-0016](0016-edge-routing-and-access.md)).
- The disk filled on 2026-10-24; storage growth must stay visible.

## Decision

1. **Storage.** Document metadata goes in `research.documents`; bytes go in
   `research.document_blobs` (`sha256`, `content_type`, `body String CODEC(ZSTD)`) on the
   `raw_archive` storage policy, content-addressed by sha256 so a re-upload is a no-op.
   All access goes through the `BlobStore` ABC ([ADR-0019](0019-vendor-abstraction-for-fundamentals-and-research.md)),
   so a filesystem or S3 store can replace it without touching callers.
2. **Where the LLM runs.** A new `research` component (writer) owns the
   `ANTHROPIC_API_KEY` secret and runs uploads, 8-K pulls and the analysis queue as an
   internal single-flight runner plus daemon loop, following `flex_runner.py`. The API
   validates uploads (PDF magic bytes, 50 MB cap, `same_origin`) and proxies them; it never
   calls the LLM.
3. **How the LLM is used.** Through the `DocumentAnalyzer` ABC. The first implementation,
   `ClaudeAnalyzer`, uses Haiku through the Message Batches API with structured outputs
   for per-document extraction, Sonnet with citations for per-document summaries (a
   separate pass, because citations and structured outputs cannot be combined), and
   Sonnet with prompt caching for the per-ticker digest. Model ids live in
   `configs/research.yaml`, never in code. Every output row stores `model`,
   `prompt_version` and `schema_version`, and is point-in-time (`as_of`, input document
   ids).
4. **Cost cap.** Every call is logged in `research.llm_calls` with tokens and cost. A
   monthly budget in `configs/research.yaml` stops the queue when reached. Only names on
   the coverage list (`research.coverage`) are analysed.
5. **Licensing.** Documents, extractions and summaries are served only inside the hub
   behind Cloudflare Access. They are never published, exported or shared, and the
   `mcp_reader` user cannot read `research.document_blobs`.

## Consequences

- One system to back up and monitor; blob growth shows in the existing part and disk
  checks. Large PDFs make large rows, which ClickHouse handles but does not love; at a few
  thousand documents of 1–10 MB this is acceptable.
- A new component to deploy and monitor.
- LLM cost is bounded and attributable per call; analysis may lag when the cap is hit.

## Alternatives considered

- **Files on a VPS volume with metadata in ClickHouse.** Simpler reads, but a second store
  to back up and keep consistent; possible later behind `BlobStore`.
- **Call Claude from the API.** The API is read-only and memory-capped, and holding the
  key there widens its blast radius.
- **Scrape consensus from Nasdaq or Yahoo.** Undocumented endpoints against their terms;
  rejected in favour of report extraction and a paid vendor later (F-053).
