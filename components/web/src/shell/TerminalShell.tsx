import { useEffect, useRef, useState, type ReactNode } from "react";

import type { StatusSummary } from "../pages/MonitoringStatus";
import { useRemote } from "../shared/api";
import { WEB_VERSION } from "../shared/build";
import { CommandPalette } from "./CommandPalette";
import { useLocation } from "./location";
import { MarketClocks } from "./MarketClocks";
import { COCKPIT, locate, sections, type NavItem, type SectionId } from "./nav";
import { TickerTape } from "./TickerTape";

const verdictLabel: Record<StatusSummary["verdict"], string> = {
  ok: "All systems working", attention: "Needs attention", critical: "Critical problem", unknown: "Status unknown",
};

function HealthLight() {
  const remote = useRemote<StatusSummary>("/hub/api/v1/monitoring/summary", 30_000);
  // The shell renders on every page; ignore any payload that is not a status summary.
  const data = remote.data && remote.data.counts && remote.data.verdict in verdictLabel ? remote.data : null;
  const error = remote.error;
  const verdict = data?.verdict ?? "unknown";
  const problems = data ? data.counts.critical + data.counts.warning : 0;
  const label = error && !data ? "Monitor unreachable" : verdictLabel[verdict];
  return (
    <a className={`term-health term-health--${error && !data ? "unknown" : verdict}`} href="/monitoring" title={label} aria-label={`System status: ${label}`}>
      <i aria-hidden="true" />
      <span>SYS</span>
      {problems > 0 && <b>{problems}</b>}
    </a>
  );
}

const GO_KEYS: Record<string, string> = { h: "/", d: "/market-data", p: "/portfolio", o: "/ops", m: "/monitoring", t: "/portfolio/trades" };

function isTyping(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return Boolean(element && (element.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(element.tagName)));
}

/** Terminal chrome: left sidebar (brand, command bar, grouped pages, clocks, health), quote tape and status line. */
export function TerminalShell({ children }: { children: ReactNode }) {
  const { path, search } = useLocation();
  const { section, item } = locate(path, search);
  const [palette, setPalette] = useState(false);
  const [drawer, setDrawer] = useState(false);
  const pendingGo = useRef(0);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPalette((open) => !open);
        return;
      }
      if (event.key === "Escape") setDrawer(false);
      if (isTyping(event.target) || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === "/") {
        event.preventDefault();
        setPalette(true);
      } else if (event.key === "g") {
        pendingGo.current = Date.now();
      } else if (Date.now() - pendingGo.current < 900 && GO_KEYS[event.key]) {
        pendingGo.current = 0;
        window.location.assign(GO_KEYS[event.key]);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // On short screens the nav scrolls: keep the current page's link in view.
  useEffect(() => {
    document.querySelector<HTMLElement>(".term-nav a.active")?.scrollIntoView?.({ block: "nearest" });
  }, [item]);

  const activeSection: SectionId | null = section?.id ?? null;
  const openPalette = () => { setDrawer(false); setPalette(true); };
  const link = (entry: NavItem) => (
    <a href={entry.href} className={entry === item ? "active" : ""} aria-current={entry === item ? "page" : undefined}>
      <code aria-hidden="true">{entry.code}</code>{entry.label}
    </a>
  );
  return (
    <div className={`term${drawer ? " term--drawer" : ""}`}>
      <header className="term-mobilebar">
        <button type="button" className="term-menu" onClick={() => setDrawer((open) => !open)} aria-expanded={drawer} aria-controls="term-side" aria-label="Open navigation">
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 4h12M2 8h12M2 12h12" /></svg>
        </button>
        <span className="term-mobilebar__where">{item ? <><code>{item.code}</code>{item.label}</> : "FactorLab"}</span>
        <button type="button" className="term-command term-command--icon" onClick={openPalette} aria-label="Search pages and tickers">
          <span aria-hidden="true">&gt;</span>
        </button>
      </header>
      <aside id="term-side" className="term-side">
        <a className="term-brand" href="/" aria-label="FactorLab home">
          <span className="term-brand__mark" aria-hidden="true">FL</span>
          <strong>FactorLab</strong>
        </a>
        <button type="button" className="term-command" onClick={openPalette} aria-label="Open command bar" aria-keyshortcuts="Control+K">
          <span aria-hidden="true">&gt;</span>
          <span className="term-command__hint">Page or ticker</span>
          <kbd>Ctrl K</kbd>
        </button>
        <nav className="term-nav" aria-label="Primary navigation">
          <ul className="term-nav__home"><li>{link(COCKPIT)}</li></ul>
          {sections.map((entry) => (
            <section key={entry.id} className={activeSection === entry.id ? "active" : ""} aria-labelledby={`term-nav-${entry.id}`}>
              <h2 id={`term-nav-${entry.id}`}>{entry.label}</h2>
              <ul>{entry.items.map((sub) => <li key={sub.href}>{link(sub)}</li>)}</ul>
            </section>
          ))}
        </nav>
        <div className="term-side__foot">
          <MarketClocks />
          <HealthLight />
        </div>
      </aside>
      {drawer && <button type="button" className="term-scrim" aria-label="Close navigation" onClick={() => setDrawer(false)} />}
      <div className="term-main">
        <TickerTape />
        <div className="term-body">{children}</div>
      </div>
      <footer className="term-status" aria-label="Status line">
        <span><b>FACTORLAB</b> Private system</span>
        <span>{item ? `${item.code} · ${item.label}` : path}</span>
        <span className="term-status__spacer" />
        <span>Asia/Kolkata</span>
        <span>Web {WEB_VERSION ? `v${WEB_VERSION}` : "dev"}</span>
        <span><kbd>Ctrl K</kbd> command · <kbd>g</kbd> then <kbd>h</kbd>/<kbd>d</kbd>/<kbd>p</kbd>/<kbd>o</kbd></span>
      </footer>
      <CommandPalette open={palette} onClose={() => setPalette(false)} />
    </div>
  );
}
