/**
 * FilingWatchLine — "New since this report" under the rating (owner, 2026-12-02).
 *
 *   New since this report · 2 filings · not in our numbers yet   [Update analysis]
 *     2 Dec 2026 · SEC EDGAR 8-K items 2.02 — Q3 revenue +14% beat; FY guide raised ... (link)
 *     3 Dec 2026 · Material event (news) — CEO testified to the Senate on ... (Reuters · WSJ · CNBC)
 *
 * research_view.filing_watch is attached on READ by the backend filing watcher (material filings made after the
 * report ran, judged against the report's own assumptions), so an old report says what it does not reflect.
 * Owner, 2026-12-05: material news events (clusters of reputable reporting, judged by the same desk) ride in the same
 * list with kind 'news', labelled "Material event (news)" with the outlets' links, never as a filing.
 * "Update analysis" starts the standard run; the filings / events ride into it as a material development and the new
 * report's material-news line says they were incorporated. Shared by both render paths.
 */
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { FilingWatch, FilingWatchEvent } from '@/lib/reportTypes';
import { useI18n } from '@/i18n';

function fmtDate(iso?: string | null): string | null {
  if (!iso) return null;
  const d = new Date(`${iso.slice(0, 10)}T00:00:00`);
  return isNaN(d.getTime()) ? null : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
}

/** The outlet as its domain, without www. */
function outletName(site?: string | null): string {
  return (site ?? '').replace(/^www\./, '');
}

function NewsSources({ e, compact }: { e: FilingWatchEvent; compact: boolean }) {
  const { t } = useI18n();
  const links = (e.sources ?? []).filter((s) => s.url).slice(0, 4);
  if (links.length === 0) return null;
  return (
    <p className={`${compact ? 'text-[12px]' : 'text-[12.5px]'} text-muted-foreground`}>
      <span>{t('Reported by')} </span>
      {links.map((s, i) => (
        <span key={`${s.url}-${i}`}>
          {i > 0 && <span> · </span>}
          <a href={s.url ?? undefined} target="_blank" rel="noopener noreferrer" title={s.title ?? undefined}
             className="underline underline-offset-2 hover:text-foreground">
            {outletName(s.site) || t('source')}
          </a>
        </span>
      ))}
    </p>
  );
}

export function FilingWatchLine({ watch, ticker, compact = false }: { watch?: FilingWatch | null; ticker: string; compact?: boolean }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [open, setOpen] = useState(true);
  const events = watch?.events ?? [];
  if (events.length === 0) return null;
  const size = compact ? 'text-[13px]' : 'text-sm';
  const n = watch?.count ?? events.length;
  const nNews = watch?.news ?? events.filter((e) => e.kind === 'news').length;
  const nFilings = watch?.filings ?? Math.max(0, n - nNews);
  const counts: string[] = [];
  if (nFilings > 0) counts.push(t(nFilings === 1 ? '{n} material filing' : '{n} material filings', { n: nFilings }));
  if (nNews > 0) counts.push(t(nNews === 1 ? '{n} material news event' : '{n} material news events', { n: nNews }));
  return (
    <div className={`${size} leading-relaxed rounded-lg border border-border px-3 py-2`} data-testid="filing-watch">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="font-semibold text-foreground">{t('New since this report')}</span>
        <span className="text-muted-foreground">·</span>
        <span className="text-foreground">{counts.join(' · ')}</span>
        <span className="text-muted-foreground">·</span>
        <span className="text-muted-foreground">{t('not in our numbers yet')}</span>
        <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
                className="tap-compact underline underline-offset-2 text-foreground hover:text-foreground/70">
          {open ? t('hide') : t('show')}
        </button>
        <button type="button" onClick={() => navigate('/report', { state: { runTicker: ticker } })}
                className="ml-auto h-7 px-3 rounded-full bg-primary text-primary-foreground text-xs font-semibold">
          {t('Update analysis')}
        </button>
      </div>
      {open && (
        <ul className="mt-2 space-y-1.5 border-l border-border pl-3">
          {events.map((e) => {
            const news = e.kind === 'news';
            return (
              <li key={e.event_id} className={compact ? 'text-[12.5px]' : 'text-[13px]'} data-kind={news ? 'news' : 'filing'}>
                <span className="text-muted-foreground">
                  {fmtDate(e.filed_at)} · {news ? t('Material event (news)') : `${e.source}${e.form ? ` ${e.form}` : ''}`}
                </span>
                {e.severity === 'high' && <span className="ml-1.5 font-semibold text-foreground">{t('High impact')}</span>}
                <p className="text-foreground">{e.why || e.title}</p>
                {news ? (
                  <NewsSources e={e} compact={compact} />
                ) : e.url && (
                  <a href={e.url} target="_blank" rel="noopener noreferrer"
                     className="underline underline-offset-2 text-muted-foreground hover:text-foreground">
                    {t('Read the filing')}
                  </a>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
