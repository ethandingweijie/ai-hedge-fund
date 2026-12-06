/**
 * StoryRow — one story (clustered news or a company filing) as the news terminal serves it.
 *
 * Shared by the News page and the report's News tab, so the two never drift into different news idioms.
 * Monochrome: direction is a word, weight is text emphasis and a neutral bar (green / red mean price change only).
 */

import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ChevronDown, ChevronUp, ExternalLink } from 'lucide-react';
import type { TerminalStory } from '@/lib/api';
import { timeAgo } from '@/lib/utils';
import { badgeTone } from '@/lib/semanticColors';

const DIRECTION_WORD: Record<string, string> = {
  positive: 'Positive', negative: 'Negative', mixed: 'Mixed',
};

function siteName(site?: string | null): string {
  return (site || '').replace(/^https?:\/\/(www\.)?/, '').replace(/\/.*$/, '');
}

function ImportanceBar({ value, basis }: { value: number; basis: string }) {
  return (
    <div className="flex items-center gap-2 shrink-0" title={basis}>
      <div className="w-12 h-1 rounded-full bg-surface-2 overflow-hidden">
        <div className="h-full bg-foreground/70" style={{ width: `${Math.max(4, value)}%` }} />
      </div>
      <span className="text-[11px] tabular-nums text-content-muted w-5 text-right">{value}</span>
    </div>
  );
}

export function StoryRow({ s, onTicker, compact = false }: {
  s: TerminalStory;
  /** Clicking the ticker filters the feed; omitted on a single company's tab, where the ticker is hidden. */
  onTicker?: (t: string) => void;
  /** The report tab: no ticker, no report link, no desktop indent. */
  compact?: boolean;
}) {
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const outlets = s.kind === 'filing'
    ? s.form_label || 'Filing'
    : `${s.sources.length} source${s.sources.length === 1 ? '' : 's'}`;
  const verdict = s.material
    ? [`Material`, s.severity ? `${s.severity} severity` : null,
       s.direction && DIRECTION_WORD[s.direction] ? DIRECTION_WORD[s.direction] : null]
      .filter(Boolean).join(' · ')
    : null;
  const strong = s.importance >= 66;
  const indent = compact ? '' : 'md:pl-16';
  return (
    <div className="py-3">
      <div className="flex items-center gap-2 text-[11px] text-content-muted">
        <span className={`tabular-nums shrink-0 ${compact ? '' : 'w-14'}`}>{timeAgo(s.last_at)}</span>
        {!compact && (
          <button type="button" onClick={() => onTicker?.(s.ticker)}
            className="font-semibold text-content-high tabular-nums hover:underline">{s.ticker}</button>
        )}
        {s.kind === 'filing' && (
          <span className={`px-1.5 py-px rounded text-[10px] tracking-wide ${badgeTone('outline')}`}>FILING</span>
        )}
        <span className="truncate">{outlets}</span>
        <span className="flex-1" />
        <ImportanceBar value={s.importance} basis={s.importance_basis} />
      </div>

      <a href={s.url || undefined} target="_blank" rel="noopener noreferrer"
        className={`block mt-1 ${indent} text-[15px] leading-snug hover:underline ${strong
          ? 'text-content-high font-semibold' : 'text-content-medium'}`}>
        {s.headline}
      </a>

      {(verdict || s.why) && (
        <div className={`mt-1 ${indent} text-[13px] leading-snug`}>
          {verdict && <span className="font-semibold text-content-high">{verdict}</span>}
          {s.drivers.length > 0 && (
            <span className="text-content-muted"> · bears on {s.drivers.map(d => d.replace(/_/g, ' ')).join(', ')}</span>
          )}
          {s.why && <p className="text-content-medium mt-0.5">{s.why}</p>}
        </div>
      )}

      <div className={`mt-1.5 ${indent} flex items-center gap-3 text-[12px] text-content-muted`}>
        {s.kind === 'news' && s.sources.length > 1 && (
          <button type="button" onClick={() => setOpen(o => !o)} className="inline-flex items-center gap-1 hover:text-content-high">
            {open ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
            {open ? 'Hide sources' : s.sources.slice(0, 3).map(x => siteName(x.site)).filter(Boolean).join(', ')
              + (s.sources.length > 3 ? ` +${s.sources.length - 3}` : '')}
          </button>
        )}
        {s.kind === 'news' && s.sources.length === 1 && <span>{siteName(s.sources[0].site)}</span>}
        {!compact && s.report?.run_id && (
          <button type="button" onClick={() => navigate(`/report/${s.report!.run_id}`)}
            className="hover:text-content-high hover:underline">
            Our report{s.report.rating ? ` · ${s.report.rating}` : ''}
          </button>
        )}
      </div>

      {open && (
        <ul className={`mt-2 ${indent} space-y-1.5`}>
          {s.sources.map((x, i) => (
            <li key={`${x.url}-${i}`} className="text-[13px] leading-snug">
              <a href={x.url || undefined} target="_blank" rel="noopener noreferrer"
                className="group inline-flex gap-1.5 text-content-medium hover:text-content-high">
                <span className="text-content-muted shrink-0 w-28 truncate">{siteName(x.site)}</span>
                <span className="group-hover:underline">{x.title}</span>
                <ExternalLink className="w-3 h-3 mt-0.5 shrink-0 opacity-0 group-hover:opacity-60" />
              </a>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

