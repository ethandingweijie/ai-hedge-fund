/**
 * nav-config.ts
 * =============
 * Single source of truth for the primary navigation, shared by the mobile
 * menu page (MenuPage) and the desktop sidebar (DesktopSidebar) so the two
 * never drift apart.
 *
 * `useAppNav` encapsulates the two special-cased nav actions. These are keyed
 * off `NavItem.action` (NOT the display label) so the labels can be renamed
 * freely without breaking behavior:
 *   • action 'new'    → force-remounts ReportPage via a unique ?new=<ts>
 *                       query param (so clicking it while already on /report
 *                       still resets the page) + { fresh: true } router state.
 *   • action 'resume' → navigates to /report with { resume: true } so the
 *                       page restores the in-progress/last run instead of
 *                       starting fresh.
 *
 * "New Analysis" (action 'new') and "Current Analysis" (action 'resume') both
 * route to /report but mean different things; the distinct labels + `hint`
 * tooltips disambiguate them in the sidebar.
 */
import {
  Plus, BarChart2, Filter, BookMarked, Lightbulb, History, Wallet, MessageSquare, PieChart,
  Newspaper, Gauge, ShieldCheck, LibraryBig, Plug, CalendarDays, type LucideIcon } from 'lucide-react';
import { useNavigate } from 'react-router-dom';

export interface NavItem {
  label: string;
  icon: LucideIcon;
  path: string;
  /** Special ReportPage behavior, decoupled from the display label. */
  action?: 'new' | 'resume';
  /** Optional tooltip shown on hover (desktop sidebar). */
  hint?: string;
  /** Rendered only for sign-ins the server marks as allowed. The server
   *  enforces access regardless. */
  modelAccuracyOnly?: boolean;
  /** Owner console: rendered only for role=admin. The server enforces access regardless. */
  adminOnly?: boolean;
  /** 'more' = tucked behind the "More tools" disclosure; omitted = core set. */
  group?: 'more';
}

/**
 * Two groups (readiness item 4, 2026-12-09): a short CORE set for the beginner
 * journey, and a MORE group the sidebar and the menu page tuck behind a
 * "More tools" disclosure. Nothing is removed; every route stays reachable.
 *
 * Core = the loop a first-time user runs:
 *   analyse a stock (New Analysis) → read the reports (History) → find more
 *   names (Screener) → keep an eye on them (Watchlist, News) → see how their
 *   own holdings stand (Portfolio).
 * More = useful once that loop is familiar: the resume shortcut (History and
 * Recent already reach the same runs), the covered-company library, earnings
 * dates, research ideas, model portfolios, discussion, the Claude / ChatGPT
 * connector, and the restricted owner pages (still role-gated below).
 */
export const NAV_ITEMS: NavItem[] = [
  // ── Core ────────────────────────────────────────────────────────────────
  { label: 'New Analysis',     icon: Plus,       path: '/report',         action: 'new',    hint: 'Start a fresh ticker analysis from a blank form' },
  { label: 'History',          icon: History,    path: '/history'        },
  { label: 'Screener',         icon: Filter,     path: '/screener'       },
  { label: 'Watchlist',        icon: BookMarked, path: '/watchlist'      },
  { label: 'News',             icon: Newspaper,  path: '/news',           hint: 'Stories and filings across your holdings, watchlist or the covered companies, ranked' },
  { label: 'Portfolio',        icon: PieChart,   path: '/portfolio',     hint: 'Your holdings vs the system\'s latest valuation signals' },
  // ── More tools ──────────────────────────────────────────────────────────
  { label: 'Current Analysis', icon: BarChart2,  path: '/report',         action: 'resume', group: 'more', hint: 'Resume your in-progress or most recent analysis' },
  { label: 'Coverage',         icon: LibraryBig, path: '/coverage',       group: 'more', hint: 'Companies Equitable keeps a current report on' },
  { label: 'Earnings',         icon: CalendarDays, path: '/calendar',     group: 'more', hint: 'Results dates, consensus and what was reported' },
  { label: 'Research Ideas',   icon: Lightbulb,  path: '/research-ideas', group: 'more' },
  // Compliance (SG Financial Advisers Act): general model portfolios, never "personalised" advice.
  { label: 'Robo Strategy',    icon: Wallet,     path: '/robo-strategy',  group: 'more', hint: 'Model portfolio ideas by risk level' },
  { label: 'Discuss',          icon: MessageSquare, path: '/discuss',     group: 'more' },
  { label: 'Connections',      icon: Plug,       path: '/connections',    group: 'more', hint: 'Use Equitable research inside Claude or ChatGPT' },
  { label: 'Owner Console',    icon: ShieldCheck, path: '/owner',         group: 'more', adminOnly: true, hint: 'Steward proposals to approve, open issues and review holds' },
  { label: 'Model Accuracy',   icon: Gauge,      path: '/model-accuracy', group: 'more', modelAccuracyOnly: true, hint: 'How valuations turned out, and proposed corrections awaiting your approval' },
];

/** Label + hint of the disclosure that holds the 'more' group. */
export const MORE_GROUP_LABEL = 'More tools';
export const MORE_GROUP_HINT = 'Coverage, earnings, research ideas, model portfolios and more';
/** localStorage key for the disclosure's open state (shared by sidebar and menu page). */
export const MORE_OPEN_KEY = 'nav.moreOpen';

/** NAV_ITEMS minus restricted entries this sign-in may not open. */
export function visibleNavItems(user?: { can_view_model_accuracy?: boolean; role?: string } | null): NavItem[] {
  return NAV_ITEMS.filter((item) => (!item.modelAccuracyOnly || user?.can_view_model_accuracy === true)
    && (!item.adminOnly || user?.role === 'admin'));
}

/** Visible items split into the always-shown core set and the "More tools" group. */
export function groupedNavItems(user?: { can_view_model_accuracy?: boolean; role?: string } | null) {
  const items = visibleNavItems(user);
  return {
    core: items.filter((i) => i.group !== 'more'),
    more: items.filter((i) => i.group === 'more'),
  };
}

/**
 * Returns a `handleNav(item)` callback wired to react-router. Pass an optional
 * `onNavigate` (e.g. to close a drawer/menu) that fires before the navigation.
 */
export function useAppNav(onNavigate?: () => void) {
  const navigate = useNavigate();
  return (item: NavItem) => {
    onNavigate?.();
    const { path, action } = item;
    if (action === 'new') {
      // Unique query param forces React Router to remount ReportPage even if
      // we're already on /report.
      navigate(`${path}?new=${Date.now()}`, { state: { fresh: true } });
    } else if (action === 'resume') {
      navigate(path, { state: { resume: true } });
    } else {
      navigate(path);
    }
  };
}
