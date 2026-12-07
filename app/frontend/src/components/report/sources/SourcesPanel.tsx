/**
 * Sources — every source the report rests on, grouped by type, numbered as the markers in the text (P0-2).
 *
 * Shared by the desktop paths (ReportViewPage, ReportPage) and the mobile V2ReportView (Research → Sources).
 * Each row opens its source in a new tab when the registry holds a link; a source recorded by name alone is
 * listed without one. Large groups (search results) start collapsed to their first rows.
 */
import { useMemo, useState } from 'react';
import { Card } from '@/components/ui/card';
import type { SourceItem } from '@/lib/reportTypes';
import { useSources } from './SourcesContext';

const GROUP_PREVIEW = 6;

function SourceRow({ it }: { it: SourceItem }) {
  const [open, setOpen] = useState(false);
  const meta = [it.publisher, it.date].filter(Boolean).join(' · ');
  const hasMore = !!(it.where || it.snippet || (it.cited_for && it.cited_for.length));
  return (
    <li id={`source-${it.n}`} className="flex gap-3 py-2.5 scroll-mt-28">
      <span className="w-7 shrink-0 pt-px text-right font-mono text-xs tabular-nums text-muted-foreground">{it.n}</span>
      <div className="min-w-0 flex-1">
        <div className="text-[13.5px] leading-snug text-foreground break-words">
          {it.url ? (
            <a href={it.url} target="_blank" rel="noopener noreferrer"
              className="font-medium underline decoration-dotted underline-offset-2 hover:opacity-80">
              {it.title}
            </a>
          ) : <span className="font-medium">{it.title}</span>}
          {it.verified === false ? <span className="ml-1.5 text-xs text-muted-foreground">· not verified</span> : null}
          {it.tier === 'low' ? <span className="ml-1.5 text-xs text-muted-foreground">· low-tier</span> : null}
        </div>
        {meta ? <div className="mt-0.5 text-xs text-muted-foreground">{meta}</div> : null}
        {hasMore ? (
          <button type="button" onClick={() => setOpen(o => !o)}
            className="mt-0.5 text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline">
            {open ? 'Hide detail' : 'Detail'}
          </button>
        ) : null}
        {open ? (
          <div className="mt-1 space-y-1 text-xs text-muted-foreground">
            {it.where ? <div>Location: {it.where}</div> : null}
            {it.snippet ? <blockquote className="border-l-2 border-[var(--hairline)] pl-2 italic text-foreground/80">“{it.snippet}”</blockquote> : null}
            {it.cited_for && it.cited_for.length ? <div>Used for: {it.cited_for.join(' · ')}</div> : null}
          </div>
        ) : null}
      </div>
    </li>
  );
}

function Group({ label, items }: { label: string; items: SourceItem[] }) {
  const [all, setAll] = useState(items.length <= GROUP_PREVIEW + 2);
  const shown = all ? items : items.slice(0, GROUP_PREVIEW);
  return (
    <section>
      <div className="flex items-baseline justify-between border-b border-[var(--hairline)] pb-1.5">
        <h4 className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">{label}</h4>
        <span className="text-xs tabular-nums text-muted-foreground">{items.length}</span>
      </div>
      <ol className="divide-y divide-border/50">
        {shown.map(it => <SourceRow key={it.id} it={it} />)}
      </ol>
      {!all ? (
        <button type="button" onClick={() => setAll(true)}
          className="mt-1 text-xs font-medium text-muted-foreground hover:text-foreground">
          Show all {items.length}
        </button>
      ) : null}
    </section>
  );
}

export function SourcesPanel({ bare = false }: { bare?: boolean }) {
  const { registry } = useSources();
  const groups = useMemo(() => {
    const out: { label: string; items: SourceItem[] }[] = [];
    for (const it of registry?.items ?? []) {
      const label = it.type_label ?? it.type;
      const g = out.find(x => x.label === label);
      if (g) g.items.push(it); else out.push({ label, items: [it] });
    }
    return out;
  }, [registry]);
  if (!registry || !registry.items?.length) return null;
  const linked = registry.items.filter(i => i.url).length;

  const body = (
    <div className="space-y-5">
      <div>
        {/* The desktop section anchor already titles it "Sources"; the mobile sub-tab does not. */}
        {bare ? <h3 className="text-[15px] font-semibold">Sources</h3> : null}
        <p className={`${bare ? 'mt-1 ' : ''}text-xs text-muted-foreground`}>
          {registry.items.length} source{registry.items.length === 1 ? '' : 's'} · {linked} with a link.
          Numbers match the markers beside figures and in the research. A figure without a marker is a model
          estimate or has no recorded source.
          {registry.excluded?.length
            ? ` ${registry.excluded.length} source${registry.excluded.length === 1 ? '' : 's'} about a different company ${registry.excluded.length === 1 ? 'was' : 'were'} excluded.`
            : ''}
        </p>
      </div>
      {groups.map(g => <Group key={g.label} label={g.label} items={g.items} />)}
    </div>
  );
  return bare ? body : <Card className="p-5">{body}</Card>;
}

export default SourcesPanel;
