---
id: F-054
title: Upload research reports, pull earnings press releases, and have Claude extract figures and write cited summaries
status: backlog
priority: P2
components: [api, web, storage, schema]   # + new research component once scaffolded
owner: unassigned
sprint: null
decisions: [ADR-0019, ADR-0020]
links: [F-052, F-053, F-055]
created: 2026-12-04
updated: 2026-12-04
---

# F-054 Research documents and Claude summaries

## Problem

Sell-side and independent reports (Argus through the IBKR portal, Morningstar and similar)
sit in a downloads folder. Their ratings, price targets and estimates never reach
FactorLab, and nobody has time to read every report and press release for every holding.
The hub has no upload endpoint, no blob store and no LLM integration.

## Scope

- **Abstract layer** ([ADR-0019](../decisions/0019-vendor-abstraction-for-fundamentals-and-research.md)):
  `ResearchDocumentSource`, `BlobStore` and `DocumentAnalyzer` ABCs.
- **Storage** ([ADR-0020](../decisions/0020-research-documents-and-llm-usage.md)):
  `research.documents`, `research.document_blobs` (ClickHouse blobs, content-addressed),
  `research.extractions`, `research.summaries`, `research.llm_calls`.
- **New `research` component**: internal single-flight runner (uploads, analysis runs) and
  a daemon pulling 8-K Exhibit 99.1 for coverage names. Holds `ANTHROPIC_API_KEY`.
- **API**: the hub's first multipart upload (PDF only, 50 MB cap, `same_origin`), proxied
  to the runner; document list and PDF download.
- **Claude** (`ClaudeAnalyzer`): Haiku batch extraction to structured JSON (rating, price
  target, estimates by period, thesis, catalysts, risks; GAAP and non-GAAP EPS and guidance
  from press releases) that also feeds `fundamentals.estimates`; Sonnet cited summary per
  document; Sonnet per-ticker digest over extractions, fundamentals, estimates and model
  outputs, with prompt caching. Model ids in `configs/research.yaml`; monthly budget cap.
- **UI**: a **Research** panel on the ticker page with drag-and-drop upload, the document
  list, the digest, and citations that open the PDF at the cited page.

## Non-goals

- Redistributing reports or summaries outside the hub.
- Bulge-bracket research, transcripts vendors, embeddings or a vector store.
- Names outside the coverage list.

## Acceptance criteria

- [ ] Upload rejects non-PDFs, oversize files and cross-site requests; re-uploading the
      same file is a no-op.
- [ ] Pipeline tests pass with `FakeAnalyzer`; a live run on one sample report logs its
      tokens and cost in `research.llm_calls`.
- [ ] Hitting the monthly budget stops the queue and says so on the hub.
- [ ] A digest regenerates when a document arrives or an earnings report lands, and every
      claim links to a page.

## Rollout

Schema wave; new `research` component (scaffolded, registered for monitoring and trials);
API and web. Owner actions: add `ANTHROPIC_API_KEY` to the secrets store and set the
monthly budget.

## Log

- 2026-12-04: created; backlog until F-052 lands.
