/**
 * <Cite field="guidance" /> — the numbered superscript marker next to a key number or claim (P0-2).
 *
 * Renders nothing when the field has no source in the registry (never a marker without a source). One tap
 * opens the source: a bottom sheet on mobile, a popover on desktop. Several sources behind one figure share
 * one marker ("3,7") and one sheet.
 */
import type { SourceItem } from '@/lib/reportTypes';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { useSources } from './SourcesContext';
import { SourceDetailList } from './SourceDetail';

// Raised with relative positioning, not vertical-align: super, so a marker never opens up the line it sits in.
const MARK_CLS =
  'relative -top-[0.5em] ml-0.5 inline rounded px-0.5 text-[10px] font-medium leading-none tabular-nums '
  + 'text-muted-foreground underline decoration-dotted underline-offset-2 hover:text-foreground '
  + 'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring';

function label(items: SourceItem[]): string {
  const ns = items.map(i => i.n);
  return ns.length <= 3 ? ns.join(',') : `${ns.slice(0, 2).join(',')}+${ns.length - 2}`;
}

/** The marker for an explicit list of sources (used by the brief's inline [n] markers too). */
export function SourceMarker({ items, heading }: { items: SourceItem[]; heading?: string }) {
  const { mobile, openSheet } = useSources();
  if (!items.length) return null;
  const aria = `Source${items.length > 1 ? 's' : ''} ${items.map(i => i.n).join(', ')}`;
  if (mobile) {
    return (
      <button type="button" className={MARK_CLS} aria-label={aria}
        onClick={(e) => { e.preventDefault(); e.stopPropagation(); openSheet(items, heading); }}>
        {label(items)}
      </button>
    );
  }
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className={MARK_CLS} aria-label={aria} onClick={(e) => e.stopPropagation()}>
          {label(items)}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[22rem] max-h-[60vh] overflow-y-auto p-4">
        {heading ? <div className="mb-2 text-xs font-semibold text-muted-foreground">{heading}</div> : null}
        <SourceDetailList items={items} />
      </PopoverContent>
    </Popover>
  );
}

/** The marker for one or more registry fields; `prefix` matches every field starting with the key ("input."). */
export function Cite({ field, prefix = false, heading }: { field: string | string[]; prefix?: boolean; heading?: string }) {
  const { itemsFor } = useSources();
  const items = itemsFor(field, { prefix });
  if (!items.length) return null;
  return <SourceMarker items={items} heading={heading} />;
}

export default Cite;
