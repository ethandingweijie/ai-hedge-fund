/**
 * Company logo URLs (P0-3, owner 2026-12-03).
 *
 * The backend resolves a logo per ticker from FMP's profile `image` field and caches it
 * (app/backend/services/company_logo.py). This client batches every <CompanyLogo> mounted in the same tick into one
 * GET /market/logos call, and remembers answers for the session, so a list of 35 chips costs one request.
 *
 * Public route: works signed out (the landing page).
 */
import { API_BASE_URL } from '@/config';

const cache = new Map<string, string | null>();
const waiting = new Map<string, ((url: string | null) => void)[]>();
let timer: ReturnType<typeof setTimeout> | null = null;
const BATCH = 60;   // company_logo.MAX_BATCH

const key = (t: string) => t.trim().toUpperCase();

/** A cached answer: string = URL, null = no logo, undefined = not asked yet. */
export function cachedLogo(ticker: string): string | null | undefined {
  return cache.get(key(ticker));
}

/** Seed answers a list endpoint already carried (e.g. a `logo_url` field), so no request is made for them. */
export function primeLogos(entries: Record<string, string | null | undefined>): void {
  for (const [t, url] of Object.entries(entries)) {
    if (url !== undefined && !cache.has(key(t))) cache.set(key(t), url);
  }
}

async function flush(): Promise<void> {
  timer = null;
  const asked = Array.from(waiting.keys());
  for (let i = 0; i < asked.length; i += BATCH) {
    const chunk = asked.slice(i, i + BATCH);
    let logos: Record<string, string | null> = {};
    try {
      const res = await fetch(`${API_BASE_URL}/market/logos?tickers=${encodeURIComponent(chunk.join(','))}`);
      if (res.ok) logos = ((await res.json()) as { logos?: Record<string, string | null> }).logos ?? {};
    } catch { /* network error: every logo in the chunk falls back to its letter circle */ }
    for (const t of chunk) {
      const url = logos[t] ?? null;
      cache.set(t, url);
      (waiting.get(t) ?? []).forEach(cb => cb(url));
      waiting.delete(t);
    }
  }
}

/** Resolve a ticker's logo URL (null = none). Calls in the same tick share one request. */
export function resolveLogo(ticker: string): Promise<string | null> {
  const t = key(ticker);
  if (!t) return Promise.resolve(null);
  if (cache.has(t)) return Promise.resolve(cache.get(t) ?? null);
  return new Promise(resolve => {
    const list = waiting.get(t);
    if (list) list.push(resolve); else waiting.set(t, [resolve]);
    if (!timer) timer = setTimeout(() => { void flush(); }, 25);
  });
}
