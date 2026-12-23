import { HashRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { Toaster } from 'sonner';
import { ReportPage } from './pages/ReportPage';
import { ReportViewPage } from './pages/ReportViewPage';
import { HistoryPage } from './pages/HistoryPage';
import { ScreenerPage } from './pages/ScreenerPage';
import { WatchlistPage } from './pages/WatchlistPage';
import { NewsPage } from '@/pages/NewsPage';
import { CalendarPage } from '@/pages/CalendarPage';
import { DiscussPage } from './pages/DiscussPage';
import { TickerChatPage } from './pages/TickerChatPage';
import { ResearchIdeasPage } from './pages/ResearchIdeasPage';
import { SW46Page } from './pages/SW46Page';
import { HK50Page } from './pages/HK50Page';
import { ComplacencyPage } from './pages/ComplacencyPage';
import { MomentumPage } from './pages/MomentumPage';
import { FundFlowPage } from './pages/FundFlowPage';
import { HundredQPage } from './pages/HundredQPage';
import { IdeaOfTheDayPage } from './pages/IdeaOfTheDayPage';
import { ShortlistedIdeasPage } from './pages/ShortlistedIdeasPage';
import { PricingPage } from './pages/PricingPage';
import { LegalPage } from './pages/LegalPage';
import MethodologyPage from './pages/MethodologyPage';
import ConnectAuthorizePage, { OAUTH_RETURN_KEY } from './pages/ConnectAuthorizePage';
import { ConnectGuidePage } from './pages/ConnectGuidePage';
import { ConnectionsPage } from './pages/ConnectionsPage';
import { PortfolioPage } from './pages/PortfolioPage';
import { NotificationsPage } from './pages/NotificationsPage';
import { OwnerConsolePage } from './pages/OwnerConsolePage';
import { LoginPage } from './pages/LoginPage';
import { RoboStrategyPage } from './pages/RoboStrategyPage';
import { MenuPage } from './pages/MenuPage';
import { ModelAccuracyPage } from './pages/ModelAccuracyPage';
import { CoveragePage } from './pages/CoveragePage';
import { ComparePage } from './pages/ComparePage';
import { EtfPage } from './pages/EtfPage';
import { ActiveRunProvider } from './contexts/active-run-context';
import { ThemeProvider } from './contexts/theme-context';
import { LanguageProvider } from './i18n/LanguageProvider';
import { AuthProvider, useAuth } from './contexts/auth-context';
import { LayoutModeProvider } from './contexts/layout-mode-context';
import { AppShell } from './components/AppShell';

/** Redirect to /login if not authenticated */
function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) return null; // wait for auth check
  // `from` brings the user back to the page they asked for after sign-in (e.g. a covered report linked from the
  // public Coverage page, owner 2026-12-03); LoginPage falls back to /report without it.
  if (!user) {
    const from = location.pathname + location.search;
    // An assistant's OAuth sign-in (owner 2026-12-04) must survive a sign-in that leaves the page and loses
    // router state; LoginPage falls back to this.
    if (location.pathname.startsWith('/connect/')) {
      try { sessionStorage.setItem(OAUTH_RETURN_KEY, from); } catch { /* storage blocked */ }
    }
    return <Navigate to="/login" replace state={{ from }} />;
  }
  return <>{children}</>;
}

export default function App() {
  return (
    <LanguageProvider>
    <ThemeProvider>
    <AuthProvider>
    <ActiveRunProvider>
    <LayoutModeProvider>
    <HashRouter>
      {/* Global toast mount point — one per app, so toast.success()/.error()
          from any page (Screener, History, Report, etc.) renders consistently.
          Previously only ReportPage mounted a Toaster, so toasts from other
          pages silently no-oped. */}
      {/* Offset must clear the iOS time/signal/battery bar in PWA mode.
          Previous value (safe-area-inset-top + 32px) wasn't enough on iPhones
          with Dynamic Island (54-59px inset) AND in Safari-tab mode where
          env() returns 0. Bumped to 80px which gives:
            • Safari tab (env=0):           80px from top — well clear of 20px status bar
            • PWA on notched iPhone:        ~124px from top — clear of 44px notch
            • PWA on Dynamic Island device: ~134px from top — clear of 54-59px island
          Slightly far down for desktop browsers, acceptable tradeoff for
          mobile-first audience. */}
      <Toaster
        position="top-right"
        richColors
        closeButton
        expand
        visibleToasts={6}
        offset="calc(env(safe-area-inset-top, 0px) + 80px)"
      />
      <AppShell>
        <Routes>
          <Route path="/login" element={<LoginPage />} />

          {/* All routes require authentication */}
          <Route path="/report" element={<RequireAuth><ReportPage /></RequireAuth>} />
          {/* Public (P0-3, 2026-12-03): a signed-out visitor may read a covered (system) report; the server
              serves signed-out callers system runs only (auth_gate.PUBLIC_READ_PATTERNS, billing.FREE_TIER). */}
          <Route path="/report/:runId" element={<ReportViewPage />} />
          <Route path="/history" element={<RequireAuth><HistoryPage /></RequireAuth>} />
          {/* Compare stored reports from the landing search (2026-12-04): reads finished reports only, never runs. */}
          {/* Public (owner, 2026-12-04): signed out, the server compares system (covered) reports only. */}
          <Route path="/compare" element={<ComparePage />} />
          <Route path="/etf/:ticker" element={<RequireAuth><EtfPage /></RequireAuth>} />
          <Route path="/screener" element={<RequireAuth><ScreenerPage /></RequireAuth>} />
          <Route path="/watchlist" element={<RequireAuth><WatchlistPage /></RequireAuth>} />
          <Route path="/news" element={<RequireAuth><NewsPage /></RequireAuth>} />
          <Route path="/calendar" element={<RequireAuth><CalendarPage /></RequireAuth>} />
          <Route path="/portfolio" element={<RequireAuth><PortfolioPage /></RequireAuth>} />
          <Route path="/notifications" element={<RequireAuth><NotificationsPage /></RequireAuth>} />
          <Route path="/owner" element={<RequireAuth><OwnerConsolePage /></RequireAuth>} />
          <Route path="/model-accuracy" element={<RequireAuth><ModelAccuracyPage /></RequireAuth>} />
          <Route path="/discuss" element={<RequireAuth><DiscussPage /></RequireAuth>} />
          <Route path="/discuss/:ticker" element={<RequireAuth><TickerChatPage /></RequireAuth>} />
          <Route path="/robo-strategy" element={<RequireAuth><RoboStrategyPage /></RequireAuth>} />
          <Route path="/research-ideas" element={<RequireAuth><ResearchIdeasPage /></RequireAuth>} />
          <Route path="/research-ideas/sw46" element={<RequireAuth><SW46Page /></RequireAuth>} />
          <Route path="/research-ideas/hk50" element={<RequireAuth><HK50Page /></RequireAuth>} />
          <Route path="/research-ideas/complacency" element={<RequireAuth><ComplacencyPage /></RequireAuth>} />
          <Route path="/research-ideas/momentum" element={<RequireAuth><MomentumPage /></RequireAuth>} />
          <Route path="/research-ideas/fundflow" element={<RequireAuth><FundFlowPage /></RequireAuth>} />
          <Route path="/research-ideas/hundred-q" element={<RequireAuth><HundredQPage /></RequireAuth>} />
          <Route path="/research-ideas/idea-of-the-day/:ideaId" element={<RequireAuth><IdeaOfTheDayPage /></RequireAuth>} />
          <Route path="/research-ideas/shortlist" element={<RequireAuth><ShortlistedIdeasPage /></RequireAuth>} />
          <Route path="/pricing" element={<PricingPage />} />
          {/* Covered universe (owner, 2026-12-03): public list of ready reports; opening one asks for a sign-in. */}
          <Route path="/coverage" element={<CoveragePage />} />
          {/* Terms / Privacy / Refunds: public, readable before sign-in (owner, 2026-11-28). */}
          <Route path="/legal/:doc" element={<LegalPage />} />
          <Route path="/methodology" element={<MethodologyPage />} />
          <Route path="/connect" element={<ConnectGuidePage />} />
          <Route path="/connect/authorize" element={<RequireAuth><ConnectAuthorizePage /></RequireAuth>} />
          <Route path="/connections" element={<RequireAuth><ConnectionsPage /></RequireAuth>} />
          <Route path="/menu" element={<RequireAuth><MenuPage /></RequireAuth>} />

          {/* Default: redirect to login (will redirect to /report after auth) */}
          <Route path="*" element={<Navigate to="/login" replace />} />
        </Routes>
      </AppShell>
    </HashRouter>
    </LayoutModeProvider>
    </ActiveRunProvider>
    </AuthProvider>
    </ThemeProvider>
    </LanguageProvider>
  );
}
