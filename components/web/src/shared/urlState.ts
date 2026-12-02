import { useCallback, useEffect, useState } from "react";

/** Read and update the page's query string without a router. */
/** Fired after any `useUrlParams` update, so every reader on the page sees the same URL. */
const URL_EVENT = "factorlab:url";

export function useUrlParams(): [URLSearchParams, (update: (params: URLSearchParams) => void, push?: boolean) => void] {
  const [search, setSearch] = useState(() => window.location.search);

  useEffect(() => {
    const onPop = () => setSearch(window.location.search);
    window.addEventListener("popstate", onPop);
    window.addEventListener(URL_EVENT, onPop);
    return () => { window.removeEventListener("popstate", onPop); window.removeEventListener(URL_EVENT, onPop); };
  }, []);

  const update = useCallback((change: (params: URLSearchParams) => void, push = false) => {
    const params = new URLSearchParams(window.location.search);
    change(params);
    const query = params.toString();
    const next = `${window.location.pathname}${query ? `?${query}` : ""}`;
    if (push) window.history.pushState({}, "", next);
    else window.history.replaceState({}, "", next);
    setSearch(query ? `?${query}` : "");
    window.dispatchEvent(new Event(URL_EVENT));
  }, []);

  return [new URLSearchParams(search), update];
}

/** A listing's own page: chart, stats, position and links. */
export const tickerHref = (listingId: string) => `/market-data/tickers/${listingId}`;
