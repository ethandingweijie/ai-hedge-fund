/**
 * CompanyLogo -- a ticker's company logo in a circle, or the first letter when there is none (P0-3, 2026-12-03).
 *
 * The URL comes from the backend (FMP profile image, cached server-side; lib/logos.ts batches the lookups). The image
 * loads lazily and any failure -- no logo known, a 404, a blocked host -- shows the letter circle instead, so a list
 * never renders a broken-image icon. Monochrome: the fallback is neutral surface + foreground text.
 */
import { useEffect, useState } from 'react';
import { cachedLogo, resolveLogo } from '@/lib/logos';

/** The letter for the fallback: the company name's first letter, else the ticker's first letter (skipping HK zeros). */
function initialFor(ticker: string, name?: string | null): string {
  const n = (name ?? '').trim();
  if (n) return n[0].toUpperCase();
  const t = ticker.trim().replace(/^0+/, '');
  return (t[0] ?? '?').toUpperCase();
}

export function CompanyLogo({ ticker, name, size = 28, src, className = '' }: {
  ticker: string;
  /** Company name: the fallback letter and the alt text. */
  name?: string | null;
  size?: number;
  /** A logo URL the caller already has (skips the lookup). null = known to have none. */
  src?: string | null;
  className?: string;
}) {
  const [url, setUrl] = useState<string | null | undefined>(src !== undefined ? src : cachedLogo(ticker));
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
    if (src !== undefined) { setUrl(src); return; }
    const known = cachedLogo(ticker);
    if (known !== undefined) { setUrl(known); return; }
    let alive = true;
    setUrl(undefined);
    resolveLogo(ticker).then(u => { if (alive) setUrl(u); });
    return () => { alive = false; };
  }, [ticker, src]);

  const box = { width: size, height: size };
  const showImage = !!url && !failed;

  return (
    <span
      className={`relative inline-flex shrink-0 items-center justify-center overflow-hidden rounded-full border border-border bg-surface-2 ${className}`}
      style={box}
      aria-hidden={showImage ? undefined : true}
    >
      {showImage ? (
        <img
          src={url!}
          alt={name ? `${name} logo` : `${ticker} logo`}
          width={size}
          height={size}
          loading="lazy"
          decoding="async"
          referrerPolicy="no-referrer"
          onError={() => setFailed(true)}
          className="h-full w-full object-contain bg-white p-[12%]"
        />
      ) : (
        <span
          className="font-semibold text-foreground select-none leading-none"
          style={{ fontSize: Math.max(10, Math.round(size * 0.42)) }}
        >
          {initialFor(ticker, name)}
        </span>
      )}
    </span>
  );
}
