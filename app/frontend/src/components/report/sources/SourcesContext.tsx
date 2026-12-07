/**
 * Source citations (P0-2, owner 2026-12-03) — the report's source registry in context.
 *
 * The registry is built on read by the backend (src/utils/source_registry.py) and travels in
 * `data.sources[ticker]`. A provider wraps each render path (ReportViewPage desktop, ReportPage desktop,
 * V2ReportView mobile) so any card can drop a <Cite field="..."/> next to a number without prop drilling.
 * With no registry (older payloads, a live run still streaming) every marker renders nothing: a number
 * without a source never gets one.
 *
 * On mobile a marker opens ONE shared bottom sheet held here; on desktop each marker owns a popover.
 */
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import type { SourceItem, SourceRegistry } from '@/lib/reportTypes';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { SourceDetailList } from './SourceDetail';

export interface SourcesContextValue {
  registry: SourceRegistry | null;
  /** The sources behind the given field keys, deduplicated, in display order. */
  itemsFor: (fields: string | string[], opts?: { prefix?: boolean }) => SourceItem[];
  /** The source a brief [n] marker resolves to: an item, null (cited but unresolved), false (excluded as another
   *  company's source: no marker), or undefined (unknown n). */
  briefItem: (n: string | number) => SourceItem | null | false | undefined;
  /** Opens the shared bottom sheet (mobile). */
  openSheet: (items: SourceItem[], heading?: string) => void;
  mobile: boolean;
}

const EMPTY: SourcesContextValue = {
  registry: null,
  itemsFor: () => [],
  briefItem: () => undefined,
  openSheet: () => {},
  mobile: false,
};

const SourcesCtx = createContext<SourcesContextValue>(EMPTY);

export const useSources = () => useContext(SourcesCtx);

/** The registry for a ticker in a run's data, tolerant of key casing and single-ticker runs. */
export function registryFor(data: Record<string, unknown> | undefined | null, ticker?: string | null): SourceRegistry | null {
  const all = (data?.sources ?? null) as Record<string, SourceRegistry> | null;
  if (!all || typeof all !== 'object') return null;
  const keys = Object.keys(all);
  const t = (ticker ?? '').trim();
  const hit = (t && (all[t] ?? all[t.toUpperCase()]))
    || (t ? all[keys.find(k => k.toUpperCase() === t.toUpperCase()) ?? ''] : undefined)
    || (keys.length === 1 ? all[keys[0]] : undefined);
  return hit && Array.isArray(hit.items) ? hit : null;
}

export function SourcesProvider({ registry, children }: { registry: SourceRegistry | null; children: ReactNode }) {
  const { mode } = useLayoutMode();
  const mobile = mode === 'mobile';
  const [sheet, setSheet] = useState<{ items: SourceItem[]; heading?: string } | null>(null);

  const byId = useMemo(() => {
    const m = new Map<string, SourceItem>();
    for (const it of registry?.items ?? []) m.set(it.id, it);
    return m;
  }, [registry]);

  const itemsFor = useCallback((fields: string | string[], opts?: { prefix?: boolean }) => {
    if (!registry) return [];
    const wanted = Array.isArray(fields) ? fields : [fields];
    const keys = opts?.prefix
      ? Object.keys(registry.fields ?? {}).filter(k => wanted.some(w => k.startsWith(w)))
      : wanted;
    const seen = new Set<string>();
    const out: SourceItem[] = [];
    for (const k of keys) {
      for (const id of registry.fields?.[k] ?? []) {
        const it = byId.get(id);
        if (it && !seen.has(id)) { seen.add(id); out.push(it); }
      }
    }
    return out.sort((a, b) => a.n - b.n);
  }, [registry, byId]);

  const briefItem = useCallback((n: string | number) => {
    const refs = registry?.brief_refs;
    if (!refs) return undefined;
    const key = String(n);
    if (!(key in refs)) return undefined;
    const id = refs[key];
    if (id && !byId.has(id) && registry?.excluded?.some(x => x.id === id)) return false;
    return id ? (byId.get(id) ?? null) : null;
  }, [registry, byId]);

  const openSheet = useCallback((items: SourceItem[], heading?: string) => {
    if (items.length) setSheet({ items, heading });
  }, []);

  const value = useMemo<SourcesContextValue>(
    () => ({ registry, itemsFor, briefItem, openSheet, mobile }),
    [registry, itemsFor, briefItem, openSheet, mobile],
  );

  return (
    <SourcesCtx.Provider value={value}>
      {children}
      {mobile && (
        <Sheet open={!!sheet} onOpenChange={(o) => { if (!o) setSheet(null); }}>
          <SheetContent side="bottom" className="max-h-[78vh] overflow-y-auto rounded-t-2xl px-5 pb-8 pt-5">
            <SheetHeader className="text-left">
              <SheetTitle className="text-[15px]">{sheet?.heading ?? (sheet && sheet.items.length > 1 ? 'Sources' : 'Source')}</SheetTitle>
              <SheetDescription className="sr-only">Where this figure or claim comes from</SheetDescription>
            </SheetHeader>
            {sheet ? <SourceDetailList items={sheet.items} className="mt-3" /> : null}
          </SheetContent>
        </Sheet>
      )}
    </SourcesCtx.Provider>
  );
}
