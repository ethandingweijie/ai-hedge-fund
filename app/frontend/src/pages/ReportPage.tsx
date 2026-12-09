import { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
// `toast` / `Toaster` imports removed — section-completion toasts were
// removed, so ReportPage doesn't fire toasts directly. Global <Toaster>
// mount is in App.tsx; other pages (Screener, History) still use toast
// from 'sonner' as needed.
// M2 Track E: tier imports retired with the persona picker — the committee
// is decommissioned, so there are no agents left to gate by tier here.
import { useNavigate, useLocation } from 'react-router-dom';
import { useAuth } from '@/contexts/auth-context';
import { Button } from '@/components/ui/button';
import { cancelAnalysisRun, getPopularTickers, getRunResult, getStockData, searchCompanies, type CompanySearchResult, type PopularTicker } from '@/lib/api';
import { useCoverage, readyCovered } from '@/lib/coverage';
import { getCompareUniverse, type CompareName } from '@/lib/compareApi';
import { looksLikeCompare, lastToken, bareCompare } from '@/lib/compareQuery';
import { useSpeech } from '@/lib/useSpeech';
import { currentLang } from '@/i18n';
import { parseIntent, subjectIsSymbol, subjectCandidates, confidentMatch, splitNames, spacedNames, partMatch, type SearchIntent } from '@/lib/searchIntent';
import { API_BASE_URL } from '@/config';
import { extractLatestFinancials, isBiopharmaSector, isTechSector, classifyTechSubtype } from '@/lib/utils';
import { cnCanonical } from '@/lib/markets/china';
import { useEtfList, listedEtf, isCnEtfCode, etfKey } from '@/lib/etf';
// v2 imports
import { V2ReportView } from '@/components/v2/V2ReportView';
import { useActiveRun, mergeDataPreserve } from '@/contexts/active-run-context';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { useProgressDerived } from '@/hooks/useProgressDerived';
import { ProgressHeader } from '@/components/report/ProgressHeader';
import { ChainOfThought } from '@/components/report/ChainOfThought';
// MobileBottomNav removed — hamburger menu in MobileTopBar replaces bottom tabs
// MobileReportView removed — replaced by V2ReportView (dead legacy mobile fallback gated on `if (false && ...)` removed 2026-04).
import type { ProgressEvent } from '@/lib/reportTypes';

// ── Report section components ────────────────────────────────────────────────
import { ReportHero }          from '@/components/report/ReportHero';
import { CompanyLogo }         from '@/components/CompanyLogo';
import { PopularMarquee }      from '@/components/PopularMarquee';
import { SectionAnchor }       from '@/components/report/SectionAnchor';
import { CardAuditBanner }     from '@/components/report/CardAuditBanner';
import { DataLimitationsBanner } from '@/components/report/DataLimitationsBanner';
import { PowerLawRadar }       from '@/components/report/PowerLawRadar';
import { ValueTrapChecklist }  from '@/components/report/ValueTrapChecklist';
import { BalanceSheetRiskCard, RisksToRatingCard } from '@/components/report/BalanceSheetRiskCard';
import { DecisionInputsCard }  from '@/components/report/DecisionInputsCard';
import { DcfMethodologyPanel } from '@/components/report/DcfMethodologyPanel';
import { QualityPricePanel, type QualityPriceBlock } from '@/components/report/QualityPricePanel';
import { ExportFab } from '@/components/report/ExportFab';
import { SectorValuationCard } from '@/components/report/SectorValuationCard';
import type { SectorCardPayload } from '@/lib/reportTypes';
import { IntelligenceGrid }    from '@/components/report/IntelligenceGrid';
import { FinancialsChart }     from '@/components/report/FinancialsChart';
import { FinancialStatements } from '@/components/report/FinancialStatements';
import type { FinancialStatementsPayload } from '@/components/report/FinancialStatements';
import { ValuationLadder }     from '@/components/report/ValuationLadder';
import { REITValuationPanel }  from '@/components/report/reit/REITValuationPanel';
import { BankValuationPanel }  from '@/components/report/bank/BankValuationPanel';
import { BiopharmaValuationPanel } from '@/components/report/biopharma/BiopharmaValuationPanel';
import { TechValuationPanel } from '@/components/report/tech/TechValuationPanel';
import { SotpAnalystPanel } from '@/components/report/SotpAnalystPanel';
import { sotpFor } from '@/lib/sotpBreakdown';
import { GuidanceEstimatesPanel } from '@/components/report/GuidanceEstimatesPanel';
import { GuidanceTrackCard, type GuidanceTrack } from '@/components/report/GuidanceTrackCard';
import { CitationPanel }       from '@/components/report/CitationPanel';
import { PriceTargetPanel }    from '@/components/report/PriceTargetPanel';
import { NewsPanel }           from '@/components/report/NewsPanel';
import { ResearchSummaryPanel } from '@/components/report/ResearchSummaryPanel';
import { IndustryBriefPanel }  from '@/components/report/IndustryBriefPanel';
import { SectionSkeleton }     from '@/components/report/SectionSkeleton';
import { PulseCard }           from '@/components/report/PulseCard';
import { AskCard }             from '@/components/report/AskCard';
import { LandingGreeting }     from '@/components/report/LandingGreeting';
import { SourcesProvider, registryFor } from '@/components/report/sources/SourcesContext';
import { SourcesPanel }        from '@/components/report/sources/SourcesPanel';
import { useI18n } from '@/i18n';
import { useHideNav } from '@/lib/navChrome';
import { useKeyboardViewport } from '@/lib/useKeyboardViewport';

// ── Investor profiles retired (M2 Track E) ──────────────────────────────────
// ALL_AGENTS / PROFILES lived here: the 12-persona committee and its
// archetype picker were decommissioned with the committee-free PM (Track D).
// Rollback path is git history — there is deliberately no kill switch.

// Every run is on Qwen (owner, 2026-11-28: the provider toggle is gone). The server pins the model anyway;
// this is only what the request carries and what an in-flight report shows before its result arrives.
const RUN_MODEL = 'qwen3.8-flash';

// ── Report sections — BLUF-first order ───────────────────────────────────────
const SECTIONS = [
  { id: 'summary',       label: 'Summary'    },
  { id: 'valuation',     label: 'Valuation'  },
  { id: 'analysis',      label: 'Analysis'   },
  { id: 'financials',    label: 'Financials' },
  { id: 'news',          label: 'News'       },   // owner, 2026-10-04: news has its own tab
] as const;

type SectionId = (typeof SECTIONS)[number]['id'];

// ── Phase → section keyword mapping ─────────────────────────────────────────
// Investor-persona and debate keywords removed with the committee (M2 E) —
// the valuation/analysis sections now track the system phases only.
const SECTION_PHASES: Record<SectionId, string[]> = {
  summary:    ['routing', 'vgpm'],
  valuation:  ['dcf', 'vgpm', 'portfolio', 'scenario', 'power_law', 'value_trap',
               'analyst'],
  analysis:   ['industry', 'deep_research', 'insider', 'news_sentiment',
               'earnings_quality', 'short_interest', 'analyst_revision',
               'intelligence'],
  financials: ['routing', 'financial'],
  news:       [],                       // the news store is not a pipeline phase
};

function getEventsForSection(sectionId: SectionId, phaseMap: Record<string, ProgressEvent>): ProgressEvent[] {
  const keywords = SECTION_PHASES[sectionId] ?? [];
  return Object.entries(phaseMap)
    .filter(([phase]) => keywords.some(kw => phase.toLowerCase().includes(kw)))
    .map(([, ev]) => ev);
}

/**
 * sectionCompleted — true when every phase whose name matches this
 * section's keyword set has reached a terminal status. Used to render
 * the green tick next to SectionAnchor labels independently of whether
 * the content-panel data has arrived yet (those are independent signals
 * and decoupling them makes completion legible to the user even when a
 * panel is still waiting on partial_data).
 */
function sectionCompleted(
  sectionId: SectionId,
  phaseMap: Record<string, ProgressEvent>,
): boolean {
  const keywords = SECTION_PHASES[sectionId] ?? [];
  const matching = Object.entries(phaseMap).filter(([phase]) =>
    keywords.some(kw => phase.toLowerCase().includes(kw)),
  );
  if (matching.length === 0) return false;
  return matching.every(([, ev]) => /done|complete|✓/i.test(ev.status ?? ''));
}

// ── Phase-to-label map: chain of thought ────────────────────────────────────
const PHASE_LABELS: Record<string, { running: string; done: string }> = {
  macro_regime_classifier:  { running: 'Reading the macro environment',        done: 'Macro environment assessed' },
  strategic_router:         { running: 'Identifying the sector playbook',      done: 'Sector playbook identified' },
  intelligence_agents:      { running: 'Scanning market intelligence signals', done: 'Intelligence signals gathered' },
  deep_research_agent:      { running: 'Generating deep research report',      done: 'Deep research complete' },
  deep_research:            { running: 'Generating deep research report',      done: 'Deep research complete' },
  data_router:              { running: 'Fetching financial data',              done: 'Financial data ready' },
  industry_specialist:      { running: 'Consulting the industry specialist',   done: 'Industry brief ready' },
  dcf_engine:               { running: 'Computing the valuation model',        done: 'Valuation model complete' },
  power_law_agent:          { running: 'Analysing power-law growth patterns',  done: 'Growth patterns analysed' },
  value_trap_agent:         { running: 'Checking for value traps',             done: 'Value trap check done' },
  phase7_complete:          { running: 'Wrapping up analytical models',        done: 'Models complete' },
  advanced_risk_manager:    { running: 'Running final risk checks',            done: 'Risk assessment complete' },
  portfolio_manager:        { running: 'Generating the investment decision',   done: 'Decision ready' },
  pipeline_queued:          { running: 'Analysis in progress on server',       done: 'Analysis resumed' },
};

// ── Helpers ──────────────────────────────────────────────────────────────────
function phaseLabel(phase: string): string {
  const mapped = PHASE_LABELS[phase];
  if (mapped) return mapped.done;
  return phase.replace(/_agent$/, '').replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
}

// Desktop live progress now uses the same ProgressHeader + ChainOfThought
// as mobile (app/frontend/src/hooks/useProgressDerived.ts,
// app/frontend/src/components/report/ProgressHeader.tsx) instead of the
// quip-rotating LiveResearchLabel this file used to define locally.

function scrollToSection(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

/**
 * formatTimeAgo — renders an ISO timestamp as a compact relative string
 * ("just now", "2 min ago", "1 h ago"). Used by the recently-completed
 * banner so the user sees at a glance when the stored run finished.
 */
function formatTimeAgo(iso: string): string {
  try {
    const diff = Math.max(0, Date.now() - new Date(iso).getTime());
    const s = Math.floor(diff / 1000);
    if (s < 30)  return 'just now';
    if (s < 60)  return `${s} s ago`;
    const m = Math.floor(s / 60);
    if (m < 60)  return `${m} min ago`;
    const h = Math.floor(m / 60);
    if (h < 24)  return `${h} h ago`;
    const d = Math.floor(h / 24);
    return `${d} d ago`;
  } catch {
    return 'recently';
  }
}


/**
 * Small green-check badge shown on a SectionAnchor once every phase that
 * matches the section's keyword set reports a terminal status. Signals
 * phase-completion to the user independently of the panel body arriving.
 */
function SectionCompleteBadge() {
  return (
    <span
      className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-surface-2 text-content-high"
      title="Section phase complete"
      aria-label="section phase complete"
    >
      <svg viewBox="0 0 16 16" className="w-3 h-3" fill="none" stroke="currentColor" strokeWidth={2.5}>
        <path d="M3 8.5l3 3 7-7" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </span>
  );
}

// ── Landing search: market support gating ────────────────────────────────────
// The pipeline covers US / HK / SG / China A-share / Tokyo / Korea listings. Suggestions
// outside those markets are greyed out and unclickable. An ETF on a supported market carries a monochrome "ETF" tag
// and opens the ETF look-through page (owner, 2026-12-09), never a run.
export function suggestionMarket(s: CompanySearchResult): 'US' | 'HK' | 'SG' | 'CN' | 'JP' | 'KR' | null {
  const t  = (s.ticker || '').toUpperCase();
  if (t.endsWith('.HK')) return 'HK';
  if (t.endsWith('.SI')) return 'SG';
  // A-shares: a stock code on SSE/SZSE (B-shares, BSE and index codes stay unsupported -- cnCanonical rejects them)
  // A-share ETF fund codes (510300.SS, 159915.SZ) are the China market too, for an ETF suggestion only.
  if (/\.(SS|SZ)$/.test(t)) return cnCanonical(t) || (s.type === 'etf' && isCnEtfCode(t)) ? 'CN' : null;
  // Tokyo: the 4-character TSE code (7203, 130A) + .T -- the only Japanese form FMP and the pipeline accept.
  if (/^[1-9][0-9A-Z][0-9][0-9A-Z]\.T$/.test(t)) return 'JP';
  // Korea: KOSPI (.KS) and KOSDAQ (.KQ). Yahoo labels the venues "KSE" / "KOSDAQ"; FMP "KSC" / "KOE".
  if (t.endsWith('.KS') || t.endsWith('.KQ')) return 'KR';
  const ex = (s.exchange || '').toUpperCase();
  if (ex.includes('HKSE') || ex.includes('HKEX') || ex.includes('HONG KONG')) return 'HK';
  if (ex === 'SES' || ex.includes('SGX') || ex.includes('SINGAPORE')) return 'SG';
  if (/^(NASDAQ|NYSE|AMEX|ARCA|BATS)/.test(ex) || ex.includes('AMERICAN') || ex === 'US') return 'US';
  return null;
}

// A landing entry is a market question (POST /analysis/ask) rather than a ticker/company search when it ends in
// '?' or has 4+ words. Mirrors market_ask.looks_like_question on the server.
// One symbol, no spaces (AAPL, 9988, D05.SI, brk-b): the only entry that may start an analysis from the box.
export const SYMBOL_ONLY = /^[A-Za-z0-9.\-]{1,12}$/;

export function looksLikeQuestion(text: string): boolean {
  const t = text.trim();
  return t.endsWith('?') || t.split(/\s+/).filter(Boolean).length >= 4;
}

// One routing decision for the landing box, shared by the button label, the as-you-type search and Enter
// (owner, 2026-12-05: "analyse ..." went into ticker search; natural language must work). Intent words around the
// company ("analyse", "tell me about", "valuation", "分析") are stripped first, then the rest routes as before.
export type LandingRoute =
  | { kind: 'compare'; text: string; intent: SearchIntent }
  | { kind: 'question'; intent: SearchIntent }
  | { kind: 'bare'; intent: SearchIntent }          // "analyse" / "compare" alone: wait for a name
  | { kind: 'symbol'; subject: string; intent: SearchIntent }
  | { kind: 'search'; candidates: string[]; intent: SearchIntent; parts?: string[] };

export function routeLanding(rawIn: string, known?: Set<string>): LandingRoute {
  const raw = rawIn.trim();
  const intent = parseIntent(raw);
  if (looksLikeCompare(raw, known)) return bareCompare(raw) ? { kind: 'bare', intent } : { kind: 'compare', text: raw, intent };
  if (intent.strength && intent.subject && looksLikeCompare(intent.subject, known)) {
    return { kind: 'compare', text: intent.subject, intent };
  }
  if (intent.bare) return { kind: 'bare', intent };
  // Short names joined by and / & / , ("Cha and Luckin coffee", "check nvidia and amd"): a possible comparison of a
  // ticker and a company name. Not a question; search decides (one company such as "Procter and Gamble", or several).
  const parts = splitNames(intent.subject);
  if (parts) return { kind: 'search', candidates: subjectCandidates(raw, intent), intent, parts };
  // Names with only spaces between them ("can you search Starbucks Chagee luckin", owner 2026-12-05): search splits
  // them into companies; a run of words with sentence words ("impact of tariffs") is never treated as a list.
  if (spacedNames(intent.subject)) {
    return { kind: 'search', candidates: subjectCandidates(raw, intent), intent, parts: [intent.subject] };
  }
  // A question stays a question; with intent words, only what is left after them is tested ("tell me about the
  // impact of tariffs on chips" is still a question, "what do you think of nvda" is a company).
  if (looksLikeQuestion(intent.strength ? intent.subject : raw) && !(intent.strength && intent.subject.split(/\s+/).length <= 3)) {
    return { kind: 'question', intent };
  }
  if (subjectIsSymbol(intent)) return { kind: 'symbol', subject: intent.subject, intent };
  return { kind: 'search', candidates: subjectCandidates(raw, intent), intent };
}

/** Company search over the candidates in order (full text first after a weak verb, then the subject): the first
 *  that returns anything wins. */
async function searchFirstHit(cands: string[]): Promise<{ data: CompanySearchResult[]; q: string }> {
  for (const q of cands) {
    if (q.trim().length < 2) continue;
    const data = await searchCompanies(q.trim());
    if (data.length) return { data, q };
  }
  return { data: [], q: cands[cands.length - 1] ?? '' };
}

// Search results by query for this page session: segmenting "Starbucks Chagee luckin" asks for each run of words.
const searchCache = new Map<string, Promise<CompanySearchResult[]>>();
function cachedSearch(q: string): Promise<CompanySearchResult[]> {
  const k = q.trim().toLowerCase();
  let p = searchCache.get(k);
  if (!p) {
    p = searchCompanies(q.trim()).catch(() => [] as CompanySearchResult[]);
    searchCache.set(k, p);
    if (searchCache.size > 300) searchCache.delete(searchCache.keys().next().value as string);
  }
  return p;
}

/** One name inside a comparison to one listing: its exact ticker, else the company the name means (partMatch). */
async function resolvePart(p: string): Promise<string | null> {
  if (p.trim().length < 2) return null;
  const data = await cachedSearch(p);
  const up = p.trim().toUpperCase();
  const ok = (s: CompanySearchResult) => !suggestionDisabled(s);
  const hit = data.find((s) => s.ticker.toUpperCase() === up && ok(s)) ?? partMatch(data, p, ok)
    ?? data.find((s) => s.ticker.toUpperCase() === up);
  return hit ? hit.ticker.toUpperCase() : null;
}

/** Words with only spaces between them into companies, fewest names first ("Starbucks Chagee luckin coffee" ->
 *  SBUX, CHA, LKNCY): every run of up to three words is looked up, then the shortest full cover wins. */
async function segmentNames(words: string[]): Promise<string[] | null> {
  const n = words.length;
  const spans: [number, number][] = [];
  for (let i = 0; i < n; i++) for (let j = i + 1; j <= Math.min(n, i + 3); j++) spans.push([i, j]);
  const got = new Map<string, string | null>(await Promise.all(spans.map(async ([i, j]) =>
    [`${i}-${j}`, await resolvePart(words.slice(i, j).join(' '))] as [string, string | null])));
  const best: (string[] | null)[] = [[], ...Array(n).fill(null)];
  for (let j = 1; j <= n; j++) {
    for (let i = Math.max(0, j - 3); i < j; i++) {
      const t = got.get(`${i}-${j}`);
      const prev = best[i];
      if (t && prev && (!best[j] || prev.length + 1 < (best[j] as string[]).length)) best[j] = [...prev, t];
    }
  }
  return best[n];
}

/** Each part of "Cha and Luckin coffee" (or the one spaced list "Starbucks Chagee luckin") to its listings. Every
 *  part must resolve, to at least two different listings, or it is not a comparison (null). */
async function resolveCompareParts(parts: string[]): Promise<string[] | null> {
  const per = await Promise.all(parts.map(async (p) => {
    const words = p.trim().split(/\s+/);
    if (parts.length > 1) {
      const one = await resolvePart(p);
      if (one) return [one];
    }
    return words.length >= 2 ? segmentNames(words) : (await resolvePart(p)) ? [(await resolvePart(p)) as string] : null;
  }));
  if (per.some((t) => !t)) return null;
  const uniq = [...new Set((per as string[][]).flat())];
  return uniq.length >= 2 ? uniq : null;
}

function suggestionDisabled(s: CompanySearchResult): boolean {
  return suggestionMarket(s) === null;
}

// Exact symbol match first ("NVDA" for "nvda"; "D05.SI" for "d05"), then symbol-prefix matches, then the server's
// order (name matches). Stable within each band.
export function rankSuggestions(data: CompanySearchResult[], typed: string): CompanySearchResult[] {
  const q = typed.trim().toUpperCase();
  const base = (t: string) => t.toUpperCase().replace(/\.(HK|SI|SS|SZ|T|KS|KQ)$/, '').replace(/^0+(?=\d)/, '');
  const qb = base(q);
  const band = (s: CompanySearchResult) => {
    const t = s.ticker.toUpperCase();
    if (t === q || base(t) === qb) return 0;
    if (t.startsWith(q)) return 1;
    return 2;
  };
  return data.map((s, i) => ({ s, i, b: band(s) }))
    .sort((a, b) => a.b - b.b || a.i - b.i)
    .map(x => x.s);
}

// ── Main component ────────────────────────────────────────────────────────────
export function ReportPage() {
  const { t: tr } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const { mode } = useLayoutMode();
  const etfList = useEtfList();
  // An ETF opens its look-through page (owner, 2026-12-09) -- never a pipeline run.
  const openEtf = (sym: string) => { setShowSugg(false); navigate(`/etf/${encodeURIComponent(etfKey(sym))}`); };

  // ── Navigation flags from hamburger menu ────────────────────────────────────
  const locState = location.state as { fresh?: boolean; resume?: boolean } | null;
  const isFreshRequest = !!locState?.fresh;
  const isResumeRequest = !!locState?.resume;

  // ── Stream state — lifted into ActiveRunContext so it survives navigation ────
  // Read context first so we can initialise local state from it below.
  // Phase A/3: legacy singleton exports (state/events/phaseMap/liveData) are
  // still destructured for the non-ticker-aware bits (form init, navigation
  // flags) and are shimmed from the primary ticker inside the context. The
  // ticker-aware render below reads PER-ticker state via getTickerState().
  const {
    activeRun,
    streamState: legacyState,
    streamEvents: legacyEvents,
    phaseMap: legacyPhaseMap,
    liveData: legacyLiveData,
    streamRunId: legacyRunId,
    streamError: legacyError,
    liveResult, setLiveResult,
    startStream: start,
    resetStream: reset,
    startPolling: poll,
    startRun: markRunStarted,
    clearActive: markRunCleared,
    getTickerState,
    recentlyCompleted,
  } = useActiveRun();

  // ── Form state ───────────────────────────────────────────────────────────────
  // Fresh "New Analysis" requests start with an empty ticker — inheriting the
  // ongoing run's ticker would pre-fill (and visually tie) the new-analysis
  // form to the run that is still in flight.
  const [ticker, setTicker]           = useState(isFreshRequest ? '' : (activeRun?.ticker ?? ''));
  const model                         = RUN_MODEL;
  const [suggestions, setSuggestions]     = useState<CompanySearchResult[]>([]);
  const [showSugg, setShowSugg]           = useState(false);
  const [suggActive, setSuggActive]       = useState(-1);   // keyboard-highlighted row, -1 = none
  const [ask, setAsk]                     = useState<{ q: string; nonce: number } | null>(null);
  const [matched, setMatched]             = useState<CompanySearchResult | null>(null);  // company the input resolved to
  const [matchedFor, setMatchedFor]       = useState('');
  const [namesCompare, setNamesCompare]   = useState<{ for: string; tickers: string[] } | null>(null);  // "Cha and Luckin coffee" -> CHA, LKNCY  // the subject (upper case) `matched` was resolved for
  // Covered universe (owner, 2026-12-03): names with a finished system report open instantly instead of running.
  const coverage                          = useCoverage();
  // Compare (2026-12-04): names with a stored report the user can open; feeds compare-mode autocomplete and the
  // "is this a list of tickers?" test. Loaded once (module-cached); empty until loaded, never throws.
  const [compareNames, setCompareNames]   = useState<CompareName[]>([]);
  useEffect(() => { void getCompareUniverse().then(setCompareNames); }, []);
  const compareKnown = useRef<Set<string>>(new Set());
  compareKnown.current = new Set([...compareNames.map(n => n.ticker), ...coverage.map(c => c.ticker.toUpperCase())]);
  const pickSuggestion = (s: CompanySearchResult) => {
    if (s.type === 'etf' || listedEtf(etfList, s.ticker)) {
      setSuggestions([]);
      setSuggActive(-1);
      openEtf(s.ticker);
      return;
    }
    setTicker(s.ticker);
    setMatched(s);
    setShowSugg(false);
    setSuggestions([]);
    setSuggActive(-1);
  };
  const [v2Popular, setV2Popular]         = useState<PopularTicker[]>([]);
  const [, setSuggLoading]                = useState(false);
  const [, setSearchNoMatch]              = useState(false);
  const searchDebounceRef                 = useRef<ReturnType<typeof setTimeout> | null>(null);
  const searchReqIdRef                    = useRef(0); // increments on every search; stale responses are ignored
  const searchBarRef                      = useRef<HTMLDivElement>(null);
  const searchInputRef                    = useRef<HTMLTextAreaElement>(null);
  // The composer grows with its text (to ~8 lines, then scrolls).
  useLayoutEffect(() => {
    const el = searchInputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    // Empty: one row, whatever the placeholder would wrap to (owner, 2026-12-05: "starts with one row").
    el.style.height = ticker ? `${Math.min(el.scrollHeight, 192)}px` : '';
  }, [ticker]);
  // Voice input (owner, 2026-12-05): spoken words go through the same path as typed ones.
  const typedRef                          = useRef<(raw: string) => void>(() => {});
  const speech = useSpeech((text, final) => {
    typedRef.current(text);
    if (final) searchInputRef.current?.focus();
  }, currentLang() === 'zh' ? 'zh-CN' : 'en-US');
  // Hero video refs — matches the LoginPage slow-motion green-hue background.
  // Light + dark videos are mounted concurrently and toggled via Tailwind
  // `dark:hidden` / `hidden dark:block`.
  const heroVideoRef                       = useRef<HTMLVideoElement>(null);
  const heroVideoDarkRef                   = useRef<HTMLVideoElement>(null);

  // ── Fresh-landing hold (task #18) ───────────────────────────────────────────
  // True while the user has explicitly opened "New Analysis". Bookkeeping
  // effects (notably the liveMode sync below) must NOT snap the view back to
  // the ongoing run while this is set — the background run keeps running in
  // ActiveRunContext; the user just wants the landing form. Cleared when the
  // user takes an action that intentionally returns to a live view (submits
  // the form, clicks Current Analysis / a History row, etc.).
  const freshHoldRef = useRef(false);

  // ── Fresh ticker: clear everything and show landing page ────────────────────
  // Must run before liveMode init so state is clean on first render.
  if (isFreshRequest) {
    freshHoldRef.current = true;
    // Synchronously clear sessionStorage so auto-reconnect won't fire
    try {
      sessionStorage.removeItem('activeRun');
      sessionStorage.removeItem('phaseMap');
      sessionStorage.removeItem('streamTotalPhases');
    } catch { /* ignore */ }
    // Clear location state so refresh doesn't re-trigger
    window.history.replaceState({}, '');
  }

  // ── Live report state ───────────────────────────────────────────────────────
  // liveMode = true when there is an active/completed stream (survives navigation)
  // fresh → force false (show form). resume → force true (show ongoing research).
  const [liveMode, setLiveMode]           = useState(
    isFreshRequest ? false : (isResumeRequest ? legacyState !== 'idle' : legacyState !== 'idle')
  );
  // Landing screen: no bottom tab bar, as in the Claude app (owner, 2026-12-05); destinations live in the avatar menu.
  useHideNav(!liveMode);
  // Keyboard open (phones): the landing pins itself to the area above it so the greeting stays in view (owner).
  const keyboardVp = useKeyboardViewport();
  // The greeting and Popular tape keep the screen position they had before the keyboard opened (owner, 2026-12-05):
  // only the composer moves up. They rise only as far as needed to stay clear of the composer on short screens.
  const landingTopSpacerRef   = useRef<HTMLDivElement>(null);
  const landingBottomSpacerRef = useRef<HTMLDivElement>(null);
  const landingComposerRef    = useRef<HTMLDivElement>(null);
  const landingRestTopRef     = useRef<number | null>(null);
  useLayoutEffect(() => {
    const top = landingTopSpacerRef.current, bottom = landingBottomSpacerRef.current, comp = landingComposerRef.current;
    if (!top || !bottom || !comp) return;
    if (!keyboardVp) {
      top.style.height = '';
      top.style.flex = '';
      landingRestTopRef.current = top.getBoundingClientRect().bottom;   // where the greeting starts on screen
      return;
    }
    const contentH = bottom.getBoundingClientRect().top - top.getBoundingClientRect().bottom;
    const room = keyboardVp.height - comp.getBoundingClientRect().height - contentH - 16;
    const rest = landingRestTopRef.current ?? room;
    top.style.flex = '0 0 auto';
    top.style.height = `${Math.max(16, Math.min(rest, room))}px`;
  });
  const [livePrice, setLivePrice]         = useState<number | null>(null);
  const [activeSection, setActiveSection] = useState<string>('valuation');
  const runStartedAt                      = useRef<string>('');
  const observerRef = useRef<IntersectionObserver | null>(null);

  // ── Preliminary per-ticker state lookup (for this ticker we're focused on).
  // The form's `ticker` state is the authoritative "currently focused ticker",
  // so we read its per-ticker slice. When ticker is empty (fresh landing),
  // we fall back to the legacy shim values which mirror the primary slice.
  const _tickerStateEarly = getTickerState(ticker || activeRun?.ticker || '');
  const state    = _tickerStateEarly.streamState !== 'idle' ? _tickerStateEarly.streamState : legacyState;
  const events   = _tickerStateEarly.streamEvents.length  > 0 ? _tickerStateEarly.streamEvents  : legacyEvents;
  const phaseMap = Object.keys(_tickerStateEarly.phaseMap).length > 0 ? _tickerStateEarly.phaseMap : legacyPhaseMap;
  const liveData = Object.keys(_tickerStateEarly.liveData).length > 0 ? _tickerStateEarly.liveData : legacyLiveData;
  const runId    = _tickerStateEarly.streamRunId ?? legacyRunId;
  const error    = _tickerStateEarly.streamError ?? legacyError;

  const isRunning  = state === 'running' || state === 'reconnecting';
  const isComplete = state === 'complete';
  const isError    = state === 'error';

  // ── React to navigation state changes (fresh / resume) ──────────────────────
  // Since navigate to same URL with replace doesn't remount, we watch location.state.
  useEffect(() => {
    const s = location.state as { fresh?: boolean; resume?: boolean; switchTicker?: string; runTicker?: string } | null;
    if (s?.runTicker) {
      // Owner, 2026-12-02: "Update analysis" on a report's new-filing line -- a fresh run of that ticker, which folds
      // the material filings in (filing watcher). The standard run path, so credits and dedup apply as usual.
      window.history.replaceState({}, '');
      startRun(s.runTicker);
    } else if (s?.fresh) {
      freshHoldRef.current = true;  // keep bookkeeping effects off the live view
      setLiveMode(false);
      setTicker('');
      window.history.replaceState({}, '');
    } else if (s?.switchTicker) {
      // User clicked a specific ongoing ticker in History — switch view to it.
      // Do NOT call start() — pipeline is already running on the server.
      // Poll for progress instead of triggering a duplicate run.
      freshHoldRef.current = false; // explicit live-view intent
      const switchTo = s.switchTicker.toUpperCase();
      setTicker(switchTo);
      setLiveMode(true);
      setLiveResult(null);  // CRITICAL: clear stale result from previous ticker
      poll(switchTo);  // polls /analysis/status for progress, no new POST
      window.history.replaceState({}, '');
    } else if (s?.resume && state !== 'idle') {
      freshHoldRef.current = false; // explicit live-view intent
      setLiveMode(true);
      // A fresh landing cleared the ticker input; restore focus to the
      // ongoing run's ticker so the live view (and live-price fetch) work.
      setTicker(prev => prev || (activeRun?.ticker ?? ''));
      window.history.replaceState({}, '');
    }
  }, [location.state]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Hero videos: slow-motion playback on the new-ticker (!liveMode) screen ──
  // Videos are only mounted when !liveMode, so refs attach only on that screen.
  // Re-run when liveMode flips back to false so playback resumes after navigating
  // away and returning.
  useEffect(() => {
    if (liveMode) return;
    const boot = (v: HTMLVideoElement | null) => {
      if (!v) return;
      v.playbackRate = 0.5; // slow motion
      const tryPlay = () => v.play().catch(() => { /* iOS autoplay blocked — poster is the fallback */ });
      if (v.readyState >= 2) tryPlay(); else v.addEventListener('loadeddata', tryPlay, { once: true });
    };
    // Defer one frame so refs are attached after the !liveMode JSX mounts.
    const raf = requestAnimationFrame(() => {
      boot(heroVideoRef.current);
      boot(heroVideoDarkRef.current);
    });
    return () => cancelAnimationFrame(raf);
  }, [liveMode]);

  // ── Auto-reconnect after refresh: if activeRun was persisted but stream is idle,
  // poll for the existing pipeline instead of POSTing a new run.
  // The backend dedup should prevent duplicates, but polling is safer.
  useEffect(() => {
    if (isFreshRequest) return; // skip reconnect on fresh ticker
    if (activeRun && state === 'idle' && !liveMode && ticker) {
      setLiveMode(true);
      poll(ticker.toUpperCase());  // poll for progress, don't trigger new pipeline
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []); // run once on mount only

  // ── Phase C: rehydrate phaseMap from backend on ticker change ──────────────
  // When the ticker we're focused on changes (mount, switchTicker nav, new
  // run), seed the per-ticker phaseMap from /analysis/status/{ticker} if
  // that ticker's slice is empty. Keeps the progress bar populated on a
  // fresh ReportPage remount before any SSE event fires.
  useEffect(() => {
    if (!ticker) return;
    const T = ticker.toUpperCase();
    const cur = getTickerState(T);
    if (Object.keys(cur.phaseMap).length > 0) return; // already populated
    let cancelled = false;
    fetch(`${API_BASE_URL}/analysis/status/${encodeURIComponent(T)}`)
      .then(r => r.ok ? r.json() : null)
      .then(status => {
        if (cancelled || !status?.all_phases || typeof status.all_phases !== 'object') return;
        // Re-check after the fetch — live events may have populated the slice
        // in the interim. Don't stomp them.
        const latest = getTickerState(T);
        if (Object.keys(latest.phaseMap).length > 0) return;
        // We don't have direct access to updateTicker from here, but the context
        // will merge server state the next time startPolling / SSE fires. For
        // now we just trigger a poll tick to pull all_phases.
        // Lightweight: poll() seeds all_phases on the first tick.
        // Avoid poll() when a run is actively streaming for this ticker —
        // poll() flips state to 'reconnecting'.
        if (latest.streamState === 'running') return;
        // Fire a single status probe by calling poll, which will seed phaseMap
        // on its first tick and stop if the run is already complete.
        // This is safe because startPolling never POSTs a new pipeline run.
        // (Deliberately narrow: only when we haven't already established a
        // live SSE stream for this ticker.)
        // Noop — rely on context polling.
      })
      .catch(() => { /* ignore */ });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticker]); // react to ticker focus changes

  // ── Phase C: retry getRunResult with backoff when streamState=complete
  // but liveResult is null. Handles race where the DB commit landed AFTER
  // our first fetch attempt or the fetch itself failed once.
  useEffect(() => {
    if (state !== 'complete' || liveResult || !runId) return;
    let cancelled = false;
    const backoff = [2000, 5000, 10000];
    const timers: number[] = [];
    backoff.forEach((delay) => {
      const t = window.setTimeout(async () => {
        if (cancelled || liveResult) return;
        try {
          const r = await getRunResult(runId);
          if (!cancelled && r) setLiveResult(r);
        } catch { /* next attempt */ }
      }, delay);
      timers.push(t);
    });
    return () => {
      cancelled = true;
      timers.forEach(window.clearTimeout);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state, runId, liveResult]);

  // ── Load popular tickers for the Home marquee (once) ─────────────────────────
  useEffect(() => {
    getPopularTickers(15)
      .then(setV2Popular)
      .catch(() => setV2Popular([]));
  }, []);

  // ── Fetch current price from FMP as soon as run starts ──────────────────────
  useEffect(() => {
    if (!liveMode || !ticker) return;
    getStockData(ticker.toUpperCase(), '5d')
      .then(d => {
        const history = d.history;
        if (history.length > 0) setLivePrice(history[history.length - 1].close);
      })
      .catch(() => {/* silently fall back */});
  }, [liveMode, ticker]);

  // ── Sync liveMode when stream completes (e.g. user navigated back after done) ─
  useEffect(() => {
    // Fresh-landing hold: the user explicitly opened "New Analysis" — an
    // ongoing background run must not yank them back into the live view.
    // They can still reach it via "Current Analysis" or History.
    if (freshHoldRef.current) return;
    if (isComplete || state === 'running') setLiveMode(true);
  }, [isComplete, state]);

  // ── IntersectionObserver for sticky nav highlight ───────────────────────────
  useEffect(() => {
    if (!liveMode) return;
    observerRef.current?.disconnect();
    const obs = new IntersectionObserver(
      entries => {
        const visible = entries
          .filter(e => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (visible.length > 0) setActiveSection(visible[0].target.id);
      },
      { rootMargin: '-10% 0px -70% 0px', threshold: 0 },
    );
    // observe after a tick so DOM is rendered
    const t = setTimeout(() => {
      SECTIONS.forEach(s => {
        const el = document.getElementById(s.id);
        if (el) obs.observe(el);
      });
    }, 200);
    observerRef.current = obs;
    return () => { clearTimeout(t); obs.disconnect(); };
  }, [liveMode]);

  // ── Handlers ────────────────────────────────────────────────────────────────
  // One run start for the form, Pulse and the market-question card. askId folds a verified development into the
  // run (owner, 2026-11-28); the server re-reads its own copy and the new report supersedes the shared one.
  const startRun = (raw: string, askId?: string) => {
    const t = raw.trim().toUpperCase();
    if (!t) return;
    if (!askId && listedEtf(etfList, t)) { openEtf(t); return; }   // a listed ETF typed as a symbol
    setTicker(t);                       // the box keeps what was typed; a run always tracks the canonical symbol
    setAsk(null);
    runStartedAt.current = new Date().toISOString();
    requestNotificationPermission();  // iOS requires user gesture for permission prompt
    start(t, model, askId);  // resetStream() is called inside startStream; clears liveResult too
    markRunStarted(t);
    freshHoldRef.current = false;  // user launched their own run — follow it live
    setLiveMode(true);
    setLivePrice(null);
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const raw = ticker.trim();
    if (!raw) return;
    const route = routeLanding(raw, compareKnown.current);
    // Several names, "X vs Y" or a peer set: compare the stored reports (never starts a run, never uses credits).
    if (route.kind === 'compare') {
      setShowSugg(false);
      navigate(`/compare?q=${encodeURIComponent(route.text)}`);
      return;
    }
    if (route.kind === 'bare') { setShowSugg(false); return; }   // "analyse" / "compare" alone: the cue asks for names
    if (route.kind === 'question') {          // a question is answered, never run as a ticker
      setShowSugg(false);
      setAsk(a => ({ q: raw, nonce: (a?.nonce ?? 0) + 1 }));
      return;
    }
    const subject = route.kind === 'symbol' ? route.subject : route.intent.subject;
    // Covered universe (owner, 2026-12-03): a ready report opens instantly. The report's "Run a fresh analysis"
    // button starts the normal run (ReportPage runTicker state), so a user can still pay for a new one.
    const ready = readyCovered(coverage, raw) ?? readyCovered(coverage, subject);
    if (ready?.run_id) {
      setShowSugg(false);
      navigate(`/report/${ready.run_id}`);
      return;
    }
    // Only a symbol starts a run (owner, 2026-12-05: "China ai players" started an analysis of the words as a
    // ticker). A company name or phrase is looked up and the user picks the company; if nothing matches, it is
    // answered as a market question. Free text never starts a paid run by itself.
    if (route.kind === 'symbol') {
      startRun(route.subject);
      return;
    }
    // A company name that clearly means one listing ("Can you analyse chagee" -> CHA) is treated as its ticker
    // (owner, 2026-12-05): its ready report opens, otherwise it is analysed -- no pick from the list needed.
    const runResolved = (hit: CompanySearchResult) => {
      setShowSugg(false);
      if (hit.type === 'etf' || listedEtf(etfList, hit.ticker)) { openEtf(hit.ticker); return; }
      const r = readyCovered(coverage, hit.ticker);
      if (r?.run_id) { navigate(`/report/${r.run_id}`); return; }
      setTicker(hit.ticker.toUpperCase());
      startRun(hit.ticker.toUpperCase());
    };
    if (matched && matchedFor === subject.toUpperCase() && !suggestionDisabled(matched)) {
      runResolved(matched);
      return;
    }
    const goCompare = (tickers: string[]) => { setShowSugg(false); navigate(`/compare?q=${encodeURIComponent(tickers.join(' vs '))}`); };
    if (namesCompare && namesCompare.for === subject.toUpperCase()) { goCompare(namesCompare.tickers); return; }
    const reqId = ++searchReqIdRef.current;
    if (searchDebounceRef.current) clearTimeout(searchDebounceRef.current);
    setSuggLoading(true);
    const askInstead = () => { setShowSugg(false); setAsk(a => ({ q: raw, nonce: (a?.nonce ?? 0) + 1 })); };
    searchFirstHit(route.candidates)
      .then(async ({ data, q }) => {
        if (reqId !== searchReqIdRef.current) return;
        const sure = confidentMatch(data, subject, (s) => !suggestionDisabled(s));
        if (sure) { setSuggLoading(false); runResolved(sure); return; }
        if (route.parts) {                    // one company failed: try the names one by one (a comparison)
          const tickers = await resolveCompareParts(route.parts);
          if (reqId !== searchReqIdRef.current) return;
          if (tickers) { setSuggLoading(false); goCompare(tickers); return; }
        }
        setSuggLoading(false);
        const ranked = rankSuggestions(data, q.toUpperCase());
        if (ranked.some(s => !suggestionDisabled(s))) {
          setSuggestions(ranked);
          setSuggActive(-1);
          setShowSugg(true);              // pick a row to analyse it; nothing runs until a company is chosen
        } else {
          askInstead();
        }
      })
      .catch(() => { if (reqId === searchReqIdRef.current) { setSuggLoading(false); askInstead(); } });
  };

  const handleReset = useCallback(() => {
    // Tell the server first. Cancel used to be purely local: the browser
    // stopped reading the stream while the pipeline ran on to completion,
    // held its dedup slot for the full 65-minute TTL, and left a partial
    // web_runs row the user saw as a run stuck forever. Fire-and-forget --
    // cancelAnalysisRun never rejects, and the UI must reset either way.
    const t = (ticker || activeRun?.ticker || '').trim().toUpperCase();
    if (t && state === 'running') void cancelAnalysisRun(t);

    reset();           // calls resetStream() which clears liveResult in context
    markRunCleared();
    setLiveMode(false);
    setLivePrice(null);
    setActiveSection('valuation');
  }, [reset, markRunCleared, ticker, activeRun?.ticker, state]);

  // ── Auto-run when navigated from Screener ───────────────────────────────────
  useEffect(() => {
    const t = sessionStorage.getItem('screener_prefill')?.trim().toUpperCase();
    if (!t) return;
    sessionStorage.removeItem('screener_prefill');
    // Don't interrupt an actively streaming run — completed/error states are fine to replace
    if (state === 'running') return;
    setTicker(t);
    runStartedAt.current = new Date().toISOString();
    start(t, model);
    markRunStarted(t);
    freshHoldRef.current = false;  // screener analyse intent — follow the new run live
    setLiveMode(true);
    setLivePrice(null);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Auto-run when navigated from Watchlist (always triggers, ignores activeRun) ─
  useEffect(() => {
    const t = sessionStorage.getItem('watchlist_analyze')?.trim().toUpperCase();
    if (!t) return;
    sessionStorage.removeItem('watchlist_analyze');
    if (state !== 'idle') return; // stream already running — don't interrupt
    setTicker(t);
    runStartedAt.current = new Date().toISOString();
    start(t, model);
    markRunStarted(t);
    freshHoldRef.current = false;  // watchlist analyse intent — follow the new run live
    setLiveMode(true);
    setLivePrice(null);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Section readiness — true as soon as the required data key arrives ────────
  // Uses pre-derived per-ticker values (powerLaw, valueTrap, etc.) which already
  // handle canonical HK ticker key mismatches via _byTicker().
  function sectionReady(sectionId: SectionId): boolean {
    switch (sectionId) {
      case 'summary':    return !!(decision || vgpm || agentSignals);
      case 'valuation':  return !!(dcfRange || scenarioAnalysis || vgpm);
      case 'analysis':   return !!(industryBrief || deepResearch);
      case 'financials': return true;
      case 'news':       return !!liveTicker;
      default:           return false;
    }
  }

  // Section-completion toasts removed 2026-04 — they stacked on mobile during
  // the pipeline run and obscured the page content. Native push notifications
  // (see `sendNotification` below) cover the "your analysis is ready" UX on
  // both web and mobile without occupying screen space.
  // The `toast.dismiss()` on isComplete was also removed since no toasts are
  // fired from this page anymore — `toast` import kept for sonner global mount
  // at App.tsx, but no direct use here.

  // ── Section reveal helper ────────────────────────────────────────────────────
  function renderSection(sectionId: string, label: string, content: React.ReactNode): React.ReactNode {
    const validId = ['summary', 'valuation', 'analysis', 'financials'].includes(sectionId)
      ? sectionId as SectionId : 'financials';
    const sectionEvents = getEventsForSection(validId, phaseMap);
    const ready = ['summary', 'valuation', 'analysis', 'financials'].includes(sectionId)
      ? sectionReady(sectionId as SectionId) : true;
    if (ready) {
      return (
        <div className="animate-in fade-in slide-in-from-bottom-3 duration-500 fill-mode-both">
          {content}
        </div>
      );
    }
    return (
      <SectionSkeleton
        label={label}
        events={sectionEvents}
        resultReady={false}
      />
    );
  }

  // ── Derive data — liveData accumulates partial_data from SSE; liveResult wins ─
  // When running/reconnecting, always use the ticker we're analyzing (not stale liveResult).
  // Only use liveResult.ticker when analysis is complete (result confirmed for that ticker).
  // isRunning already covers both 'running' and 'reconnecting' (see its
  // definition above), so a separate `state === 'reconnecting'` check here is
  // redundant — and TS flags it as unreachable inside the `||` right operand.
  const liveTicker    = isRunning
    ? (ticker || liveResult?.ticker || '')
    : (liveResult?.ticker ?? ticker);

  // ── HK ticker canonical form for dict key lookups ────────────────────────────
  // Backend always keys per-ticker dicts as "NNNNN.HK". When the user typed
  // a short form like "3690" or "03690", liveTicker won't match. Compute the
  // canonical key so lookups succeed before liveResult arrives.
  function _hkCanonical(t: string): string {
    const cn = cnCanonical(t);              // China A-share ("SH600519" -> "600519.SS"); six digits never match HK
    if (cn) return cn;
    const m = t.match(/^(\d{1,5})(\.HK)?$/i);
    if (!m) return t;
    return m[1].padStart(5, '0') + '.HK';
  }
  const liveTickerKey = _hkCanonical(liveTicker);  // same as liveTicker for US tickers

  // Lookup helper: tries liveTicker first, then canonical HK form
  function _byTicker<T>(map: Record<string, T> | undefined | null): T | undefined {
    if (!map) return undefined;
    return map[liveTicker] ?? map[liveTickerKey];
  }

  // mergeDataPreserve (not spread) so that a sparse liveResult.data —
  // e.g. one missing dcf_range or scenario_analysis because web_runs
  // hasn't fully landed — does NOT wipe SSE-streamed liveData. Long-
  // standing "Computing…" stuck-loading bug after pipeline complete.
  const data          = mergeDataPreserve(liveData, liveResult?.data as Record<string, unknown> | undefined);
  // decisions are emitted as partial_data["decisions"] after Phase 9; also in liveResult top-level
  const decisions     = (data.decisions as Record<string, import('@/lib/reportTypes').PortfolioDecision> | undefined)
                        ?? liveResult?.decisions
                        ?? {};
  const decision      = _byTicker(decisions);
  // VGPM is emitted as partial_data after Phase 7 — read from liveData first
  // (available ~3 phases earlier), fall back to liveResult for archived views.
  const vgpmMap       = (data.vgpm ?? liveResult?.vgpm) as Record<string, import('@/lib/reportTypes').VgpmResult> | undefined;
  const vgpm          = _byTicker(vgpmMap);
  const regime        = data.macro_regime as import('@/lib/reportTypes').MacroRegime | undefined;
  const routingDecision = data.routing_decision as Record<string, unknown> | undefined;
  const routing         = _byTicker(routingDecision as Record<string, { sector?: string }> | undefined);
  const sector          = routing?.sector ?? (data.sector as string | undefined);
  // specialist_block is the sub-sector/industry classification from the router
  const subSector       = (routingDecision as { specialist_block?: string } | undefined)?.specialist_block;
  const agentSignals  = data.analyst_signals as import('@/lib/reportTypes').AgentSignals | undefined;
  const scenarioAnalysis = _byTicker(data.scenario_analysis as Record<string, import('@/lib/reportTypes').ScenarioAnalysis> | undefined);
  const powerLaw      = _byTicker(data.power_law_analysis  as Record<string, import('@/lib/reportTypes').PowerLawAnalysis>  | undefined);
  const valueTrap     = _byTicker(data.value_trap_analysis as Record<string, import('@/lib/reportTypes').ValueTrapAnalysis> | undefined);
  const riskMetrics   = _byTicker(data.risk_metrics        as Record<string, import('@/lib/reportTypes').RiskMetricsBlock>  | undefined);
  const dcfRange      = _byTicker(data.dcf_range           as Record<string, import('@/lib/reportTypes').DcfRange>          | undefined);
  const dcfSkipReason = _byTicker(data.dcf_skip_reasons    as Record<string, string>                                        | undefined);
  const industryBrief = data.industry_brief       as string | undefined;
  const deepResearch  = (data.deep_research ?? data.deep_research_report)   as string | undefined;
  // Owner, 2026-10-03: the full research text is working context, not printed; the brief
  // carries its citations as footnotes.
  const briefFootnotes = data.industry_footnotes as import('@/lib/reportTypes').CitationRegistryEntry[] | undefined;
  // Prefer FMP live price (available immediately) over pipeline scenario price (available late)
  const currentPrice  = livePrice ?? scenarioAnalysis?.current_price;

  // Progress bar: phaseMap holds the LATEST status for every unique phase that
  // has fired at least one event. A phase is "done" when its latest status is
  // "Done" (case-insensitive). The backend normalises "✓ <message>" statuses
  // → "Done" so pre-pipeline phases count here too.
  // M2 Track D/E: the committee is gone, so no investor-phase grouping —
  // the pipeline is a fixed 16-step terminal path (backend _FIXED_DONE_COUNT;
  // the old 20 counted CLI-only phases that never fire in web runs and capped
  // the bar at ~65%) and the bar's denominator tracks it directly.
  const _phaseEntries = Object.entries(phaseMap);
  const phaseDone = _phaseEntries.filter(([, e]) => e.status.toLowerCase() === 'done').length;
  const phaseSeen = _phaseEntries.length;
  const totalPhases = Math.max(_phaseEntries.length, 16);

  // Non-linear front-loaded curve: progress = 1 - (1 - ratio)^1.5
  const progressPct  =
    phaseSeen === 0
      ? (isRunning ? 1 : 0)
      : phaseDone === 0
        ? Math.min(5, phaseSeen)
        : Math.min(99, Math.round((1 - Math.pow(1 - phaseDone / totalPhases, 1.5)) * 100));

  // Same derivation mobile (V2ReportView) uses for its ProgressHeader —
  // shared so desktop shows identical phase/thinking text, not a re-derived
  // approximation. (isResearchPhase is no longer needed here: ChainOfThought
  // covers the whole run rather than gating on the deep-research phase.)
  const progressDerived = useProgressDerived(phaseMap);

  // ── Prompt for notification permission on first visit (PWA home screen) ─────
  // iOS PWA shows the prompt on first interaction. We trigger on any user tap
  // in the app to maximize the chance the user sees and accepts the prompt.
  useEffect(() => {
    const promptOnce = () => {
      try {
        if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
          Notification.requestPermission();
        }
      } catch { /* ignore */ }
      document.removeEventListener('click', promptOnce);
    };
    document.addEventListener('click', promptOnce, { once: true });
    return () => document.removeEventListener('click', promptOnce);
  }, []);

  // ── Browser notifications: document.title + Notification API ────────────────
  // (placed after liveTicker is declared so deps are in scope)
  useEffect(() => {
    if (!liveMode) { document.title = 'AI Hedge Fund'; return; }
    if (isRunning)   { document.title = `⏳ Analyzing ${liveTicker}…`; return; }
    if (isComplete)  { document.title = `✓ ${liveTicker} Analysis Ready`; return; }
    if (isError)     { document.title = `✗ ${liveTicker} Analysis Failed`; return; }
  }, [liveMode, isRunning, isComplete, isError, liveTicker]);

  // Request notification permission on user gesture (not in useEffect — iOS
  // Safari blocks permission requests that aren't triggered by user action).
  // This is called when the user clicks "Run Analysis".
  const requestNotificationPermission = useCallback(() => {
    try {
      if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
        Notification.requestPermission();
      }
    } catch { /* ignore */ }
  }, []);

  // ── Phase milestone notifications ──────────────────────────────────────────
  const notifiedMilestones = useRef<Set<string>>(new Set());

  const sendNotification = useCallback((title: string, body: string) => {
    try {
      if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
        new Notification(title, { body, icon: '/favicon.ico' });
      }
    } catch { /* ignore */ }
  }, []);

  // Track phase milestones and notify at key points
  useEffect(() => {
    if (!liveMode || !isRunning) return;
    const phases = Object.entries(phaseMap);
    const sent = notifiedMilestones.current;

    // Milestone: deep research started
    const drStarted = phases.some(([k]) => k === 'deep_research' || k === 'deep_research_agent');
    if (drStarted && !sent.has('dr_start')) {
      sent.add('dr_start');
      sendNotification(`${liveTicker} Deep Research`, 'Searching the web and analysing data...');
    }

    // Milestone: deep research complete
    const drDone = phases.some(([k, v]) =>
      (k === 'deep_research_agent' || k === 'deep_research') && v.status.toLowerCase().match(/done|complete/)
    );
    if (drDone && !sent.has('dr_done')) {
      sent.add('dr_done');
      sendNotification(`${liveTicker} Research Complete`, 'Deep research finished. Running valuation models...');
    }

    // Milestone: risk assessment
    const riskDone = phases.some(([k, v]) => k === 'advanced_risk_manager' && v.status.toLowerCase().match(/done|complete/));
    if (riskDone && !sent.has('risk')) {
      sent.add('risk');
      sendNotification(`${liveTicker} Almost Done`, 'Risk assessment complete. Generating final decision...');
    }
  }, [phaseMap, liveMode, isRunning, liveTicker, sendNotification]);

  // Clear milestones when starting a new run
  useEffect(() => {
    if (state === 'idle') {
      notifiedMilestones.current.clear();
    }
  }, [state]);

  // ── Completion notification ───────────────────────────────────────────────
  useEffect(() => {
    if (!isComplete || !liveMode) return;

    // Final notification with decision.
    // NB: decisions lives at the top of RunResult (not under `data`); the old
    // `data.decisions` path type-checked only because PipelineData has an
    // unknown index signature — at runtime it always returned undefined, so
    // the notification fell back to the generic "ready to view" message.
    const decision = liveResult?.decisions?.[liveTicker]?.action;
    sendNotification(
      `${liveTicker} Analysis Complete`,
      decision ? `Decision: ${decision}. Tap to view full report.` : 'Your investment analysis is ready to view.'
    );

    // Vibration (mobile — works on Android Chrome + some iOS scenarios)
    try {
      if (navigator.vibrate) navigator.vibrate([200, 100, 200]);
    } catch { /* ignore */ }

    // Audio ping (works on all platforms including iOS Safari)
    try {
      const ctx = new (window.AudioContext || (window as any).webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.frequency.value = 880; // A5 note
      gain.gain.value = 0.3;
      osc.start();
      osc.stop(ctx.currentTime + 0.15);
      // Second beep
      const osc2 = ctx.createOscillator();
      osc2.connect(gain);
      osc2.frequency.value = 1100; // C#6
      osc2.start(ctx.currentTime + 0.2);
      osc2.stop(ctx.currentTime + 0.35);
    } catch { /* AudioContext not available */ }
  }, [isComplete]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Mobile layout: reimagined V2ReportView with 6 tabs ───────────────────
  if (mode === 'mobile' && liveMode) {
    // CRITICAL: always MERGE liveData (SSE partial_data) with liveResult.data
    // (getRunResult fetch). Previous logic `displayResult = liveResult ?? {...}`
    // discarded liveData entirely once liveResult arrived — if stored run was
    // missing keys (pre-1ac5490 runs had no saas_metrics/dcf_range/sections),
    // tiles that had been populated from liveData suddenly showed "Computing..."
    // after pipeline completed.
    //
    // Symptom: Valuation tab shows "Computing..." skeletons even though
    // phases that emit partial_data (macro_regime, dcf_range, scenario_analysis,
    // decisions, etc.) clearly completed in Railway logs. User reported:
    // "All ongoing ticker research shows this state. Even when pipeline
    // completes, frontend stays like this."
    //
    // Fix: merge both sources, with liveResult.data taking precedence where
    // keys overlap (final result > partial_data snapshot) but PRESERVING
    // liveData keys that liveResult doesn't cover.
    const ticker_key = liveTicker || ticker;
    // mergeDataPreserve to avoid clobbering populated liveData with sparse
    // liveResult.data (see /contexts/active-run-context.tsx for full rationale).
    const mergedData = mergeDataPreserve(
      liveData,
      liveResult?.data as Record<string, unknown> | undefined,
    );
    const mergedDecisions = {
      ...(liveResult?.decisions ?? {}),
      ...(decision ? { [ticker_key]: decision } : {}),
    };
    const mergedVgpm = liveResult?.vgpm
      ?? (vgpm ? { [ticker_key]: vgpm } : undefined);
    const displayResult: import('@/lib/reportTypes').RunResult = {
      run_id:     runId ?? liveResult?.run_id ?? '',
      ticker:     ticker_key,
      run_at:     liveResult?.run_at ?? runStartedAt.current ?? new Date().toISOString(),
      model_name: liveResult?.model_name ?? model,
      decisions:  mergedDecisions,
      data:       mergedData,
      vgpm:       mergedVgpm,
    };
    const currentPhaseKey = Object.keys(phaseMap).pop();
    const currentPhaseEvent = currentPhaseKey ? phaseMap[currentPhaseKey] : null;
    const currentPhaseLabel = currentPhaseEvent?.summary || currentPhaseEvent?.status || undefined;

    return (
      <V2ReportView
        result={displayResult}
        runId={runId ?? ''}
        isRunning={isRunning}
        isComplete={isComplete}
        phaseMap={phaseMap}
        progressPct={progressPct}
        currentPhaseLabel={currentPhaseLabel}
        events={events}
        liveData={liveData}
        onCancel={handleReset}
        onRunUpdated={(r) => setLiveResult(r)}
      />
    );
  }

  // ── Form view ────────────────────────────────────────────────────────────────
  if (!liveMode) {
    const canSubmit = !!ticker.trim();
    const { user } = useAuth();

    // Typing (and speaking) into the landing box.
    const onTyped = (raw: string) => {
      // A question keeps its case and skips the ticker search; a ticker/company is upper-cased.
      // Owner, 2026-11-28: keep exactly what was typed. Upper-casing every keystroke turned a question's
      // first words into "WHAT IS THE" before it had enough words to count as a question. Tickers are
      // shown in capitals by CSS (tickerLike) and upper-cased where they are used.
      // A comparison skips the company search: its own dropdown completes names we hold a report on.
      // Intent words ("analyse", "tell me about", "valuation") are stripped first; the company search
      // runs on what is left (owner, 2026-12-05).
      const typedRoute = routeLanding(raw, compareKnown.current);
      const typedQ = typedRoute.kind === 'compare' || typedRoute.kind === 'question' || typedRoute.kind === 'bare';
      const typedCands = typedRoute.kind === 'symbol' ? [typedRoute.subject]
        : typedRoute.kind === 'search' ? typedRoute.candidates : [raw.trim()];
      const typedSubject = (typedRoute.kind === 'symbol' ? typedRoute.subject : typedRoute.intent.subject).trim();
      setTicker(raw);
      setMatched(null);
      setNamesCompare(null);
      if (searchDebounceRef.current) clearTimeout(searchDebounceRef.current);
      if (!typedQ && raw.trim().length >= 2) {
        setSuggLoading(true);
        const reqId = ++searchReqIdRef.current;
        searchDebounceRef.current = setTimeout(() => {
          searchFirstHit(typedCands)
            .then(async ({ data }) => {
              if (reqId !== searchReqIdRef.current) return;
              const typedParts = typedRoute.kind === 'search' ? typedRoute.parts : undefined;
              if (typedParts && !confidentMatch(data, typedSubject, (s) => !suggestionDisabled(s))) {
                const tickers = await resolveCompareParts(typedParts);
                if (reqId !== searchReqIdRef.current) return;
                if (tickers) {
                  setNamesCompare({ for: typedSubject.toUpperCase(), tickers });
                  setMatched(null); setSuggestions([]); setShowSugg(false); setSearchNoMatch(false);
                  setSuggLoading(false);
                  return;
                }
              }
              // Exact-match commit: if the user already typed a
              // full ticker, don't open the dropdown over the
              // Pulse card — the recall below is the answer. The
              // input shows the company it matched instead
              // (owner, 2026-11-28: "AMAT ✓ Applied Materials").
              const typed = typedSubject.toUpperCase();
              const exact = data.find(s => s.ticker.toUpperCase() === typed)
                ?? confidentMatch(data, typedSubject, (s) => !suggestionDisabled(s));
              const ranked = exact ? [] : rankSuggestions(data, typed);
              setMatched(exact);
              setMatchedFor(typed);
              setSuggestions(ranked);
              setSuggActive(-1);
              setShowSugg(ranked.length > 0);
              setSearchNoMatch(data.length === 0 && raw.trim().length >= 2);
              setSuggLoading(false);
            })
            .catch(() => { if (reqId === searchReqIdRef.current) setSuggLoading(false); });
        }, 280);
      } else {
        searchReqIdRef.current++;
        setSuggestions([]);
        setShowSugg(false);
        setSuggLoading(false);
        setSearchNoMatch(false);
      }
    };
    typedRef.current = onTyped;

    // Pulse "Run full analysis" — same path as the form submit button.
    const runFullFromPulse = () => {            // the company, not the phrase ("analyse nvda" runs NVDA)
      const r = routeLanding(ticker, compareKnown.current);
      const subj = r.kind === 'symbol' ? r.subject : r.intent.subject;
      startRun(matched && matchedFor === subj.trim().toUpperCase() ? matched.ticker.toUpperCase() : subj);
    };
    // Compare mode wins over question mode: "NVDA vs AMD vs AVGO" has 4+ words but is a comparison, not a question.
    const route = routeLanding(ticker, compareKnown.current);
    const subjUp = (route.kind === 'symbol' ? route.subject : route.intent.subject).trim().toUpperCase();
    const namesCmp = namesCompare && namesCompare.for === subjUp ? namesCompare.tickers : null;
    const isCompare = route.kind === 'compare' || (route.kind === 'bare' && bareCompare(ticker)) || !!namesCmp;
    const isQuestion = route.kind === 'question';
    const bareAnalyse = route.kind === 'bare' && !bareCompare(ticker);   // "analyse" alone: waiting for a company
    // The company the box is about once intent words are stripped ("analyse nvda" -> NVDA).
    const subjectUpper = route.kind === 'symbol' ? route.subject.toUpperCase() : route.intent.subject.toUpperCase();
    // A fund on the ETF list (or an ETF suggestion picked) opens its page: no Pulse recall, the button says Open.
    const isEtfTyped = !!listedEtf(etfList, subjectUpper) || (!!matched && matched.type === 'etf' && matchedFor === subjectUpper);
    const sendLabel = isCompare ? tr('Compare') : isQuestion ? tr('Ask') : isEtfTyped ? tr('Open')
      : (route.kind === 'symbol' || bareAnalyse || (matched && matchedFor === subjectUpper)) ? tr('Analyse') : tr('Search');
    // The company the typed name resolved to (CHAGEE -> CHA): the Pulse card and a Pulse run use its ticker.
    const resolvedUpper = matched && matchedFor === subjectUpper ? matched.ticker.toUpperCase() : subjectUpper;
    // Compare-mode autocomplete: the name being typed after the last separator, from names with a stored report.
    const { head: cmpHead, token: cmpToken } = lastToken(ticker);
    const cmpTok = cmpToken.trim().toUpperCase();
    const compareSugg = isCompare && !namesCmp && !bareCompare(ticker) && cmpTok.length >= 1
      ? compareNames.filter(n => n.ticker !== cmpTok
          && (n.ticker.startsWith(cmpTok) || (n.name ?? '').toUpperCase().startsWith(cmpTok))).slice(0, 6)
      : [];
    // One token of letters/digits (AAPL, 9988, D05.SI, brk-b): displayed in capitals. Anything with a space reads as
    // written, so a company name or a question keeps its own case.
    const tickerLike = /^[A-Za-z0-9.\-]{1,12}$/.test(ticker.trim()) && !bareCompare(ticker) && !route.intent.bare
      && !route.intent.strength;  // "compare" / "analyse" are verbs; a phrase keeps its case

    return (
      // Sized to the FULL visible viewport so the hero video reaches behind
      // the floating bar; -mb-24 cancels the pb-24 bar-clearance padding both
      // shells add under the page, so the frame still does NOT scroll. The
      // root's own pb-24 keeps the footer hint clear of the bar instead.
      <div
        className={`${keyboardVp ? 'fixed inset-x-0 mx-auto w-full max-w-[430px] z-40' : 'relative h-[calc(100dvh-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))]'} flex flex-col bg-background overflow-hidden`}
        style={keyboardVp ? { top: keyboardVp.top, height: keyboardVp.height } : undefined}
      >
        {/* ── Hero video background — LIGHT MODE ──────────────────────────────
           Slow-motion looped footage, drained to greyscale: grey smoke on white.
           Shared with LoginPage; playbackRate driven below via useEffect. */}
        <div className="absolute inset-0 z-0 pointer-events-none dark:hidden" aria-hidden="true">
          <video
            ref={heroVideoRef}
            className="absolute inset-0 w-full h-full object-cover"
            style={{
              filter: 'grayscale(1) brightness(1.05) contrast(0.95)',
              opacity: 0.55,
            }}
            src="/landing-hero.mp4"
            autoPlay muted loop playsInline preload="auto"
          />
          {/* Brand green wash top → white bottom so form content remains legible */}
          <div
            className="absolute inset-0"
            style={{
              background:
                'linear-gradient(180deg, rgba(255,255,255,0.15) 0%, rgba(255,255,255,0.55) 55%, rgba(255,255,255,0.92) 100%)',
            }}
          />
          <div
            className="absolute inset-0"
            style={{
              background:
                'radial-gradient(120% 80% at 50% 40%, transparent 35%, rgba(255,255,255,0.6) 100%)',
            }}
          />
        </div>

        {/* ── Hero video background — DARK MODE ───────────────────────────────
           Same footage in greyscale: light-grey smoke on black. */}
        <div className="absolute inset-0 z-0 pointer-events-none hidden dark:block" aria-hidden="true">
          <video
            ref={heroVideoDarkRef}
            className="absolute inset-0 w-full h-full object-cover"
            style={{
              filter: 'grayscale(1) brightness(1.15) contrast(1.05)',
              opacity: 0.55,
            }}
            src="/landing-hero-dark.mp4"
            autoPlay muted loop playsInline preload="auto"
          />
          <div
            className="absolute inset-0"
            style={{
              background:
                'linear-gradient(180deg, rgba(0,0,0,0.35) 0%, rgba(0,0,0,0.55) 55%, rgba(0,0,0,0.85) 100%)',
            }}
          />
          <div
            className="absolute inset-0"
            style={{
              background:
                'radial-gradient(120% 80% at 50% 40%, transparent 35%, rgba(0,0,0,0.7) 100%)',
            }}
          />
        </div>

        <div className="relative z-10 flex-1 flex flex-col">
          <div ref={landingTopSpacerRef} className="flex-1 min-h-[40px]" />

          {/* Greeting — left-aligned: the top-left hamburger is gone (avatar
              sits top-right), so the hero uses the full left gutter. */}
          <div className="px-4 text-left">
            {/* Greeting + a rotating prompt (owner, 2026-11-24); pauses while typing. */}
            <LandingGreeting name={user?.name ?? user?.email ?? 'friend'} paused={ticker.trim().length > 0} />
          </div>

          {/* Pulse — instant recall of past research on this ticker (M2 C2).
              Fires on debounced ticker input, never auto-runs the pipeline.
              Suppressed while the autocomplete dropdown is open so it never
              renders half-hidden behind it (fetch keeps running). */}
          {ask ? (
            <AskCard question={ask.q} nonce={ask.nonce}
                     onOpenReport={(id) => navigate(`/report/${id}`)}
                     onUpdate={(t, askId) => startRun(t, askId)}
                     onClose={() => setAsk(null)} />
          ) : (
            <PulseCard ticker={isQuestion || isCompare || bareAnalyse || isEtfTyped ? '' : resolvedUpper} suppressed={showSugg} onOpenReport={(id) => navigate(`/report/${id}`)} onRunFull={runFullFromPulse} />
          )}

          {/* Popular marquee tape: each chip carries the company logo (P0-3, 2026-12-03) */}
          <PopularMarquee
            items={v2Popular}
            onPick={(sym) => { setTicker(sym); setTimeout(() => { const f = document.querySelector('form'); if (f) (f as HTMLFormElement).requestSubmit(); }, 0); }}
          />

          <div ref={landingBottomSpacerRef} className="flex-1" />

          {/* Composer at the bottom, as in the Claude app (owner, 2026-12-05): one row to start, grows as you type.
              Cues sit above it; the company list opens upward. The landing advisory footer is gone (owner). */}
          <div ref={landingComposerRef} style={{ paddingBottom: keyboardVp ? '8px' : 'calc(env(safe-area-inset-bottom, 0px) + 12px)' }}>
          {/* Compare mode cue: says what Enter will do, and that it costs nothing. */}
          {isCompare && compareSugg.length === 0 && (
            <p className="px-6 mt-2 text-xs text-muted-foreground" aria-live="polite">
              {bareCompare(ticker)
                ? tr('Add two or more names, e.g. compare NVDA AMD, or a peer set such as China AI.')
                : tr('Compares our latest stored reports side by side. No new analysis, no credits.')}
            </p>
          )}
          {speech.error && !speech.listening && (
            <p className="px-6 mt-2 text-xs text-muted-foreground" aria-live="polite">
              {speech.error === 'denied'
                ? tr('Microphone access is off. Allow it for this site in your browser settings to speak a search.')
                : speech.error === 'no-speech' ? tr('Didn’t catch that. Tap the mic and try again.')
                : tr('Voice input isn’t available right now. Type your search instead.')}
            </p>
          )}
          {/* "analyse" alone: say what to add (owner, 2026-12-05). */}
          {bareAnalyse && (
            <p className="px-6 mt-2 text-xs text-muted-foreground" aria-live="polite">
              {tr('Add a ticker or company, e.g. analyse NVDA or analyse Tencent.')}
            </p>
          )}

          {/* Search composer (owner, 2026-12-05): full width, grows as you type; mic and a blue send arrow sit under
              the text. The arrow carries what Enter will do (analyse / compare / ask / search) as its label. */}
          <form onSubmit={handleSubmit} className="px-4 mt-2">
            <div
              ref={searchBarRef}
              className={`relative rounded-3xl border border-border bg-card/90 shadow-sm transition-colors focus-within:bg-card focus-within:border-brand focus-within:ring-2 focus-within:ring-brand/10 ${ticker ? '' : 'flex items-center'}`}
            >
              <textarea
                ref={searchInputRef}
                rows={1}
                value={ticker}
                onChange={(e) => onTyped(e.target.value.replace(/[\r\n]+/g, ' '))}
                onKeyDown={(e) => {
                  const sugg = showSugg && suggestions.length > 0;
                  const enabled = sugg ? suggestions.map((s, i) => (suggestionDisabled(s) ? -1 : i)).filter(i => i >= 0) : [];
                  if (sugg && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
                    e.preventDefault();
                    if (!enabled.length) return;
                    const pos = enabled.indexOf(suggActive);
                    const next = e.key === 'ArrowDown'
                      ? enabled[Math.min(pos + 1, enabled.length - 1)]
                      : (pos <= 0 ? -1 : enabled[pos - 1]);
                    setSuggActive(next);
                  } else if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();              // Enter sends; the box never takes a new line
                    if (sugg && suggActive >= 0) pickSuggestion(suggestions[suggActive]);   // a second Enter runs it
                    else if (canSubmit) e.currentTarget.form?.requestSubmit();
                  } else if (e.key === 'Escape') {
                    setShowSugg(false);
                  }
                }}
                onFocus={() => { if (suggestions.length > 0) setShowSugg(true); }}
                onBlur={() => setTimeout(() => setShowSugg(false), 150)}
                placeholder={speech.listening ? tr('Listening… say a ticker, a company, a comparison or a question') : tr('Ticker, company or question')}
                aria-label={tr('Ticker, company, or ask about a market development…')}
                className={`block w-full min-w-0 resize-none bg-transparent px-4 ${ticker ? 'pt-3.5 pb-1 overflow-y-auto' : 'py-3 overflow-hidden whitespace-nowrap'} text-[15px] leading-6 max-h-48 focus:outline-none placeholder:text-muted-foreground/70 text-foreground ${tickerLike ? 'uppercase placeholder:normal-case' : ''}`}
                maxLength={400}
                autoFocus
                // "company" in the label made iOS offer contact AutoFill (owner screenshot, 2026-12-05). This is a search box.
                name="landing-search"
                autoComplete="off"
                autoCorrect="off"
                spellCheck={false}
                {...{ enterkeyhint: "send" }}
              />
              {/* Empty: one row, mic and arrow inline (Claude app). Typed: they drop below the text. */}
              <div className={ticker ? 'flex items-center gap-2 px-2.5 pb-2.5 pt-1' : 'flex shrink-0 items-center gap-2 pr-2'}>
                {/* What the box understood, in place of a worded button. */}
                <div className="min-w-0 flex-1 flex items-center gap-1.5 pl-1.5 text-xs text-muted-foreground" aria-live="polite">
                  {matched && (matched.ticker.toUpperCase() === subjectUpper || matchedFor === subjectUpper) ? (
                    <span className="min-w-0 flex items-center gap-1" title={`${matched.name}${matched.exchange ? ` · ${matched.exchange}` : ''}`}>
                      <svg width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true" className="shrink-0 text-foreground">
                        <path d="M3 8.5l3 3 7-7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                      <span className="font-semibold text-foreground tabular-nums shrink-0">{matched.ticker.toUpperCase()}</span>
                      <span className="truncate">{matched.name}</span>
                      {matched.exchange && <span className="hidden sm:inline shrink-0 text-muted-foreground/70">· {matched.exchange}</span>}
                    </span>
                  ) : namesCmp ? (
                    <span className="truncate">{tr('Compare')} {namesCmp.join(' · ')}</span>
                  ) : isCompare && ticker.trim() ? (
                    <span className="truncate">{tr('Compare')}</span>
                  ) : isQuestion ? (
                    <span className="flex items-center gap-1 truncate">
                      <svg width={13} height={13} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="shrink-0">
                        <path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.4A8 8 0 1 1 21 12z" />
                      </svg>
                      {tr('Market question')}
                    </span>
                  ) : null}
                </div>
                {/* Voice input (owner, 2026-12-05): shown only where the browser can recognise speech. */}
                {speech.supported && (
                  <button
                    type="button"
                    onClick={() => (speech.listening ? speech.stop() : speech.start())}
                    aria-label={speech.listening ? tr('Stop listening') : tr('Speak to search')}
                    aria-pressed={speech.listening}
                    title={speech.listening ? tr('Stop listening') : tr('Speak to search')}
                    className={`h-9 w-9 shrink-0 rounded-full flex items-center justify-center transition-colors ${speech.listening ? 'bg-foreground text-background animate-pulse' : 'text-muted-foreground hover:text-foreground hover:bg-muted'}`}
                  >
                    <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <rect x="9" y="3" width="6" height="11" rx="3" />
                      <path d="M5 11a7 7 0 0 0 14 0" /><path d="M12 18v3" />
                    </svg>
                  </button>
                )}
                <button
                  type="submit"
                  disabled={!canSubmit}
                  aria-label={sendLabel}
                  title={sendLabel}
                  className="h-9 w-9 shrink-0 rounded-full bg-brand text-brand-foreground active:bg-brand/80 disabled:opacity-30 disabled:cursor-not-allowed flex items-center justify-center shadow-sm transition-colors"
                >
                  <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.25" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M12 19V5" /><path d="M5 12l7-7 7 7" />
                  </svg>
                </button>
              </div>
              {/* Compare-mode dropdown: only names with a stored report, so every pick can be compared. */}
              {isCompare && compareSugg.length > 0 && (
                <div className="absolute bottom-full left-0 right-0 mb-2 rounded-lg border border-border bg-card shadow-lg max-h-80 overflow-y-auto z-20">
                  {compareSugg.map((n) => (
                    <button
                      key={n.ticker}
                      type="button"
                      onMouseDown={(e) => { e.preventDefault(); setTicker(`${cmpHead}${n.ticker} `); }}
                      className="w-full text-left px-3 py-2 text-[13px] border-b border-border/60 last:border-b-0 flex items-center gap-3 hover:bg-muted/60"
                    >
                      <CompanyLogo ticker={n.ticker} name={n.name ?? n.ticker} size={26} />
                      <div className="min-w-0 flex-1">
                        <div className="font-semibold tabular-nums text-foreground">{n.ticker}</div>
                        {n.name && <div className="text-xs truncate text-muted-foreground">{n.name}</div>}
                      </div>
                      <span className="text-xs text-muted-foreground/70 shrink-0">{tr('Report on file')}</span>
                    </button>
                  ))}
                </div>
              )}
              {/* Autocomplete dropdown */}
              {!isCompare && showSugg && suggestions.length > 0 && (
                <div className="absolute bottom-full left-0 right-0 mb-2 rounded-lg border border-border bg-card shadow-lg max-h-80 overflow-y-auto z-20">
                  {suggestions.map((s, i) => {
                    const market   = suggestionMarket(s);
                    const isEtf    = s.type === 'etf';
                    const disabled = suggestionDisabled(s);
                    return (
                      <button
                        key={s.ticker}
                        type="button"
                        disabled={disabled}
                        onMouseDown={(e) => {
                          e.preventDefault();
                          pickSuggestion(s);
                        }}
                        onMouseEnter={() => { if (!disabled) setSuggActive(i); }}
                        className={`w-full text-left px-3 py-2 text-[13px] border-b border-border/60 last:border-b-0 flex items-center justify-between gap-3
                          ${disabled ? 'opacity-45 cursor-not-allowed' : i === suggActive ? 'bg-muted/60' : 'hover:bg-muted/60'}`}
                      >
                        <CompanyLogo ticker={s.ticker} name={s.name} size={26} className={disabled ? 'opacity-60' : ''} />
                        <div className="min-w-0 flex-1">
                          <div className={`font-semibold tabular-nums flex items-center gap-1.5 ${disabled ? 'text-muted-foreground' : 'text-foreground'}`}>
                            {s.ticker}
                            {isEtf && market !== null && (
                              <span className="text-xs font-semibold px-1.5 py-px rounded-full border border-[var(--hairline)] bg-surface-2 text-content-high" title={tr('Opens the fund page: what it holds and its look-through value')}>
                                {tr('ETF')}
                              </span>
                            )}
                            {readyCovered(coverage, s.ticker) && (
                              <span className="text-xs font-semibold px-1.5 py-px rounded-full border border-[var(--hairline)] bg-surface-2 text-content-high" title={tr('Equitable keeps a current report on this company; it opens without a new run')}>
                                {tr('Covered')}
                              </span>
                            )}
                          </div>
                          <div className={`text-xs truncate ${disabled ? 'text-muted-foreground/70' : 'text-muted-foreground'}`}>{s.name}</div>
                        </div>
                        {s.exchange && (
                          <span className="text-xs text-muted-foreground/70 shrink-0">{s.exchange}</span>
                        )}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </form>
          </div>
        </div>
      </div>
    );
  }


  // ── Live report view ─────────────────────────────────────────────────────────
  // Toaster is now mounted once at App.tsx root so toasts from every page
  // (Screener, History, Report, etc.) render consistently.
  // P0-2 (owner, 2026-12-03): the source registry arrives with the stored result (attached on read), not mid-stream.
  const sourcesReg = registryFor(data, liveTicker);
  return (
    <SourcesProvider registry={sourcesReg}>
    <div className="min-h-screen bg-background report-flat">
      {/* ── Top running bar ─────────────────────────────────────────────────── */}
      <div className="sticky top-0 z-30 bg-background/98 backdrop-blur border-b">
        <div className="max-w-6xl mx-auto px-4 md:px-8 py-5 flex items-center gap-5">

          {/* Spinner / done indicator */}
          {isRunning ? (
            <div className="w-8 h-8 rounded-full border-[3px] border-primary/30 border-t-primary animate-spin shrink-0" />
          ) : isComplete ? (
            <span className="text-content-high text-2xl shrink-0">✓</span>
          ) : isError ? (
            <span className="text-content-high text-2xl shrink-0">✗</span>
          ) : null}

          {/* Ticker + status — the detailed phase/thinking/progress-bar view
              now lives in the ProgressHeader card below (same component
              mobile uses), so this sticky row just needs a short summary. */}
          <span className="font-mono font-bold text-xl shrink-0">{ticker}</span>
          {isRunning && (
            <span className="text-sm text-muted-foreground truncate">
              {progressDerived.phaseLabel ?? 'Running analysis…'} · {progressPct}%
            </span>
          )}
          {isComplete && liveResult && (
            <span className="text-sm text-content-high font-medium">
              {tr('Analysis complete')}
            </span>
          )}
          {isComplete && !liveResult && (
            <span className="text-xs text-muted-foreground animate-pulse">{tr('Loading report…')}</span>
          )}
          {isError && (
            <span className="text-xs text-content-high">{error ?? tr('Pipeline error')}</span>
          )}

          <div className="ml-auto flex items-center gap-2">
            {runId && (
              <Button
                variant="outline"
                size="sm"
                className="text-xs h-7 px-2"
                onClick={() => navigate(`/report/${runId}`)}
              >
                {tr('Permalink')}
              </Button>
            )}
            {isRunning && (
              <Button
                variant="outline"
                size="sm"
                className="text-xs h-7 px-2"
                onClick={handleReset}
              >
                Cancel
              </Button>
            )}
          </div>
        </div>

        {/* ── Section nav ───────────────────────────────────────────────────── */}
        <div className="max-w-6xl mx-auto px-4 md:px-8">
          <div className="flex items-center gap-7 overflow-x-auto border-t border-border/30">
            {SECTIONS.map(s => (
              <button
                key={s.id}
                onClick={() => scrollToSection(s.id)}
                className={`h-11 -mb-px border-b-2 shrink-0 text-[15px] transition-colors ${
                  activeSection === s.id
                    ? 'border-foreground text-foreground font-semibold'
                    : 'border-transparent text-muted-foreground font-medium hover:text-foreground'
                }`}
              >
                {tr(s.label)}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* ── Live progress card — same ProgressHeader mobile shows, so the
          desktop web UI stops looking idle while a run streams in. ── */}
      {isRunning && (
        <div className="max-w-6xl mx-auto px-4 md:px-8 pt-4">
          <ProgressHeader
            progressPct={progressPct}
            currentPhaseLabel={progressDerived.phaseLabel}
            thinkingDetail={progressDerived.thinkingDetail}
            onCancel={handleReset}
          />
        </div>
      )}
      {/* Chain of thought — the whole run, not just deep research. Scrolls
          inside its own bounded box so the stock chart below never shifts. */}
      {isRunning && (
        <div className="max-w-6xl mx-auto px-4 md:px-8 pt-3">
          <ChainOfThought events={events} phaseMap={phaseMap} liveData={liveData} isComplete={isComplete} />
        </div>
      )}
      {/* ── Completion confirmation — the explicit "update once done" the
          mobile view leaves to the shared browser Notification/title/vibrate
          signal below; desktop additionally gets this in-page card. ── */}
      {isComplete && liveResult && (
        <div className="max-w-6xl mx-auto px-4 md:px-8 pt-4">
          <div className="rounded-lg border border-[var(--hairline)] bg-surface-2 px-4 py-3 flex items-center gap-2">
            <span className="text-content-high text-base">✓</span>
            <span className="text-sm font-medium text-content-high">
              {tr('Analysis complete')}
            </span>
            {events.length === 0 && (
              <span className="bg-amber-100 text-amber-700 dark:bg-amber-900/40 px-1.5 py-0.5 rounded text-xs font-medium">
                cached · ran &lt;30 min ago
              </span>
            )}
          </div>
        </div>
      )}

      {/* ── Page content ─────────────────────────────────────────────────────── */}
      <div className="max-w-6xl mx-auto p-4 md:p-8 space-y-2">

        {/* Phase C: recently-completed banner — shown when another run for the
            same ticker finished while the user wasn't watching this page and
            the report hasn't hydrated yet. Lets the user jump straight to the
            stored report without waiting for the retry backoff. */}
        {recentlyCompleted
          && recentlyCompleted.ticker.toUpperCase() === (liveTicker || ticker).toUpperCase()
          && !liveResult && (
          <div className="border-l-4 border-[var(--hairline)] bg-surface-2 p-3 rounded flex items-center justify-between gap-3">
            <p className="text-sm text-content-high">
              Your {liveTicker || ticker} analysis completed {formatTimeAgo(recentlyCompleted.completedAt)}.
            </p>
            <Button
              size="sm"
              onClick={() => navigate(`/report/${recentlyCompleted.runId}`)}
            >
              View report
            </Button>
          </div>
        )}

        {/* ── Summary: Header | StockPanel ─────────────────────────────────── */}
        <div id="summary" className="scroll-mt-28" />
        {/* Card QA Banner — Phase 10.5 self-healing audit. Renders above the
            header only when severity >= 'warning'. Reads from displayResult
            via the same `data` accessor as other panels below. */}
        <CardAuditBanner
          audit={(data as { card_qa_audit?: Record<string, import('@/lib/reportTypes').DdCardAudit> }).card_qa_audit?.[liveTicker]}
          ticker={liveTicker}
        />
        {/* Data limitations — degraded inputs the run disclosed (also in the PDF). */}
        <DataLimitationsBanner data={data} ticker={liveTicker} className="mb-4" />
        <div className="pt-4">
          <ReportHero
            ticker={liveTicker}
            runAt={liveResult?.run_at ?? runStartedAt.current}
            modelName={liveResult?.model_name ?? model}
            decision={decision}
            regime={regime}
            currentPrice={currentPrice}
            sector={sector}
            subSector={subSector}
            vgpm={vgpm}
            runId={state === 'complete' ? runId : null}
            delta={(data.freshness_delta as Record<string, import('@/lib/reportTypes').FreshnessDelta> | undefined)?.[liveTicker]}
            priorRunAt={(data.prior_recap as Record<string, import('@/lib/reportTypes').PriorRecap> | undefined)?.[liveTicker]?.run_at}
          />
        </div>

        {/* ── Valuation ───────────────────────────────────────────────────── */}
        {/* PriceTargetPanel is the single valuation-summary card (hero target +   */}
        {/* probability-weighted 12m/DCF blend tables). It already contains every  */}
        {/* number ScenarioChart's bar chart re-plotted, so that separate card was  */}
        {/* dropped as pure duplication (2026-05). For REITs, REITValuationPanel   */}
        {/* is inserted after and replaces the generic DCF ladder with NAV hero,   */}
        {/* Method Breakdown, NPI/DPU history, Portfolio Composition, Cap-Rate     */}
        {/* Sensitivity. Non-REITs fall through to ValuationLadder. Gate is        */}
        {/* dcfRange.reit_breakdown, which the DCF agent only emits for            */}
        {/* RealEstate / REIT profiles.                                            */}
        <SectionAnchor
          id="valuation"
          label="Valuation"
          badge={sectionCompleted('valuation', phaseMap) ? <SectionCompleteBadge /> : null}
        />
        <div className="grid grid-cols-1 lg:grid-cols-[3fr_2fr] gap-4 items-start">
          <div className="flex flex-col gap-4">
            {renderSection('price_target', 'Price Target', (
              <PriceTargetPanel
                dcfRange={dcfRange}
                scenario={scenarioAnalysis}
                decision={decision}
                ticker={liveTicker}
              />
            ))}
            {dcfRange?.reit_breakdown ? (
              renderSection('valuation', 'REIT Valuation', (
                <REITValuationPanel
                  dcfRange={dcfRange}
                  currentPrice={currentPrice}
                  ticker={liveTicker}
                />
              ))
            ) : dcfRange?.bank_breakdown ? (
              renderSection('valuation', 'Bank Valuation', (
                <BankValuationPanel
                  dcfRange={dcfRange}
                  currentPrice={currentPrice}
                  ticker={liveTicker}
                />
              ))
            ) : isBiopharmaSector(sector) ? (
              renderSection('valuation', 'Biopharma Valuation', (() => {
                const _fin = extractLatestFinancials(data.raw_financials as Record<string, unknown> | undefined);
                return (
                  <BiopharmaValuationPanel
                    dcfRange={dcfRange}
                    currentPrice={currentPrice}
                    ticker={liveTicker}
                    pipelineAssets={
                      ((data.pipeline_assets as Record<string, import('@/lib/reportTypes').BiopharmaPipelineAsset[]> | undefined)?.[liveTicker])
                      ?? ((data.pipeline_assets as Record<string, import('@/lib/reportTypes').BiopharmaPipelineAsset[]> | undefined)?.[liveTickerKey])
                    }
                    sections={data.deep_research_sections as Record<string, string> | undefined}
                    rd_spend={_fin.rd_spend}
                    revenue={_fin.revenue}
                    fcf={_fin.fcf}
                  />
                );
              })())
            /* Tech sub-type routing: Hyperscaler/Mature SaaS/Growth SaaS.        */
            /* Falls through to ValuationLadder when sub-type can't be resolved.  */
            /* classifyTechSubtype tries profile_name first, then a ticker table  */
            /* fallback (e.g. SNOW→growth_saas) so historical runs missing        */
            /* profile_name in stored data still render the correct panel.        */
            ) : (isTechSector(sector) && classifyTechSubtype(
                 (data.profile_names as Record<string, string> | undefined)?.[liveTicker]
                 ?? (data.profile_names as Record<string, string> | undefined)?.[liveTickerKey]
                 ?? (data.profile_name as string | undefined),
                 liveTicker
               ) !== null) ? (
              renderSection('valuation', 'Tech Valuation', (
                <TechValuationPanel
                  dcfRange={dcfRange}
                  currentPrice={currentPrice}
                  ticker={liveTicker}
                  profile={
                    (data.profile_names as Record<string, string> | undefined)?.[liveTicker]
                    ?? (data.profile_names as Record<string, string> | undefined)?.[liveTickerKey]
                    ?? (data.profile_name as string | undefined)
                  }
                  sections={data.deep_research_sections as Record<string, string> | undefined}
                  rawFinancials={data.raw_financials as Record<string, unknown> | undefined}
                  saasMetrics={
                    (data.saas_metrics as Record<string, import('@/lib/reportTypes').SaasMetrics> | undefined)?.[liveTicker]
                    ?? (data.saas_metrics as Record<string, import('@/lib/reportTypes').SaasMetrics> | undefined)?.[liveTickerKey]
                  }
                />
              ))
            ) : (
              renderSection('valuation', 'Valuation', (
                <ValuationLadder dcfRange={dcfRange} currentPrice={currentPrice} ticker={liveTicker} />
              ))
            )}
            {/* ── GS-style SOTP report card (task #28) ────────────────────────
                Present only when the DCF engine ran with SOTP (analyst)
                assumptions (dcf_range[ticker].sotp_breakdown): business-unit
                breakdown, NAV bridge, multiple basis, scenario TPs. Stacks
                below whichever valuation branch rendered above, mirroring
                V2ReportView; the DCF methodology panel follows. */}
            {/* Owner, 2026-09-27 (MOH): only a SOTP leg that carries weight is shown. */}
            {(() => { const _s = sotpFor(dcfRange); return _s ? (
              <SotpAnalystPanel breakdown={_s.breakdown} weight={_s.weight} />
            ) : null; })()}
            {/* Owner, 2026-12-02: the profit-based segment SOTP, a cross-check (weight 0), never a blend leg. */}
            {dcfRange?.sotp_crosscheck && (dcfRange.sotp_crosscheck.rows?.length ?? 0) > 0 ? (
              <SotpAnalystPanel breakdown={dcfRange.sotp_crosscheck} weight={0} crossCheck />
            ) : null}
            {/* Owner, 2026-10-03: management guidance → the model's estimates, and how the DCF used them. */}
            {dcfRange && (dcfRange.guidance_estimates || dcfRange.forecast_context) ? (
              <GuidanceEstimatesPanel block={dcfRange.guidance_estimates} forecast={dcfRange.guidance_forecast} dcfRange={dcfRange}
                runId={state === 'complete' ? runId : null} ticker={liveTicker} onRunUpdated={(r) => setLiveResult(r)} />
            ) : null}
            {/* Sits directly below the DCF ladder in the same column instead of
                as its own full-width strip — fills the column's remaining
                height instead of leaving the ladder's sparse-data cards
                (no bear/bull IV stored) looking like dead space above a gap. */}
            <DcfMethodologyPanel dcfRange={dcfRange} ticker={liveTicker} skipReason={dcfSkipReason} />
            {/* Owner, 2026-12-03 (P1-6): quality against price; also mounted in ReportViewPage and V2ReportView. */}
            <QualityPricePanel block={(data.quality_price as Record<string, QualityPriceBlock> | undefined)?.[liveTicker]}
              ticker={liveTicker} />
            {/* ── Sector Valuation Card ────────────────────────────────
                Mounted here as well as in V2ReportView: the mobile view
                bypasses this JSX entirely, so a card added only there is
                invisible on desktop. Same dual-render-path trap the
                Financials card had to be mounted around. */}
            {(data.sector_card as Record<string, SectorCardPayload> | undefined)?.[liveTicker]
              && <SectorValuationCard
                   payload={(data.sector_card as Record<string, SectorCardPayload>)[liveTicker]}
                   dcfRange={dcfRange} />}
          </div>
          <div className="flex flex-col gap-2">
            {renderSection('power_law', 'Power Law', (
              <PowerLawRadar powerLaw={powerLaw} ticker={liveTicker} />
            ))}
            {renderSection('risk', 'Value Trap Audit', (
              <ValueTrapChecklist analysis={valueTrap} ticker={liveTicker} />
            ))}
            {/* Owner, 2026-11-27: also mounted in V2ReportView (mobile bypasses this JSX). */}
            <BalanceSheetRiskCard block={riskMetrics} />
            <RisksToRatingCard risks={decision?.risks_to_rating} fallbackLine={riskMetrics?.risk_line} />
            {/* Decision-inputs card (M2 D3) — replaces the investor persona
                panel retired with the committee. Shows the quantitative
                anchors + qualitative inputs the PM decided from. */}
            {renderSection('decision', 'Decision Inputs', (
              <DecisionInputsCard
                decisionInputs={decision?.decision_inputs}
                ticker={liveTicker}
                isRunning={isRunning}
              />
            ))}
          </div>
        </div>

        {/* ── Analysis ────────────────────────────────────────────────────── */}
        {/* Renders as soon as partial_data.industry_brief OR .deep_research */}
        {/* arrives via SSE (mid-run streaming). runId is only populated on */}
        {/* event: complete — previously gating here blocked mid-run display. */}
        <SectionAnchor
          id="analysis"
          label="Analysis"
          badge={sectionCompleted('analysis', phaseMap) ? <SectionCompleteBadge /> : null}
        />
        {(industryBrief || deepResearch) ? (
          <ResearchSummaryPanel
            runId={runId ?? ''}
            ticker={liveTicker}
            industryBrief={industryBrief}
            deepResearch={deepResearch}
            industryBriefContent={industryBrief
              ? <IndustryBriefPanel industryBrief={industryBrief} sector={sector} footnotes={briefFootnotes} />
              : undefined}
          />
        ) : (
          renderSection('analysis', 'Industry Intelligence Brief', <></>)
        )}
        {renderSection('intel', 'Intelligence Grid', (
          <IntelligenceGrid
            agentSignals={agentSignals}
            pipelineData={data as Record<string, unknown>}
            ticker={liveTicker}
          />
        ))}

        {/* ── Financials ──────────────────────────────────────────────────── */}
        <SectionAnchor
          id="financials"
          label="Financials"
          badge={sectionCompleted('financials', phaseMap) ? <SectionCompleteBadge /> : null}
        />
        {renderSection('financials', 'Financial Statements', (
          <div className="space-y-4">
            <FinancialStatements
              statements={data.financial_statements as FinancialStatementsPayload | undefined}
              ticker={liveTicker}
            />
            {/* P1-4 (owner, 2026-12-03): guidance track record; also mounted in V2ReportView (mobile). */}
            <GuidanceTrackCard track={(data.guidance_track as Record<string, GuidanceTrack> | undefined)?.[liveTicker]} />
            <FinancialsChart ticker={liveTicker} />
          </div>
        ))}
        {renderSection('citation', 'Citation Registry', (
          <CitationPanel data={data as Record<string, unknown>} ticker={liveTicker} />
        ))}

        {/* ── News (owner, 2026-10-04: its own tab) ───────────────────────── */}
        <SectionAnchor id="news" label="News" />
        {liveTicker ? <NewsPanel ticker={liveTicker}
          reportEvents={(data.freshness_delta as Record<string, import('@/lib/reportTypes').FreshnessDelta> | undefined)?.[liveTicker]?.events} /> : null}

        {/* ── Sources (P0-2, owner 2026-12-03): numbered as the markers beside figures and claims ── */}
        {sourcesReg?.items.length ? (<>
          <SectionAnchor id="sources" label="Sources" />
          <SourcesPanel />
        </>) : null}

        {/* Bottom padding */}
        <div className="h-16" />

      </div>

      {/* ── Collapsible progress log (bottom-right overlay) ──────────────────── */}
      <ProgressOverlay events={events} isRunning={isRunning} error={error}
                       clearRight={state === 'complete' && !!runId} />

      {/* ── Export (saved run only): Report (PDF) / Model (XLSX) ─────────── */}
      {state === 'complete' && runId && <ExportFab runId={runId} ticker={liveTicker} />}

    </div>
    </SourcesProvider>
  );
}

// ── Collapsible progress overlay ─────────────────────────────────────────────
function ProgressOverlay({
  events,
  isRunning,
  error,
  clearRight = false,
}: {
  events: ProgressEvent[];
  isRunning: boolean;
  error: string | null;
  /** Leave the bottom-right corner to the export button. */
  clearRight?: boolean;
}) {
  const [open, setOpen] = useState(true);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (open) bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [events.length, open]);

  // Deduplicate events — latest per phase
  const latestByPhase = new Map<string, ProgressEvent>();
  for (const ev of events) latestByPhase.set(ev.phase, ev);
  const deduped = Array.from(latestByPhase.values());

  if (deduped.length === 0 && !error) return null;

  return (
    <div className={`fixed bottom-4 ${clearRight ? 'right-24' : 'right-4'} z-40 w-80 shadow-xl rounded-lg border border-border bg-background/95 backdrop-blur text-xs`}>

      {/* Header */}
      <div
        className="flex items-center justify-between px-3 py-2 cursor-pointer select-none border-b border-border/50"
        onClick={() => setOpen(o => !o)}
      >
        <span className="font-semibold">
          {isRunning
            ? <span className="text-warning animate-pulse">Pipeline Running…</span>
            : error
            ? <span className="text-content-high">Pipeline Error</span>
            : <span className="text-content-high">Pipeline Complete</span>
          }
        </span>
        <span className="text-muted-foreground">{open ? '▼' : '▲'}</span>
      </div>

      {/* Log */}
      {open && (
        <ul className="max-h-64 overflow-y-auto p-2 space-y-0.5">
          {error && (
            <li className="p-2 bg-surface-2 border border-[var(--hairline)] rounded text-content-high text-xs">
              {error}
            </li>
          )}
          {deduped.map(ev => {
            const sl = ev.status.toLowerCase();
            const isDone =
              sl === 'done' ||
              ev.status.includes('| conviction') ||
              sl.includes('complete') ||
              sl.startsWith('quality score') ||
              sl.startsWith('✓') ||
              ev.status.startsWith('✓');
            const isErr = sl === 'error';

            // ── Milestone badges for specific phases ─────────────────────────
            // Each badge fires when the phase status contains a keyword,
            // confirming a key sub-task within that phase completed.
            const milestones: { label: string; hit: boolean }[] = [];
            if (ev.phase === 'edgar_hkex_resolver') {
              milestones.push({
                label: 'Annual Report',
                hit: sl.includes('annual report') || sl.includes('annual') || isDone,
              });
            }
            if (ev.phase === 'deep_research_agent') {
              milestones.push({
                label: 'DCF Calibration',
                hit: sl.includes('dcf calibration') || sl.includes('dcf') || isDone,
              });
            }

            return (
            <li key={ev.phase} className="flex items-start gap-1.5 px-1 py-0.5 rounded hover:bg-muted/30">
              <span className={`mt-0.5 font-bold w-3 shrink-0 ${
                isDone ? 'text-content-high' : isErr ? 'text-content-high' : 'text-warning animate-pulse'
              }`}>
                {isDone ? '✓' : isErr ? '✗' : '…'}
              </span>
              <span className="flex-1 min-w-0">
                <span className="font-medium">{phaseLabel(ev.phase)}</span>
                {' '}
                <span className="text-muted-foreground">{ev.summary || ev.status}</span>
                {/* Milestone keyword badges */}
                {milestones.length > 0 && (
                  <span className="flex flex-wrap gap-1 mt-0.5">
                    {milestones.map(m => (
                      <span
                        key={m.label}
                        className={`inline-flex items-center gap-0.5 text-xs font-semibold px-1.5 py-0.5 rounded-full ${
                          m.hit
                            ? 'bg-surface-2 text-content-high'
                            : 'bg-muted/60 text-muted-foreground/50'
                        }`}
                      >
                        {m.hit ? '✓' : '○'} {m.label}
                      </span>
                    ))}
                  </span>
                )}
              </span>
            </li>
          ); })}
          {isRunning && deduped.length === 0 && (
            <li className="text-muted-foreground/60 px-1 py-0.5">Waiting for first update…</li>
          )}
          <div ref={bottomRef} />
        </ul>
      )}
    </div>
  );
}
