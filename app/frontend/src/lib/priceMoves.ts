/**
 * Why it moved (P1-5, owner 2026-12-03): dated markers on the report's price chart at the significant moves, each
 * with the item that explains it. Server: GET /market/moves/{ticker}?range=1Y (app/backend/services/price_moves.py).
 *
 * Kept out of the component file so React fast refresh keeps working.
 */
import { useEffect, useState } from 'react';
import { API_BASE_URL } from '@/config';
import { getStoredToken } from '@/contexts/auth-context';

export interface MoveEvent {
  /** Last trading day of the move window (YYYY-MM-DD). */
  date: string;
  start_date: string;
  days: number;
  move_pct: number;
  rel_move_pct: number | null;
  index_move_pct: number | null;
  trigger: 'absolute' | 'relative';
  /** The item's own words (headline, the filing judge's why, or the EPS print); "No clear news found" when none. */
  cause: string;
  cause_kind: 'earnings' | 'filing' | 'news' | null;
  source_type: 'earnings' | 'filing' | 'news' | null;
  source_url: string | null;
  source_title: string | null;
  source_name: string | null;
  also?: { title: string; url: string; source_type: string }[];
}

export interface MovesResponse {
  ticker: string;
  range: string;
  index: string | null;
  events: MoveEvent[];
  computed_at?: string;
}

export function fetchPriceMoves(ticker: string, range: string): Promise<MovesResponse> {
  const token = getStoredToken();
  return fetch(
    `${API_BASE_URL}/market/moves/${encodeURIComponent(ticker.toUpperCase())}?range=${encodeURIComponent(range)}`,
    { headers: token ? { Authorization: `Bearer ${token}` } : {} },
  ).then((r) => (r.ok ? (r.json() as Promise<MovesResponse>) : Promise.reject(new Error(String(r.status)))));
}

/** Markers for one chart range. Fails quiet: a chart without markers is still a chart. */
export function usePriceMoves(ticker: string, range: string): { events: MoveEvent[]; index: string | null } {
  const [state, setState] = useState<{ events: MoveEvent[]; index: string | null }>({ events: [], index: null });
  useEffect(() => {
    let alive = true;
    setState({ events: [], index: null });
    if (!ticker || range === '1D') return;
    fetchPriceMoves(ticker, range)
      .then((d) => { if (alive) setState({ events: Array.isArray(d?.events) ? d.events : [], index: d?.index ?? null }); })
      .catch(() => { if (alive) setState({ events: [], index: null }); });
    return () => { alive = false; };
  }, [ticker, range]);
  return state;
}

export interface PlacedMoveEvent extends MoveEvent {
  /** Index into the chart's history array. */
  idx: number;
  close: number;
}

/**
 * Pin each event to the chart point of its date: the exact day, else the first point within 4 calendar days after
 * it (a chart sampled less than daily). Events outside the chart's span are dropped.
 */
export function placeMoveEvents(
  events: MoveEvent[], history: { date: string; close: number }[],
): PlacedMoveEvent[] {
  if (!events.length || history.length < 2) return [];
  const days = history.map((h) => String(h.date).slice(0, 10));
  const out: PlacedMoveEvent[] = [];
  const used = new Set<number>();
  for (const ev of events) {
    let idx = days.indexOf(ev.date);
    if (idx < 0) {
      const limit = new Date(`${ev.date}T00:00:00Z`).getTime() + 4 * 86_400_000;
      idx = days.findIndex((d) => d > ev.date && new Date(`${d}T00:00:00Z`).getTime() <= limit);
    }
    if (idx < 0 || used.has(idx)) continue;
    used.add(idx);
    out.push({ ...ev, idx, close: history[idx].close });
  }
  return out;
}

export function fmtMovePct(v: number): string {
  return `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(1)}%`;
}

export function fmtMoveDate(d: string, withYear = true): string {
  const dt = new Date(`${d}T00:00:00Z`);
  if (isNaN(dt.getTime())) return d;
  return dt.toLocaleDateString('en-US', {
    month: 'short', day: 'numeric', ...(withYear ? { year: 'numeric' } : {}), timeZone: 'UTC',
  });
}

export function moveSourceLabel(t: MoveEvent['source_type']): string {
  return t === 'filing' ? 'Filing' : t === 'news' ? 'News' : t === 'earnings' ? 'Results' : '';
}
