/**
 * DesktopSidebar.tsx
 * ==================
 * Persistent left navigation rail for the desktop / iPad shell. Reuses the
 * shared NAV_ITEMS + useAppNav (same nav semantics as the mobile drawer) and
 * the shared Theme / Layout-mode toggles. Shows the core set, with the rest
 * behind a "More tools" disclosure (see nav-config groups).
 *
 * Collapse behaviour: a chevron toggles between a full 240px rail (icon +
 * label + bottom settings cluster) and a 64px icon-only rail (icons + compact
 * single-button controls). State is owned by the parent (DesktopLayout) so it
 * can persist the preference.
 */
import { useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';
import {
  User, LogOut, Zap, Sun, Moon, Monitor, Smartphone,
  ChevronsLeft, ChevronsRight, ChevronDown, MoreHorizontal, FileText,
} from 'lucide-react';
import { useAuth } from '@/contexts/auth-context';
import { useTheme } from '@/contexts/theme-context';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { getHistory, getModelAccuracyBadge } from '@/lib/api';
import { parseBackendIso } from '@/lib/utils';
import type { RunSummary } from '@/lib/reportTypes';
import {
  groupedNavItems, useAppNav, MORE_GROUP_LABEL, MORE_GROUP_HINT, MORE_OPEN_KEY, type NavItem,
} from '@/components/nav-config';
import { LayoutModeToggle } from '@/components/LayoutModeToggle';
import { LanguageToggle } from '@/components/LanguageToggle';
import { ThemeToggle } from '@/components/ThemeToggle';
import { NotificationBell } from '@/components/notifications/NotificationBell';
import { EquitableMark } from '@/components/brand/EquitableMark';
import { actionTone } from '@/lib/semanticColors';
import { useI18n } from '@/i18n';


const THEME_ICON = { light: Sun, dark: Moon, auto: Monitor } as const;

interface DesktopSidebarProps {
  collapsed: boolean;
  onToggleCollapse: () => void;
}

export function DesktopSidebar({ collapsed, onToggleCollapse }: DesktopSidebarProps) {
  const { t } = useI18n();
  const { user, logout } = useAuth();
  const { theme, setTheme } = useTheme();
  const { toggle: toggleLayout } = useLayoutMode();
  const location = useLocation();
  const handleNav = useAppNav();
  const [recentRuns, setRecentRuns] = useState<RunSummary[]>([]);

  // Recent runs (mirrors the mobile drawer). Fetched once on mount; cheap and
  // gives the desktop rail a useful "jump back into a run" affordance.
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

  // The owner sees a count when a calibration proposal is ready for a decision.
  const [eligibleProposals, setEligibleProposals] = useState(0);
  useEffect(() => {
    if (!user?.can_view_model_accuracy) return;
    getModelAccuracyBadge()
      .then((res) => setEligibleProposals(res.eligible))
      .catch(() => {});
  }, [user?.can_view_model_accuracy]);

  const isActive = (item: NavItem) => {
    if (item.action === 'new') return false; // "New Analysis" never shows as active
    return location.pathname === item.path || location.pathname.startsWith(item.path + '/');
  };

  // Core set always shown; the "More tools" group opens on demand. The choice
  // persists, and the group is forced open while one of its pages is active
  // so the current location is never hidden.
  const nav = groupedNavItems(user);
  const [moreOpen, setMoreOpen] = useState(() => {
    try { return localStorage.getItem(MORE_OPEN_KEY) === '1'; } catch { return false; }
  });
  // 'resume' matches every /report page; it must not pin the group open there.
  const moreActive = nav.more.some((i) => i.action !== 'resume' && isActive(i));
  const showMore = moreOpen || moreActive;
  const toggleMore = () => {
    const next = !showMore;
    setMoreOpen(next);
    try { localStorage.setItem(MORE_OPEN_KEY, next ? '1' : '0'); } catch { /* private mode */ }
  };

  const renderItem = (item: NavItem) => {
    const { label, icon: Icon, hint } = item;
    const active = isActive(item);
    return (
      <button
        key={label}
        onClick={() => handleNav(item)}
        title={collapsed ? t(label) : (hint ? t(hint) : undefined)}
        className={`w-full flex items-center rounded-md transition-colors
          ${collapsed ? 'justify-center px-0 py-2.5' : 'gap-3 px-3 py-2'}
          ${active
            ? 'bg-primary/10 text-primary'
            : 'text-foreground/80 hover:bg-muted hover:text-foreground'
          }`}
      >
        <Icon size={18} strokeWidth={active ? 2.2 : 1.7} className={active ? 'text-primary shrink-0' : 'text-muted-foreground shrink-0'} />
        {!collapsed && <span className={`text-sm font-medium truncate ${active ? 'text-primary' : ''}`}>{t(label)}</span>}
        {!collapsed && item.path === '/model-accuracy' && eligibleProposals > 0 && (
          <span
            className="ml-auto text-xs font-bold leading-none px-1.5 py-0.5 rounded-full bg-foreground text-background"
            title={`${eligibleProposals} proposal(s) eligible for promotion`}
          >
            {eligibleProposals}
          </span>
        )}
      </button>
    );
  };

  const cycleTheme = () =>
    setTheme(theme === 'light' ? 'dark' : theme === 'dark' ? 'auto' : 'light');

  const ThemeIcon = THEME_ICON[theme];

  return (
    <aside
      className={`shrink-0 h-full flex flex-col border-r border-border bg-card/40
        transition-[width] duration-200 ${collapsed ? 'w-16' : 'w-60'}`}
    >
      {/* ── Header: logo + collapse toggle ─────────────────────────────────── */}
      <div className={`flex items-center border-b border-border h-14 ${collapsed ? 'justify-center px-0' : 'justify-between px-3'}`}>
        {!collapsed && (
          <a href="#/report" className="flex items-center gap-2 min-w-0">
            <EquitableMark size={28} className="shrink-0" />
            <span className="text-sm font-bold tracking-wide text-foreground truncate">Equitable</span>
          </a>
        )}
        {!collapsed && <NotificationBell className="ml-auto mr-1 p-1.5 rounded-md hover:bg-muted text-muted-foreground" />}
        <button
          onClick={onToggleCollapse}
          className="p-1.5 rounded-md hover:bg-muted text-muted-foreground"
          title={collapsed ? t('Expand sidebar') : t('Collapse sidebar')}
          aria-label={collapsed ? t('Expand sidebar') : t('Collapse sidebar')}
        >
          {collapsed ? <ChevronsRight size={18} /> : <ChevronsLeft size={18} />}
        </button>
      </div>

      {/* ── Nav items ──────────────────────────────────────────────────────── */}
      <nav className="flex-1 overflow-y-auto py-2 px-2 space-y-0.5">
        {nav.core.map(renderItem)}

        {/* "More tools" disclosure: the advanced group stays one click away. */}
        {nav.more.length > 0 && (
          <>
            <button
              type="button"
              onClick={toggleMore}
              aria-expanded={showMore}
              title={collapsed ? t(MORE_GROUP_LABEL) : t(MORE_GROUP_HINT)}
              className={`w-full flex items-center rounded-md transition-colors text-muted-foreground hover:bg-muted hover:text-foreground
                ${collapsed ? 'justify-center px-0 py-2.5' : 'gap-3 px-3 py-2 mt-1'}`}
            >
              {collapsed
                ? <MoreHorizontal size={18} strokeWidth={1.7} className="shrink-0" />
                : <ChevronDown size={18} strokeWidth={1.7} className={`shrink-0 transition-transform ${showMore ? '' : '-rotate-90'}`} />}
              {!collapsed && <span className="text-sm font-medium truncate">{t(MORE_GROUP_LABEL)}</span>}
            </button>
            {showMore && nav.more.map(renderItem)}
          </>
        )}

        {/* Recent runs — expanded only */}
        {!collapsed && recentRuns.length > 0 && (
          <div className="pt-3 mt-1 border-t border-border/60">
            <span className="block px-3 text-xs font-semibold text-muted-foreground/60 mb-1">{t('Recent')}</span>
            {recentRuns.map((run) => (
              <a
                key={run.run_id}
                href={`#/report/${run.run_id}`}
                className="w-full flex items-center gap-2 px-3 py-1.5 rounded-md hover:bg-muted transition-colors"
              >
                <span className="font-mono text-xs font-bold text-foreground min-w-[44px]">{run.ticker}</span>
                {run.final_action && (
                  <span className={`text-xs px-1.5 py-0.5 rounded font-bold leading-none ${actionTone(run.final_action)}`}>
                    {t(run.final_action.charAt(0) + run.final_action.slice(1).toLowerCase())}
                  </span>
                )}
                <span className="ml-auto text-xs text-muted-foreground/50 font-mono">
                  {parseBackendIso(run.run_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}
                </span>
              </a>
            ))}
          </div>
        )}
      </nav>

      {/* ── Bottom settings cluster ────────────────────────────────────────── */}
      <div className="border-t border-border">
        {collapsed ? (
          /* Compact icon-only controls when the rail is collapsed */
          <div className="flex flex-col items-center gap-1 py-2">
            <button
              onClick={toggleLayout}
              className="p-2 rounded-md hover:bg-muted text-muted-foreground"
              title={t('Switch to mobile layout')}
              aria-label={t('Switch to mobile layout')}
            >
              <Smartphone size={18} />
            </button>
            <button
              onClick={cycleTheme}
              className="p-2 rounded-md hover:bg-muted text-muted-foreground"
              title={`Theme: ${theme} (click to cycle)`}
              aria-label="Cycle theme"
            >
              <ThemeIcon size={18} />
            </button>
            <a
              href="#/pricing"
              className="p-2 rounded-md hover:bg-muted text-warning"
              title={t('Pricing')}
              aria-label={t('Pricing')}
            >
              <Zap size={18} />
            </a>
            {user && (
              <button
                onClick={logout}
                className="p-2 rounded-md hover:bg-muted text-muted-foreground"
                title={t('Sign out')}
                aria-label={t('Sign out')}
              >
                <LogOut size={18} />
              </button>
            )}
          </div>
        ) : (
          <>
            <div className="px-3 py-3 border-b border-border/60">
              <p className="text-xs font-semibold text-muted-foreground/60 mb-2">{t('Layout')}</p>
              <LayoutModeToggle />
            </div>
            <div className="px-3 py-3">
              <p className="text-xs font-semibold text-muted-foreground/60 mb-2">{t('Theme')}</p>
              <ThemeToggle />
            </div>
            <div className="px-3 py-3 border-t border-border/60">
              <p className="text-xs font-semibold text-muted-foreground/60 mb-2">{t('Language')}</p>
              <LanguageToggle />
            </div>
            <a
              href="#/pricing"
              className="flex items-center gap-3 px-3 py-2.5 hover:bg-muted transition-colors"
            >
              <Zap size={16} className="text-warning" />
              <span className="text-sm font-medium">{t('Pricing')}</span>
            </a>
            {/* Owner, 2026-11-28 (PDPA): Terms, Privacy, Refunds and account deletion live on the Menu page. */}
            <a
              href={user ? '#/menu' : '#/legal/terms'}
              className="flex items-center gap-3 px-3 py-2.5 hover:bg-muted transition-colors"
            >
              <FileText size={16} className="text-muted-foreground" />
              <span className="text-sm font-medium text-muted-foreground">{t('Account & legal')}</span>
            </a>
            {user && (
              <button
                onClick={logout}
                className="w-full flex items-center gap-3 px-3 py-2.5 hover:bg-muted transition-colors text-left"
              >
                <LogOut size={16} className="text-muted-foreground" />
                <span className="text-sm font-medium text-muted-foreground">{t('Sign out')}</span>
              </button>
            )}
            {user && (
              <div className="px-3 py-3 border-t border-border">
                <div className="flex items-center gap-2">
                  {user.avatar_url ? (
                    <img src={user.avatar_url} alt="" className="w-7 h-7 rounded-full object-cover shrink-0" />
                  ) : (
                    <div className="w-7 h-7 rounded-full bg-muted flex items-center justify-center shrink-0">
                      <User size={14} className="text-muted-foreground" />
                    </div>
                  )}
                  <div className="flex flex-col min-w-0">
                    <span className="text-xs font-medium truncate">{user.name ?? user.email}</span>
                    <span className="text-xs text-muted-foreground truncate">{user.email}</span>
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}
