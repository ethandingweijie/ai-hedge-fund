/**
 * The industry brief's inline [n] citations as source markers (P0-2).
 *
 * The brief cites its research notes as [n] (also "[3][7]" and "[3, 7]"). linkBriefCitations() turns each run
 * of citations the registry knows (registry.brief_refs) into ONE markdown link to "#cite-3-7"; withCiteAnchors()
 * renders that link as a single registry marker ("3,7"), so adjacent markers never read as one number. A run
 * with a number the registry does not know is left as written; a citation the research made but never resolved
 * shows a muted "?" -- never a link.
 */
import ReactMarkdown from 'react-markdown';
import type { Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { mdComponents } from '@/components/report/shared/Markdown';
import type { SourceItem } from '@/lib/reportTypes';
import { useSources } from './SourcesContext';
import { SourceMarker } from './Cite';

const CITE_HREF = /^#cite-(\d{1,3}(?:-\d{1,3})*)$/;
// a run of bracketed citations: [3] / [3, 7] / [3][7] / [3] [7] -- not a markdown link "[3](...)" or a definition "[3]:"
const CITE_RUN = /(?:\[\d{1,3}(?:\s*,\s*\d{1,3})*\]\s?)*\[\d{1,3}(?:\s*,\s*\d{1,3})*\](?![(:])/g;

/** Runs of [n] -> [n](#cite-n-m) when every n is in `refs`; text outside the registry is untouched. */
export function linkBriefCitations(text: string, refs?: Record<string, string | null> | null): string {
  if (!text || !refs || !Object.keys(refs).length) return text;
  return text.replace(CITE_RUN, (run) => {
    const ns = run.match(/\d{1,3}/g) ?? [];
    if (!ns.length || !ns.every(n => n in refs)) return run;
    const trail = /\s$/.test(run) ? ' ' : '';
    return `[${ns.join(',')}](#cite-${ns.join('-')})${trail}`;
  });
}

export function BriefCite({ ns }: { ns: string[] }) {
  const { briefItem } = useSources();
  const items: SourceItem[] = [];
  let unresolved = false;
  for (const n of ns) {
    const it = briefItem(n);
    if (it === undefined) return <>[{ns.join(', ')}]</>;
    if (it === false) continue;                      // another company's source: excluded, no marker
    if (it === null) unresolved = true;
    else if (!items.some(x => x.id === it.id)) items.push(it);
  }
  items.sort((a, b) => a.n - b.n);
  return (
    <>
      {items.length ? <SourceMarker items={items} /> : null}
      {unresolved && !items.length ? (
        <span className="relative -top-[0.5em] ml-0.5 text-[10px] leading-none text-muted-foreground/70"
          title="Cited by the research, but its source was not recorded">?</span>
      ) : null}
    </>
  );
}

/** The given markdown components, with "#cite-…" links rendered as source markers. */
export function withCiteAnchors(components: Components): Components {
  const Base = components.a;
  return {
    ...components,
    a: (props) => {
      const m = CITE_HREF.exec(props.href ?? '');
      if (m) return <BriefCite ns={m[1].split('-')} />;
      if (Base && typeof Base !== 'string') return <Base {...props} />;
      return <a href={props.href} target="_blank" rel="noopener noreferrer">{props.children}</a>;
    },
  };
}

const CITED_COMPONENTS = withCiteAnchors(mdComponents);

/** <Markdown> for text that carries the brief's [n] citations. Without a registry it renders exactly as before. */
export function CitedMarkdown({ children, className = '' }: { children?: string | null; className?: string }) {
  const { registry } = useSources();
  if (!children || !children.trim()) return null;
  return (
    <div className={className}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={CITED_COMPONENTS}>
        {linkBriefCitations(children, registry?.brief_refs)}
      </ReactMarkdown>
    </div>
  );
}
