import { Panel } from "../components/ui";
import { errorMessage, useRemote } from "../shared/api";
import { SignedBars } from "../shared/charts";
import { formatDate } from "../shared/format";
import type { EarningsEvent, EarningsResponse, Recommendation, ReportTime } from "../earningsTypes";

const API = "/hub/api/v1/market-data";
const sessions: Record<ReportTime, string> = { bmo: "before the open", amc: "after the close", dmh: "during market hours", unknown: "" };
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });
const ratings: { key: keyof Omit<Recommendation, "period" | "source">; label: string }[] = [
  { key: "strong_buy", label: "Strong buy" }, { key: "buy", label: "Buy" }, { key: "hold", label: "Hold" },
  { key: "sell", label: "Sell" }, { key: "strong_sell", label: "Strong sell" },
];

const eps = (value: number | null) => value === null ? "—" : value.toFixed(2);
const money = (value: number | null) => value === null ? "—" : compact.format(value);
export function surprise(value: number | null): string {
  return value === null ? "—" : `${value > 0 ? "+" : ""}${value.toFixed(1)}%`;
}
const tone = (value: number | null) => value === null || value === 0 ? "" : value > 0 ? "t-num--up" : "t-num--down";

function When({ event }: { event: EarningsEvent }) {
  const session = sessions[event.report_time];
  return <>{formatDate(event.report_date)}{session && <span className="tk-earn__session"> · {session}</span>}</>;
}

function Next({ event }: { event: EarningsEvent | null }) {
  if (!event) return <p className="md-empty">No upcoming report date is known yet.</p>;
  return <dl className="tk-earn__next" aria-label="Next report">
    <div><dt>Next report</dt><dd><When event={event} /></dd></div>
    <div><dt>Quarter</dt><dd>{event.label ?? "—"}</dd></div>
    <div><dt>EPS consensus</dt><dd className="t-num">{eps(event.eps_estimate)}</dd></div>
    <div><dt>Revenue consensus</dt><dd className="t-num">{money(event.revenue_estimate)}</dd></div>
  </dl>;
}

function History({ events }: { events: EarningsEvent[] }) {
  return <div className="instrument-grid tk-fin__grid">
    <table aria-label="Reported quarters">
      <thead><tr>
        <th scope="col">Quarter</th><th scope="col">Reported</th>
        <th scope="col" className="t-num">EPS</th><th scope="col" className="t-num">Consensus</th><th scope="col" className="t-num">Surprise</th>
        <th scope="col" className="t-num">Revenue</th><th scope="col" className="t-num">Surprise</th><th scope="col">Release</th>
      </tr></thead>
      <tbody>{events.map((e, i) => <tr key={e.accession_number ?? e.label ?? i}>
        <th scope="row">{e.label ?? "—"}</th>
        <td><When event={e} /></td>
        <td className="t-num">{eps(e.eps_actual)}</td>
        <td className="t-num">{eps(e.eps_estimate)}</td>
        <td className={`t-num ${tone(e.eps_surprise_pct)}`}>{surprise(e.eps_surprise_pct)}</td>
        <td className="t-num">{money(e.revenue_actual)}</td>
        <td className={`t-num ${tone(e.revenue_surprise_pct)}`}>{surprise(e.revenue_surprise_pct)}</td>
        <td>{e.filing_url ? <a href={e.filing_url} target="_blank" rel="noreferrer">8-K</a> : "—"}</td>
      </tr>)}</tbody>
    </table>
  </div>;
}

function Ratings({ month }: { month: Recommendation }) {
  const total = ratings.reduce((sum, r) => sum + month[r.key], 0);
  if (!total) return null;
  return <div className="tk-earn__ratings">
    <h3 className="tk-earn__h">Analyst ratings · {formatDate(month.period)} · {total} analysts</h3>
    <ul aria-label="Analyst ratings">{ratings.map(r => <li key={r.key}>
      <span>{r.label}</span>
      <span className="tk-earn__bar" aria-hidden="true"><i style={{ width: `${(month[r.key] / total) * 100}%` }} /></span>
      <span className="t-num">{month[r.key]}</span>
    </li>)}</ul>
  </div>;
}

export function Earnings({ listingId }: { listingId: string }) {
  const remote = useRemote<EarningsResponse>(`${API}/instruments/listing/${listingId}/earnings?history=8`);
  const data = remote.data;
  const history = data?.history ?? [];
  const charted = [...history].reverse().filter(e => e.eps_surprise_pct !== null);
  const empty = data && !data.next && !history.length && !data.consensus.length && !data.recommendations.length;
  return <Panel code="ER" title="Earnings" className="tk-fin tk-earn"
    footer={data && !empty && <span>{data.sources.join(" · ")}{data.history.some(e => e.eps_basis === "adjusted") ? " · EPS is the vendor's adjusted (non-GAAP) figure" : ""} · known as of {formatDate(data.known_at?.slice(0, 10))}.</span>}>
    {Boolean(remote.error) && <p role="alert" className="notice notice--error">{errorMessage(remote.error, "Earnings could not be loaded.")}</p>}
    {!data && !remote.error && <p role="status" className="md-loading">Loading earnings…</p>}
    {empty && <p className="md-empty">No earnings data yet. Report dates, surprises and consensus are collected for the coverage list (your holdings and watchlist) by the nightly run after 03:30 UTC. US listings only for now.</p>}
    {data && !empty && <>
      <Next event={data.next} />
      {charted.length > 1 && <div className="tk-fin__chart">
        <h3 className="tk-earn__h">EPS surprise by quarter</h3>
        <SignedBars label="EPS surprise by quarter" bars={charted.map((e, i) => ({
          key: e.label ?? String(i), label: e.label ?? formatDate(e.report_date), value: e.eps_surprise_pct, display: surprise(e.eps_surprise_pct),
        }))} />
      </div>}
      {history.length > 0 && <History events={history} />}
      {data.consensus.length > 0 && <div className="tk-earn__consensus">
        <h3 className="tk-earn__h">Consensus for coming quarters</h3>
        <ul>{data.consensus.map(c => <li key={`${c.label}-${c.metric}-${c.source}`}>
          <span>{c.label} {c.metric === "eps" ? "EPS" : "revenue"}</span>
          <span className="t-num">{c.metric === "eps" ? eps(c.value) : money(c.value)}</span>
        </li>)}</ul>
      </div>}
      {data.recommendations[0] && <Ratings month={data.recommendations[0]} />}
    </>}
  </Panel>;
}
