/**
 * FloatingNavBar.tsx
 * ==================
 * Common floating bottom bar, rendered on every authenticated screen in both
 * shells (mounted by MobileLayout / DesktopLayout). Replaces the old
 * home-page squircle grid: the five primary destinations are always one tap
 * away instead of only on the main page.
 *
 *   • mobile mode  — full-width floating pill aligned to the 430px phone frame
 *   • desktop mode — compact centred dock
 *
 * WhatsApp-style: big icons + labels, fully-rounded pill, capsule highlight on
 * the active tab, hugging the bottom edge above the iOS home indicator.
 * z-50: below the avatar button (z-10000).
 *
 * The History item shows a count badge for ongoing research runs (sourced
 * from ActiveRunContext — the same state that drives HistoryPage's Ongoing
 * cards), so a running analysis is visible from every screen.
 */
import { Filter, Newspaper, Microscope, PieChart, History } from 'lucide-react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { useActiveRun } from '@/contexts/active-run-context';
import { useI18n } from '@/i18n';
import { useNavHidden } from '@/lib/navChrome';

// The core set from nav-config (readiness item 4): the beginner journey. Research
// Ideas and Robo Strategy moved to the "More tools" group (menu page / sidebar).
const ITEMS = [
  { label: 'Screener',  icon: Filter,     path: '/screener' },
  { label: 'News',      icon: Newspaper,  path: '/news' },
  { label: 'Analysis',  icon: Microscope, path: '/report' },
  { label: 'Portfolio', icon: PieChart,   path: '/portfolio' },
  { label: 'History',   icon: History,    path: '/history' },
];

export function FloatingNavBar() {
  const { t } = useI18n();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { mode } = useLayoutMode();
  const { activeRuns } = useActiveRun();
  const ongoing = activeRuns.length;
  const navHidden = useNavHidden();
  if (navHidden) return null;          // landing screen: composer only (owner, 2026-12-05)

  return (
    <nav
      className={`fixed left-1/2 -translate-x-1/2 z-50 ${
        mode === 'mobile' ? 'w-[calc(100%-24px)] max-w-[406px]' : ''
      }`}
      style={{ bottom: 'calc(env(safe-area-inset-bottom, 0px) + 6px)' }}
    >
      <div
        className={`flex items-stretch justify-around rounded-full border border-border/60 bg-card/95 backdrop-blur-md
          shadow-[0_16px_40px_rgb(0_0_0/0.14),0_4px_12px_rgb(0_0_0/0.08)] py-2 ${
          mode === 'mobile' ? 'px-2' : 'px-3'
        }`}
      >
        {ITEMS.map(({ icon: Icon, label, path }) => {
          const active = pathname === path || pathname.startsWith(path + '/');
          return (
            <button
              key={path}
              type="button"
              onClick={() => navigate(path)}
              className={`flex flex-col items-center justify-center gap-1 rounded-full transition-colors ${
                mode === 'mobile' ? 'flex-1 py-1.5' : 'px-5 py-1.5'
              } ${
                active
                  ? 'text-brand bg-brand/10'
                  : 'text-muted-foreground hover:text-foreground hover:bg-muted/60'
              }`}
            >
              <span className="relative">
                <Icon size={24} strokeWidth={active ? 2.4 : 2} />
                {/* Ongoing-research count badge — right side of the History icon */}
                {path === '/history' && ongoing > 0 && (
                  <span
                    className="absolute -top-1.5 -right-2.5 min-w-[15px] h-[15px] px-[3px] rounded-full bg-primary text-primary-foreground text-xs font-bold leading-none flex items-center justify-center shadow-sm"
                    aria-label={`${ongoing} ongoing research run${ongoing === 1 ? '' : 's'}`}
                  >
                    {ongoing > 9 ? '9+' : ongoing}
                  </span>
                )}
              </span>
              <span className={`text-xs leading-none ${active ? 'font-semibold' : 'font-medium'}`}>{t(label)}</span>
            </button>
          );
        })}
      </div>
    </nav>
  );
}
