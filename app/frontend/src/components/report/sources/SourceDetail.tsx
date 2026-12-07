/**
 * One source, as the citation sheet / popover shows it: type, title, publisher, date, page or section, the
 * quoted snippet when the source carried one, and a "View document" link in a new tab. The link is only ever
 * the URL the registry holds; a source recorded by name alone says so instead of linking anywhere.
 * Monochrome (lib/semanticColors: green/red are reserved for price change).
 */
import type { SourceItem } from '@/lib/reportTypes';

export function SourceDetail({ item }: { item: SourceItem }) {
  const meta = [item.publisher, item.date].filter(Boolean).join(' · ');
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline gap-2">
        <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] tabular-nums text-foreground/80">{item.n}</span>
        <span className="text-[11px] font-medium uppercase tracking-[0.08em] text-muted-foreground">
          {item.type_label ?? item.type}
          {item.tier === 'low' ? ' · low-tier' : ''}
        </span>
      </div>
      <div className="text-[13.5px] font-medium leading-snug text-foreground break-words">{item.title}</div>
      {meta ? <div className="text-xs text-muted-foreground">{meta}</div> : null}
      {item.where ? <div className="text-xs text-muted-foreground">Location: {item.where}</div> : null}
      {item.snippet ? (
        <blockquote className="border-l-2 border-[var(--hairline)] pl-2.5 text-[12.5px] italic leading-snug text-foreground/80">
          “{item.snippet}”
        </blockquote>
      ) : null}
      {item.cited_for && item.cited_for.length ? (
        <div className="text-xs text-muted-foreground">
          Used for: {item.cited_for.slice(0, 3).join(' · ')}
        </div>
      ) : null}
      {item.verified === false ? (
        <div className="text-xs text-muted-foreground">Not verified against the source text</div>
      ) : null}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-0.5 text-[13px]">
        {item.url ? (
          <a href={item.url} target="_blank" rel="noopener noreferrer"
            className="font-medium text-foreground underline underline-offset-2 hover:opacity-80">
            View document ↗
          </a>
        ) : (
          <span className="text-xs text-muted-foreground">Named in the research; no link on file</span>
        )}
        {item.alt_url ? (
          <a href={item.alt_url} target="_blank" rel="noopener noreferrer"
            className="text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground">
            Other format ↗
          </a>
        ) : null}
      </div>
    </div>
  );
}

export function SourceDetailList({ items, className = '' }: { items: SourceItem[]; className?: string }) {
  return (
    <div className={`divide-y divide-border/60 ${className}`}>
      {items.map((it) => (
        <div key={it.id} className="py-3 first:pt-0 last:pb-0">
          <SourceDetail item={it} />
        </div>
      ))}
    </div>
  );
}
