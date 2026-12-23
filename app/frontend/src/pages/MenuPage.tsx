/**
 * MenuPage.tsx
 * ============
 * Full-page menu opened from the floating avatar (top-right) in the mobile
 * shell. Replaces the old hamburger drawer: it's a route, not an overlay, so
 * back-swipe / back-button are native and there's no z-index fight with the
 * toaster (the hamburger used to sit at z-10000 purely to outrank it).
 *
 * Sectioned by intent — workflow first, identity chrome last:
 *   ANALYZE     New Analysis + recent runs
 *   EXPLORE     the core set (History, Screener, Watchlist, News, Portfolio)
 *   MORE TOOLS  folded: Current Analysis and the rest of nav-config's 'more' group
 *   PREFERENCES theme, layout mode, sign out
 *
 * Mounted in both shells (desktop reaches it via direct URL); the desktop
 * sidebar already surfaces the same items, so this page is mostly the mobile
 * surface.
 */
import { useEffect, useState } from 'react';
import {
  ChevronLeft, ChevronDown, Plus, BarChart2, MessageSquare, Zap, LogOut,
  Sun, Moon, Monitor, User, PieChart, BookMarked, Newspaper, FileText, Trash2, Plug, type LucideIcon,
} from 'lucide-react';
import { deleteAccount } from '@/lib/api';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '@/contexts/auth-context';
import { useTheme, type Theme } from '@/contexts/theme-context';
import { getHistory } from '@/lib/api';
import { parseBackendIso } from '@/lib/utils';
import type { RunSummary } from '@/lib/reportTypes';
import { NAV_ITEMS, useAppNav, MORE_GROUP_LABEL, MORE_GROUP_HINT, MORE_OPEN_KEY } from '@/components/nav-config';
import { LanguageToggle } from '@/components/LanguageToggle';
import { LayoutModeToggle } from '@/components/LayoutModeToggle';
import { actionTone } from '@/lib/semanticColors';
import { useI18n } from '@/i18n';


const THEMES: { value: Theme; icon: typeof Sun; label: string }[] = [
  { value: 'light', icon: Sun,     label: 'Light' },
  { value: 'dark',  icon: Moon,    label: 'Dark'  },
  { value: 'auto',  icon: Monitor, label: 'Auto'  },
];

function SectionLabel({ children }: { children: React.ReactNode }) {
  const { t } = useI18n();
  return (
    <p className="text-[15px] font-semibold text-muted-foreground px-1 mb-1">
      {typeof children === 'string' ? t(children) : children}
    </p>
  );
}

/** One section = a flat list (owner, 2026-12-07: like the Uber account menu — large type, generous rows, no card chrome). */
function Card({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex flex-col">
      {children}
    </div>
  );
}

/** PDPA self-service deletion: a typed confirmation, then DELETE /auth/me. */
function DeleteAccountRow({ onDeleted }: { onDeleted: () => void }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!open) return <Row icon={Trash2} label="Delete account" muted onClick={() => setOpen(true)} />;
  const go = async () => {
    setBusy(true); setErr(null);
    try { await deleteAccount(); onDeleted(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); setBusy(false); }
  };
  return (
    <div className="px-1 py-4 space-y-2">
      <p className="text-sm font-semibold text-foreground">{t('Delete your account?')}</p>
      <p className="text-xs text-muted-foreground leading-relaxed">
        {t('This permanently erases your profile, holdings, watchlist, chat posts, saved scenarios and your reports. Billing records are kept for five years as the law requires. This cannot be undone.')}
      </p>
      <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={t('Type DELETE to confirm')}
             className="w-full h-9 px-3 text-sm rounded-md bg-card border border-border focus:outline-none focus:border-foreground" />
      {err && <p className="text-xs text-foreground">{err}</p>}
      <div className="flex gap-2">
        <button type="button" onClick={() => { setOpen(false); setTyped(''); setErr(null); }}
                className="h-8 px-3 rounded-full text-xs font-semibold border border-border">{t('Cancel')}</button>
        <button type="button" disabled={typed.trim() !== 'DELETE' || busy} onClick={go}
                className="h-8 px-3 rounded-full text-xs font-semibold bg-primary text-primary-foreground disabled:opacity-40">
          {busy ? t('Deleting…') : t('Delete permanently')}
        </button>
      </div>
    </div>
  );
}

function Row({ icon: Icon, label, onClick, muted = false }: {
  icon: LucideIcon;
  label: string;
  onClick: () => void;
  muted?: boolean;
}) {
  const { t } = useI18n();
  return (
    <button
      onClick={onClick}
      className="w-full flex items-center gap-5 px-1 py-4 min-h-[60px] text-left rounded-lg hover:bg-muted/60 transition-colors"
    >
      <Icon size={24} strokeWidth={1.7} className={muted ? 'text-muted-foreground' : 'text-foreground'} />
      <span className={`text-[19px] leading-6 font-medium ${muted ? 'text-muted-foreground' : 'text-foreground'}`}>{t(label)}</span>
    </button>
  );
}

export function MenuPage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const { theme, setTheme } = useTheme();
  const handleNav = useAppNav();
  const [recentRuns, setRecentRuns] = useState<RunSummary[]>([]);

  useEffect(() => {
    // Privacy (owner, 2026-12-09): the list belongs to the signed-in account -- refetch when it changes, empty when
    // signed out, and drop a response that arrives after the account changed.
    setRecentRuns([]);
    if (!user) return;
    let live = true;
    // One row per ticker: re-runs of the same name collapse to the latest.
    getHistory({ page: 1, page_size: 20 })
      .then((res) => {
        if (!live) return;
        const seen = new Set<string>();
        setRecentRuns(res.items.filter((r) => !seen.has(r.ticker) && !!seen.add(r.ticker)).slice(0, 5));
      })
      .catch(() => {});
    return () => { live = false; };
  }, [user?.id]);

  // The two ReportPage entry points and the long-tail destinations live in
  // NAV_ITEMS; look them up by stable keys (action / path), not labels.
  const byAction = (a: 'new' | 'resume') => NAV_ITEMS.find((i) => i.action === a)!;
  const byPath = (p: string) => NAV_ITEMS.find((i) => i.path === p)!;

  // Shares the sidebar's open/closed preference.
  const [moreOpen, setMoreOpen] = useState(() => {
    try { return localStorage.getItem(MORE_OPEN_KEY) === '1'; } catch { return false; }
  });
  const toggleMore = () => {
    const next = !moreOpen;
    setMoreOpen(next);
    try { localStorage.setItem(MORE_OPEN_KEY, next ? '1' : '0'); } catch { /* private mode */ }
  };

  const initial =(user?.name ?? user?.email ?? '?')[0]?.toUpperCase() ?? '?';

  return (
    <div className="min-h-full bg-background ui-flat">
      {/* Owner, 2026-12-07: like the Uber account menu, the name sits at the very top beside the floating bell/avatar
          (pr-28 keeps it clear of them on a phone), with the Back button below it. On a phone the name stays pinned
          at the top while the menu scrolls under it (owner, 2026-12-07); it is a direct child of the page column so
          sticky holds for the whole scroll, with an opaque background and the safe-area inset inside it. */}
      <div className="mx-auto w-full max-w-3xl px-4 md:px-8 pb-32 md:pb-10 space-y-9">
        {/* Identity header */}
        <div className="sticky top-0 z-40 -mx-4 px-4 pb-3 bg-background md:static md:mx-0 md:px-0 md:pb-0"
             style={{ paddingTop: 'calc(env(safe-area-inset-top, 0px) + 12px)' }}>
          <div className="flex items-center gap-4 pr-28 md:pr-0 min-h-[44px]">
            {user?.avatar_url ? (
              <img src={user.avatar_url} alt="" className="hidden md:block w-16 h-16 rounded-full object-cover" />
            ) : (
              <div className="hidden md:flex w-16 h-16 rounded-full bg-muted items-center justify-center text-2xl font-bold text-foreground">
                {initial}
              </div>
            )}
            <div className="min-w-0">
              <p className="text-[30px] leading-9 font-bold tracking-tight text-foreground truncate">{user?.name ?? 'Guest'}</p>
            </div>
          </div>
        </div>

        <div className="-mt-7 md:-mt-4">
          <button
            onClick={() => navigate(-1)}
            aria-label={t('Back')}
            className="w-11 h-11 rounded-full flex items-center justify-center border border-border/70 bg-card shadow-sm hover:bg-muted transition-colors"
          >
            <ChevronLeft size={20} className="text-foreground" />
          </button>
        </div>

        <section>
          <SectionLabel>Analyze</SectionLabel>
          <Card>
            <Row icon={Plus} label="New Analysis" onClick={() => handleNav(byAction('new'))} />
            {recentRuns.length > 0 && (
              <div className="pt-2 pb-1">
                <p className="text-[15px] font-semibold text-muted-foreground px-1 mb-1">{t('Recent')}</p>
                <div className="flex flex-col">
                  {recentRuns.map((run) => (
                    <button
                      key={run.run_id}
                      onClick={() => navigate(`/report/${run.run_id}`)}
                      className="w-full flex items-center gap-3 px-1 py-3.5 min-h-[56px] rounded-lg hover:bg-muted/60 transition-colors text-left"
                    >
                      <span className="font-mono text-[17px] font-bold text-foreground min-w-[80px]">{run.ticker}</span>
                      {run.final_action && (
                        <span className={`text-sm px-2 py-1 rounded-md font-bold leading-none ${actionTone(run.final_action)}`}>
                          {t(run.final_action.charAt(0) + run.final_action.slice(1).toLowerCase())}
                        </span>
                      )}
                      <span className="ml-auto text-[15px] text-muted-foreground">
                        {parseBackendIso(run.run_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </Card>
        </section>

        <section>
          <SectionLabel>Explore</SectionLabel>
          <Card>
            {/* Watchlist and News are in NAV_ITEMS and therefore in the desktop
                sidebar, but this menu and FloatingNavBar each carry their own
                list, so neither appeared on mobile at all — Watchlist was
                reachable only by typing the URL. Looked up byPath so they stay
                tied to the same nav definitions the sidebar uses. */}
            {/* The landing screen has no bottom tab bar (owner, 2026-12-05), so its destinations are here too. */}
            {/* Core set (nav-config groups, readiness item 4): the beginner journey. */}
            <Row icon={byPath('/history').icon} label="History" onClick={() => handleNav(byPath('/history'))} />
            <Row icon={byPath('/screener').icon} label="Screener" onClick={() => handleNav(byPath('/screener'))} />
            <Row icon={BookMarked} label="Watchlist" onClick={() => handleNav(byPath('/watchlist'))} />
            <Row icon={Newspaper} label="News" onClick={() => handleNav(byPath('/news'))} />
            <Row icon={PieChart} label="Portfolio" onClick={() => handleNav(byPath('/portfolio'))} />
            <Row icon={Zap} label="Pricing" onClick={() => navigate('/pricing')} />
          </Card>
        </section>

        {/* "More tools": the rest of nav-config's 'more' group, folded so a beginner sees a short menu. */}
        <section>
          <button
            type="button"
            onClick={toggleMore}
            aria-expanded={moreOpen}
            className="w-full flex items-center gap-2 px-1 mb-1 text-left"
          >
            <span className="text-[15px] font-semibold text-muted-foreground">{t(MORE_GROUP_LABEL)}</span>
            <ChevronDown size={18} className={`text-muted-foreground transition-transform ${moreOpen ? '' : '-rotate-90'}`} />
          </button>
          {!moreOpen && (
            <p className="text-sm text-muted-foreground px-1">{t(MORE_GROUP_HINT)}</p>
          )}
          {moreOpen && (
            <Card>
              <Row icon={BarChart2} label="Current Analysis" onClick={() => handleNav(byAction('resume'))} />
              <Row icon={byPath('/coverage').icon} label="Coverage" onClick={() => handleNav(byPath('/coverage'))} />
              <Row icon={byPath('/calendar').icon} label="Earnings" onClick={() => handleNav(byPath('/calendar'))} />
              <Row icon={byPath('/research-ideas').icon} label="Research Ideas" onClick={() => handleNav(byPath('/research-ideas'))} />
              <Row icon={byPath('/robo-strategy').icon} label="Robo Strategy" onClick={() => handleNav(byPath('/robo-strategy'))} />
              <Row icon={MessageSquare} label="Discuss" onClick={() => handleNav(byPath('/discuss'))} />
              {/* Connections (owner, 2026-12-04): the Claude / ChatGPT connector opens on its own page. */}
              <Row icon={Plug} label="Connections" onClick={() => handleNav(byPath('/connections'))} />
              {user?.role === 'admin' && (
                <Row icon={byPath('/owner').icon} label="Owner Console" onClick={() => handleNav(byPath('/owner'))} />
              )}
              {user?.can_view_model_accuracy && (
                <Row
                  icon={byPath('/model-accuracy').icon}
                  label="Model Accuracy"
                  onClick={() => handleNav(byPath('/model-accuracy'))}
                />
              )}
            </Card>
          )}
        </section>

        <section>
          <SectionLabel>Preferences</SectionLabel>
          <Card>
            <div className="px-1 py-4">
              <p className="text-[15px] font-semibold text-muted-foreground mb-2">{t('Theme')}</p>
              <div className="flex gap-2">
                {THEMES.map(({ value, icon: Icon, label }) => (
                  <button
                    key={value}
                    onClick={() => setTheme(value)}
                    className={`flex-1 flex flex-col items-center gap-1.5 py-2.5 rounded-lg transition-colors
                      ${theme === value
                        ? 'bg-primary text-primary-foreground'
                        : 'bg-muted text-muted-foreground hover:text-foreground'
                      }`}
                  >
                    <Icon size={16} />
                    <span className="text-xs font-medium">{t(label)}</span>
                  </button>
                ))}
              </div>
            </div>
            <div className="px-1 py-4">
              <p className="text-[15px] font-semibold text-muted-foreground mb-2">{t('Layout')}</p>
              <LayoutModeToggle />
            </div>
            <div className="px-1 py-4">
              <p className="text-[15px] font-semibold text-muted-foreground mb-2">{t('Language')}</p>
              <LanguageToggle />
            </div>
            <Row icon={LogOut} label="Sign out" muted onClick={() => logout()} />
          </Card>
        </section>

        {/* Owner, 2026-11-28 (PDPA): legal documents and self-service account deletion. */}
        <section>
          <SectionLabel>Account</SectionLabel>
          <Card>
            <Row icon={FileText} label="Methodology & corrections" onClick={() => navigate('/methodology')} />
            <Row icon={FileText} label="Terms & Privacy" onClick={() => navigate('/legal/terms')} />
            <DeleteAccountRow onDeleted={() => logout()} />
          </Card>
        </section>

        {/* Fallback identity row for screen readers / empty states */}
        {!user && (
          <p className="text-xs text-muted-foreground flex items-center gap-2">
            <User size={14} /> {t('Not signed in.')}
          </p>
        )}
      </div>
    </div>
  );
}
