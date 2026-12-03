/**
 * Covered universe (owner, 2026-12-03, P0-1): the names the system keeps a finished report on.
 *
 * One fetch of GET /analysis/covered per page load (refreshed after COVERAGE_TTL_MS), shared by every caller:
 * the landing search ("Ready" tag + open the report instead of starting a run), the report's "Updated / Run a fresh
 * analysis" bar and the Coverage page.
 */
import { useEffect, useState } from 'react';
import { getCoverage, type CoveredName } from '@/lib/api';

const COVERAGE_TTL_MS = 5 * 60 * 1000;

let _cache: { at: number; rows: CoveredName[] } | null = null;
let _inflight: Promise<CoveredName[]> | null = null;
const _listeners = new Set<(rows: CoveredName[]) => void>();

/** Canonical lookup key: HK codes in any spelling ("9988", "9988.HK", "09988.HK") -> "09988.HK"; others upper-cased. */
export function coveredKey(ticker: string | null | undefined): string {
  const t = (ticker ?? '').trim().toUpperCase();
  const hk = /^(\d{1,5})(\.HK)?$/.exec(t);
  return hk ? `${hk[1].padStart(5, '0')}.HK` : t;
}

export function loadCoverage(force = false): Promise<CoveredName[]> {
  if (!force && _cache && Date.now() - _cache.at < COVERAGE_TTL_MS) return Promise.resolve(_cache.rows);
  if (_inflight) return _inflight;
  _inflight = getCoverage()
    .then((rows) => {
      _cache = { at: Date.now(), rows };
      _listeners.forEach((fn) => fn(rows));
      return rows;
    })
    .catch(() => _cache?.rows ?? [])
    .finally(() => { _inflight = null; });
  return _inflight;
}

/** The covered list (empty until loaded; never throws). */
export function useCoverage(): CoveredName[] {
  const [rows, setRows] = useState<CoveredName[]>(_cache?.rows ?? []);
  useEffect(() => {
    _listeners.add(setRows);
    void loadCoverage().then(setRows);
    return () => { _listeners.delete(setRows); };
  }, []);
  return rows;
}

export function coverageMap(rows: CoveredName[]): Map<string, CoveredName> {
  return new Map(rows.map((r) => [coveredKey(r.ticker), r]));
}

/** The ready covered report for a ticker, or null. */
export function readyCovered(rows: CoveredName[], ticker: string | null | undefined): CoveredName | null {
  const key = coveredKey(ticker);
  const row = rows.find((r) => coveredKey(r.ticker) === key);
  return row && row.status === 'ready' && row.run_id ? row : null;
}
