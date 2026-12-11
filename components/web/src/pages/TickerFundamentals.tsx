import { useState } from "react";
import { Panel, Segmented } from "../components/ui";
import { errorMessage, fetchJson, useRemote } from "../shared/api";
import { SignedBars } from "../shared/charts";
import { formatDate } from "../shared/format";
import type { CoverageStatus, FundamentalRow, FundamentalsBasis, FundamentalsResponse, StatementBlock } from "../fundamentalsTypes";

const API = "/hub/api/v1/market-data";
const bases: { id: FundamentalsBasis; label: string }[] = [
  { id: "quarter", label: "Quarterly" }, { id: "annual", label: "Annual" }, { id: "ttm", label: "TTM" },
];
const titles: Record<StatementBlock["statement"], string> = { income: "Income", balance: "Balance sheet", cashflow: "Cash flow" };
const methods: Record<string, string> = {
  reported: "As reported", ytd_difference: "Year-to-date difference", fy_minus_9m: "Fiscal year minus nine months",
  sum_4q: "Sum of four quarters", formula: "Derived from other lines",
};
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });
const indian = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });

/** Statement figures: compact money and share counts, two decimals per share, percent ratios.
 * Rupee amounts are in crore (1 cr = 10 million) with Indian digit grouping, as Indian filings report them. */
export function figure(value: number | null, unit: FundamentalRow["unit"], currency?: string | null): string {
  if (value === null) return "—";
  if (unit === "per_share") return value.toFixed(2);
  if (unit === "ratio") return `${(value * 100).toFixed(1)}%`;
  if (unit === "currency" && currency === "INR") return `${indian.format(value / 1e7)} cr`;
  return compact.format(value);
}

/** Which filings a mapping version standardizes. */
export function filingSource(mapping: string): string {
  return mapping.startsWith("ind-as") ? "NSE filings (Ind-AS)" : "SEC filings";
}

function Statement({ block, labels, currency }: { block: StatementBlock; labels: string[]; currency: string | null }) {
  return <div className="instrument-grid tk-fin__grid">
    <table aria-label={`${titles[block.statement]} statement`}>
      <thead><tr><th scope="col">{titles[block.statement]}</th>{labels.map(l => <th key={l} scope="col" className="t-num">{l}</th>)}</tr></thead>
      <tbody>{block.rows.map(row => <tr key={row.metric}>
        <th scope="row">{row.label}</th>
        {row.values.map((v, i) => <td key={i} className="t-num" title={row.methods[i] ? methods[row.methods[i]!] ?? row.methods[i]! : undefined}>{figure(v, row.unit, currency)}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

/** Add or remove the listing from the watchlist; holdings are covered without it. */
export function WatchToggle({ listingId }: { listingId: string }) {
  const remote = useRemote<CoverageStatus>(`${API}/coverage/listing/${listingId}`);
  const [saved, setSaved] = useState<CoverageStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const status = saved?.listing_id === listingId ? saved : remote.data;
  if (!status) return null;
  const held = status.reasons.includes("holding");
  async function toggle() {
    setBusy(true);
    setError(null);
    try {
      setSaved(await fetchJson<CoverageStatus>(`${API}/watchlist/${listingId}`, { method: status!.watchlist ? "DELETE" : "PUT" }));
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }
  return <span className="tk-watch">
    {held && <span className="t-chip" title="Covered because it is held in a live account">Held</span>}
    <button type="button" className="button-secondary" aria-pressed={status.watchlist} disabled={busy} onClick={() => void toggle()}>
      {status.watchlist ? "★ On watchlist" : "☆ Add to watchlist"}
    </button>
    {Boolean(error) && <span role="alert" className="tk-watch__error">{errorMessage(error, "The watchlist could not be updated.")}</span>}
  </span>;
}

export function Fundamentals({ listingId }: { listingId: string }) {
  const [basis, setBasis] = useState<FundamentalsBasis>("quarter");
  const remote = useRemote<FundamentalsResponse>(`${API}/instruments/listing/${listingId}/fundamentals?basis=${basis}&periods=8`);
  const data = remote.data?.basis === basis ? remote.data : null;
  const blocks = data?.statements ?? [];
  const [statement, setStatement] = useState<StatementBlock["statement"]>("income");
  const shown = blocks.find(b => b.statement === statement) ?? blocks[0];
  const rows = blocks.flatMap(b => b.rows);
  const charted = data?.chart ?? [];
  const [metric, setMetric] = useState<string>("revenue");
  const series = rows.find(r => r.metric === (charted.includes(metric) ? metric : charted[0]));
  return <Panel code="FN" title="Fundamentals" className="tk-fin" tools={<>
    <WatchToggle listingId={listingId} />
    <Segmented label="Fundamentals period" value={basis} onChange={setBasis} options={bases} />
  </>}
    footer={data && data.periods.length > 0 && <span>{filingSource(data.mapping)}, standardized ({data.mapping}){data.currency ? ` · ${data.currency}${data.currency === "INR" ? " (amounts in crore)" : ""}` : ""} · known as of {formatDate(data.known_at?.slice(0, 10))}. Hover a figure to see how it was derived.</span>}>
    {Boolean(remote.error) && <p role="alert" className="notice notice--error">{errorMessage(remote.error, "Fundamentals could not be loaded.")}</p>}
    {!data && !remote.error && <p role="status" className="md-loading">Loading fundamentals…</p>}
    {data && !data.periods.length && <p className="md-empty">No standardized fundamentals yet. They are collected for the coverage list (your holdings and watchlist) by a nightly run (US after 03:30 UTC from SEC filings; India after 20:30 IST from NSE filings), so a name added to the watchlist fills in the next day. US and Indian listings are supported.</p>}
    {data && data.periods.length > 0 && <>
      {series && <div className="tk-fin__chart">
        {charted.length > 1 && <Segmented label="Charted metric" value={series.metric} onChange={setMetric}
          options={charted.map(m => ({ id: m, label: rows.find(r => r.metric === m)?.label ?? m }))} />}
        <SignedBars label={`${series.label} by period`} bars={data.labels.map((label, i) => ({
          key: data.periods[i], label, value: series.values[i], display: figure(series.values[i], series.unit, data.currency),
        }))} />
      </div>}
      {blocks.length > 1 && <Segmented label="Statement" value={shown!.statement} onChange={setStatement}
        options={blocks.map(b => ({ id: b.statement, label: titles[b.statement] }))} />}
      {shown && <Statement block={shown} labels={data.labels} currency={data.currency} />}
    </>}
  </Panel>;
}
