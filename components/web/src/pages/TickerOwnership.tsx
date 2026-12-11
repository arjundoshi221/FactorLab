import { Panel } from "../components/ui";
import { errorMessage, useRemote } from "../shared/api";
import { formatDate } from "../shared/format";
import type { CorporateAction, OwnershipResponse } from "../fundamentalsTypes";

const API = "/hub/api/v1/market-data";
const categoryLabels: Record<string, string> = { promoter: "Promoter & group", public: "Public", employee_trusts: "Employee trusts" };
const actionLabels: Record<string, string> = {
  dividend: "Dividend", split: "Split / bonus", rights: "Rights", spinoff: "Demerger", merger: "Merger", delisting: "Delisting",
};
const percent = (value: number | null | undefined) => value === null || value === undefined ? "—" : `${value.toFixed(2)}%`;

/** What the action did, in one phrase: "₹6.00 per share", "2-for-1", or the exchange's subject. */
export function actionDetail(action: CorporateAction): string {
  if (action.action_type === "dividend" && action.cash_amount !== null)
    return `${action.currency === "INR" ? "₹" : action.currency ? `${action.currency} ` : ""}${action.cash_amount.toFixed(2)} per share`;
  if (action.action_type === "split" && action.split_from && action.split_to) return `${action.split_from}-for-${action.split_to}`;
  return action.description;
}

/** Quarterly shareholding pattern and corporate actions (India listings, from NSE filings). */
export function Ownership({ listingId }: { listingId: string }) {
  const remote = useRemote<OwnershipResponse>(`${API}/instruments/listing/${listingId}/ownership?quarters=8&actions=20`);
  const data = remote.data;
  const empty = data && !data.shareholding.length && !data.corporate_actions.length;
  return <Panel code="OW" title="Ownership & corporate actions" className="tk-fin tk-own"
    footer={data && !empty && <span>NSE filings · shareholding as disseminated by the exchange, revisions replace the original from their own date.</span>}>
    {Boolean(remote.error) && <p role="alert" className="notice notice--error">{errorMessage(remote.error, "Ownership could not be loaded.")}</p>}
    {!data && !remote.error && <p role="status" className="md-loading">Loading ownership…</p>}
    {empty && <p className="md-empty">No shareholding pattern or corporate actions yet. They are collected with Indian fundamentals for the coverage list.</p>}
    {data && data.shareholding.length > 0 && <div className="instrument-grid tk-fin__grid">
      <table aria-label="Shareholding pattern">
        <thead><tr><th scope="col">Shareholding</th>{data.shareholding.map(p => <th key={p.period_end} scope="col" className="t-num"
          title={`Disseminated ${formatDate(p.observed_at.slice(0, 10))}${p.revised ? " (revised)" : ""}`}>{formatDate(p.period_end)}{p.revised ? " *" : ""}</th>)}</tr></thead>
        <tbody>{data.categories.map(c => <tr key={c}>
          <th scope="row">{categoryLabels[c] ?? c}</th>
          {data.shareholding.map(p => <td key={p.period_end} className="t-num">{percent(p.percent[c])}</td>)}
        </tr>)}</tbody>
      </table>
    </div>}
    {data && data.corporate_actions.length > 0 && <>
      <h3 className="tk-earn__h">Corporate actions</h3>
      <div className="instrument-grid tk-fin__grid">
        <table aria-label="Corporate actions">
          <thead><tr><th scope="col">Ex-date</th><th scope="col">Action</th><th scope="col">Detail</th><th scope="col">Record date</th></tr></thead>
          <tbody>{data.corporate_actions.map((a, i) => <tr key={`${a.ex_date}-${a.action_type}-${i}`}>
            <td>{formatDate(a.ex_date)}</td>
            <td>{actionLabels[a.action_type] ?? a.action_type}</td>
            <td title={a.description}>{actionDetail(a)}</td>
            <td>{a.record_date ? formatDate(a.record_date) : "—"}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </>}
  </Panel>;
}
