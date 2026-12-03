/**
 * Covered report bar (owner, 2026-12-03, P0-1): on a report the system keeps for a covered name, say when it was
 * last updated and offer a fresh run. The fresh run is the normal run path (credits and dedup apply as usual) via
 * ReportPage's `runTicker` navigation state.
 *
 * Renders nothing unless `runId` is the covered report of `ticker`, so it can be mounted on every report (desktop
 * ReportViewPage and mobile V2ReportView) without touching a user's own runs.
 */
import { useNavigate } from 'react-router-dom';
import { RefreshCw } from 'lucide-react';
import { useCoverage, coveredKey } from '@/lib/coverage';
import { parseBackendIso } from '@/lib/utils';
import { useI18n } from '@/i18n';

export function CoveredReportBar({ ticker, runId, className = '' }: { ticker: string; runId?: string | null; className?: string }) {
  const { t: tr } = useI18n();
  const navigate = useNavigate();
  const rows = useCoverage();
  if (!ticker || !runId) return null;
  const row = rows.find((r) => r.run_id === runId && coveredKey(r.ticker) === coveredKey(ticker));
  if (!row || !row.run_at) return null;
  const when = parseBackendIso(row.run_at);
  const label = Number.isNaN(when.getTime())
    ? ''
    : when.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  return (
    <div className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-card shadow-sm px-4 py-3 ${className}`}>
      <div className="min-w-0 text-[13px]">
        <span className="font-semibold text-foreground">{tr('Equitable coverage')}</span>
        <span className="text-muted-foreground">
          {' · '}{tr('Updated')} {label}
          {row.refreshing ? ` · ${tr('a new analysis is running')}` : ''}
        </span>
      </div>
      <button
        type="button"
        onClick={() => navigate('/report', { state: { runTicker: row.ticker } })}
        className="inline-flex items-center gap-1.5 h-9 px-3.5 rounded-full border border-border text-[13px] font-medium text-foreground hover:bg-muted active:bg-muted transition-colors shrink-0"
        title={tr('Runs a new analysis now; uses credits like any analysis')}
      >
        <RefreshCw size={14} />
        {tr('Run a fresh analysis')}
      </button>
    </div>
  );
}
