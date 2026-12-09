/**
 * ETF look-through launch list (owner, 2026-12-09): the funds the landing search opens as an ETF page instead of
 * starting a run. One fetch of GET /etf/list per page load, shared by every caller (same pattern as lib/coverage.ts).
 */
import { useEffect, useState } from 'react';
import { getEtfList, type EtfListEntry } from '@/lib/api';

let _cache: EtfListEntry[] | null = null;
let _inflight: Promise<EtfListEntry[]> | null = null;
const _listeners = new Set<(rows: EtfListEntry[]) => void>();

/** Lookup key: upper-case; HK fund codes in the four-digit form ("02800.HK" -> "2800.HK"). */
export function etfKey(ticker: string | null | undefined): string {
  const t = (ticker ?? '').trim().toUpperCase();
  const hk = /^0*(\d{1,5})\.HK$/.exec(t);
  return hk ? `${hk[1].padStart(4, '0')}.HK` : t;
}

export function loadEtfList(): Promise<EtfListEntry[]> {
  if (_cache) return Promise.resolve(_cache);
  if (_inflight) return _inflight;
  _inflight = getEtfList()
    .then((r) => {
      _cache = r.funds ?? [];
      _listeners.forEach((fn) => fn(_cache as EtfListEntry[]));
      return _cache;
    })
    .catch(() => [] as EtfListEntry[])
    .finally(() => { _inflight = null; });
  return _inflight;
}

export function useEtfList(): EtfListEntry[] {
  const [rows, setRows] = useState<EtfListEntry[]>(_cache ?? []);
  useEffect(() => {
    _listeners.add(setRows);
    void loadEtfList().then(setRows);
    return () => { _listeners.delete(setRows); };
  }, []);
  return rows;
}

/** The launch-list entry for a typed symbol ("SPY", "2800.HK", "510300.SS"), or null. A bare four-digit code is not
 *  matched here (it may be a Tokyo or HK stock): HK and Tokyo fund codes need their suffix. */
export function listedEtf(rows: EtfListEntry[], ticker: string | null | undefined): EtfListEntry | null {
  const k = etfKey(ticker);
  if (!k) return null;
  return rows.find((r) => r.ticker === k) ?? null;
}

/** China A-share ETF fund codes (51xxxx / 56xxxx / 58xxxx on SSE, 15xxxx on SZSE) -- cnCanonical rejects these as
 *  stocks, which is right for a run; an ETF suggestion with one of them still belongs to the China market. */
export function isCnEtfCode(ticker: string): boolean {
  return /^(5[1-8]\d{4}\.SS|1[56]\d{4}\.SZ)$/.test(ticker.trim().toUpperCase());
}
