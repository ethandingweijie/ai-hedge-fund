/**
 * Consent screen for the MCP connector's OAuth sign-in (owner, 2026-12-04). Claude or ChatGPT sends the browser to
 * the backend's /oauth/authorize, which validates the request and lands here with ?request=<id>. The signed-in user
 * allows or declines; the backend answers with the client's redirect URL and the browser goes there.
 * Monochrome per lib/semanticColors.ts.
 */
import { useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { Check, Plug, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useAuth } from '@/contexts/auth-context';
import { decideOAuthRequest, getOAuthRequest, type OAuthRequestInfo } from '@/lib/mcpApi';

export const OAUTH_RETURN_KEY = 'oauth_connect_return';

export default function ConnectAuthorizePage() {
  const { t } = useI18n();
  const { user } = useAuth();
  const location = useLocation();
  const requestId = new URLSearchParams(location.search).get('request') || '';
  const [info, setInfo] = useState<OAuthRequestInfo | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<'allow' | 'deny' | null>(null);

  useEffect(() => {
    // Signed in by now; the stored return path (for sign-ins that leave the page) has done its job.
    try { sessionStorage.removeItem(OAUTH_RETURN_KEY); } catch { /* storage blocked */ }
    if (!requestId) { setErr(t('This link is missing its sign-in request.')); return; }
    getOAuthRequest(requestId).then(setInfo).catch((e) => setErr(e instanceof Error ? e.message : String(e)));
  }, [requestId, t]);

  const decide = async (approve: boolean) => {
    setBusy(approve ? 'allow' : 'deny'); setErr(null);
    try {
      const { redirect } = await decideOAuthRequest(requestId, approve);
      window.location.assign(redirect);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setBusy(null);
    }
  };

  return (
    <div className="max-w-md mx-auto px-4 py-10">
      <div className="rounded-xl border border-border bg-card p-5 space-y-5">
        <div className="flex items-start gap-3">
          <Plug size={20} strokeWidth={1.8} className="mt-0.5 text-muted-foreground shrink-0" />
          <div className="min-w-0">
            <h1 className="text-base font-semibold text-foreground">
              {info ? `${t('Allow')} ${info.client_name} ${t('to read your research?')}` : t('Connect an assistant')}
            </h1>
            {info?.redirect_host && (
              <p className="text-xs text-muted-foreground mt-0.5">{t('You will return to')} {info.redirect_host}</p>
            )}
            {user?.email && <p className="text-xs text-muted-foreground">{t('Signed in as')} {user.email}</p>}
          </div>
        </div>

        {info && (
          <>
            <div className="space-y-1.5">
              <p className="text-xs font-semibold text-muted-foreground/60">{t('It will be able to')}</p>
              <ul className="space-y-1.5">
                {info.access.map((a) => (
                  <li key={a} className="flex gap-2 text-sm text-foreground"><Check size={14} className="mt-0.5 shrink-0" />{t(a)}</li>
                ))}
              </ul>
            </div>
            <div className="space-y-1.5">
              <p className="text-xs font-semibold text-muted-foreground/60">{t('It will never')}</p>
              <ul className="space-y-1.5">
                {info.never.map((a) => (
                  <li key={a} className="flex gap-2 text-sm text-muted-foreground"><X size={14} className="mt-0.5 shrink-0" />{t(a)}</li>
                ))}
              </ul>
            </div>
            <p className="text-xs text-muted-foreground leading-relaxed">
              {t('Disconnect at any time in Menu > Connections. Not investment advice.')}
            </p>
            <div className="flex gap-2 justify-end">
              <button type="button" onClick={() => decide(false)} disabled={busy !== null}
                      className="h-9 px-4 rounded-full text-sm font-semibold border border-border hover:bg-muted disabled:opacity-40">
                {busy === 'deny' ? t('Declining…') : t('Decline')}
              </button>
              <button type="button" onClick={() => decide(true)} disabled={busy !== null}
                      className="h-9 px-4 rounded-full text-sm font-semibold bg-primary text-primary-foreground disabled:opacity-40">
                {busy === 'allow' ? t('Connecting…') : t('Allow')}
              </button>
            </div>
          </>
        )}
        {!info && !err && <p className="text-sm text-muted-foreground">{t('Loading…')}</p>}
        {err && <p className="text-sm font-semibold text-foreground">{err}</p>}
      </div>
    </div>
  );
}
