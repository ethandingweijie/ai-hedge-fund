/**
 * NotificationsPage (owner, 2026-12-02): what is new on the companies you follow, and how you hear about it.
 *
 * The list is the user's centre (material filings on tickers in their watchlist, holdings, or with a report they
 * ran). The settings card switches web push on for THIS device, sets the threshold (high impact only, or high and
 * medium), and sends a test. iPhone users are told to add the app to the Home Screen first (Apple's rule).
 */
import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  getNotifications, markNotificationsRead, getPushConfig, getNotificationPrefs, putNotificationPrefs, sendTestPush,
  type AppNotification, type NotificationPrefs,
} from '@/lib/api';
import { currentSubscription, disablePush, enablePush, pushSupport } from '@/lib/push';
import { useI18n } from '@/i18n';

function when(iso: string): string {
  const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`);
  return isNaN(d.getTime()) ? iso.slice(0, 16) : d.toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

function PushCard({ onChanged }: { onChanged: () => void }) {
  const { t } = useI18n();
  const support = pushSupport();
  const [serverOn, setServerOn] = useState<boolean | null>(null);
  const [on, setOn] = useState(false);
  const [prefs, setPrefs] = useState<NotificationPrefs | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  useEffect(() => {
    // One retry: a request cut off by a navigation must not read as "push is unavailable".
    getPushConfig().then((c) => setServerOn(c.enabled))
      .catch(() => window.setTimeout(() => getPushConfig().then((c) => setServerOn(c.enabled)).catch(() => setServerOn(false)), 1500));
    getNotificationPrefs().then(setPrefs).catch(() => {});
    currentSubscription().then((s) => setOn(!!s && typeof Notification !== 'undefined' && Notification.permission === 'granted')).catch(() => {});
  }, []);

  const toggle = async () => {
    setBusy(true); setMsg(null);
    try {
      if (on) { await disablePush(); setOn(false); setMsg(t('Push alerts are off on this device.')); }
      else {
        const r = await enablePush();
        if (r === 'on') { setOn(true); setMsg(t('Push alerts are on for this device.')); }
        else if (r === 'denied') setMsg(t('Notifications are blocked for this site. Allow them in your browser settings, then try again.'));
        else setMsg(t('Push alerts are not available yet.'));
      }
    } catch { setMsg(t('Something went wrong. Please try again.')); }
    finally { setBusy(false); onChanged(); }
  };

  const setThreshold = async (v: 'high' | 'medium') => {
    try { setPrefs(await putNotificationPrefs({ push_min_severity: v })); } catch { /* keep */ }
  };

  const test = async () => {
    setBusy(true); setMsg(null);
    try {
      const r = await sendTestPush();
      setMsg(r.delivered > 0 ? t('Test sent. It should appear on this device in a few seconds.')
        : t('Test added to your notifications; no device received a push.'));
    } catch { setMsg(t('Something went wrong. Please try again.')); }
    finally { setBusy(false); onChanged(); }
  };

  let body: React.ReactNode;
  if (support === 'ios-needs-home-screen') {
    body = <p className="text-sm text-muted-foreground">{t('On iPhone and iPad, push alerts work once Equitable is on your Home Screen: tap Share, then "Add to Home Screen", open it from there, and come back to this page.')}</p>;
  } else if (support === 'native-app') {
    body = <p className="text-sm text-muted-foreground">{t('Push alerts for the app are coming. Your notifications are listed below.')}</p>;
  } else if (support === 'unsupported') {
    body = <p className="text-sm text-muted-foreground">{t('This browser does not support push alerts. Your notifications are listed below.')}</p>;
  } else if (serverOn === false) {
    body = <p className="text-sm text-muted-foreground">{t('Push alerts are not available yet. Your notifications are listed below.')}</p>;
  } else {
    body = (
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" onClick={toggle} disabled={busy || serverOn === null}
                  className={`h-8 px-4 rounded-full text-sm font-semibold ${on ? 'border border-border text-foreground' : 'bg-primary text-primary-foreground'}`}>
            {on ? t('Turn off on this device') : t('Turn on push alerts')}
          </button>
          {on && (
            <button type="button" onClick={test} disabled={busy} className="h-8 px-3 rounded-full border border-border text-sm text-foreground">
              {t('Send a test')}
            </button>
          )}
        </div>
        {prefs && (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted-foreground">{t('Push me for')}</span>
            {(['high', 'medium'] as const).map((v) => (
              <button key={v} type="button" onClick={() => setThreshold(v)} aria-pressed={prefs.push_min_severity === v}
                      className={`h-7 px-3 rounded-full border text-xs font-medium ${prefs.push_min_severity === v ? 'border-foreground text-foreground' : 'border-border text-muted-foreground'}`}>
                {v === 'high' ? t('High-impact filings only') : t('High and medium impact')}
              </button>
            ))}
          </div>
        )}
      </div>
    );
  }
  return (
    <section className="rounded-xl border border-border p-4 flex flex-col gap-2">
      <h2 className="text-sm font-semibold text-foreground">{t('Push alerts')}</h2>
      <p className="text-[13px] text-muted-foreground">{t('We alert you when a company in your watchlist, your holdings, or a report you ran files something material, such as results, a guidance change, a profit warning or a deal.')}</p>
      {body}
      {msg && <p className="text-[13px] text-foreground" role="status">{msg}</p>}
    </section>
  );
}

export function NotificationsPage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [items, setItems] = useState<AppNotification[] | null>(null);
  const [unread, setUnread] = useState(0);

  const load = useCallback(() => {
    getNotifications().then((r) => { setItems(r.items); setUnread(r.unread); }).catch(() => setItems([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const changed = () => { load(); window.dispatchEvent(new Event('notifications:changed')); };

  const open = async (n: AppNotification) => {
    if (!n.read_at) { try { await markNotificationsRead([n.id]); } catch { /* ignore */ } changed(); }
    const hash = (n.url || '').replace(/^\/?#/, '');
    if (hash) navigate(hash);
  };

  const readAll = async () => { try { await markNotificationsRead(); } catch { /* ignore */ } changed(); };

  return (
    <div className="mx-auto w-full max-w-2xl px-4 py-6 flex flex-col gap-4">
      {/* pr-28 keeps the heading clear of the mobile shell's fixed bell + avatar. */}
      <div className="flex flex-col gap-1 pr-28">
        <h1 className="text-xl font-semibold text-foreground">{t('Notifications')}</h1>
        {unread > 0 && (
          <button type="button" onClick={readAll} className="w-fit text-sm underline underline-offset-2 text-foreground">{t('Mark all as read')}</button>
        )}
      </div>
      <PushCard onChanged={changed} />
      {items === null ? (
        <p className="text-sm text-muted-foreground">{t('Loading…')}</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t('Nothing new yet. Material filings on the companies you follow will appear here.')}</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border rounded-xl border border-border">
          {items.map((n) => (
            <li key={n.id}>
              <button type="button" onClick={() => open(n)} className="w-full text-left px-4 py-3 flex gap-3 hover:bg-muted/50">
                <span aria-hidden className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${n.read_at ? 'bg-transparent' : 'bg-foreground'}`} />
                <span className="flex flex-col gap-0.5 min-w-0">
                  <span className={`text-sm ${n.read_at ? 'text-foreground/80' : 'font-semibold text-foreground'}`}>{n.title}</span>
                  {n.body && <span className="text-[13px] text-muted-foreground">{n.body}</span>}
                  <span className="text-xs text-muted-foreground">{when(n.created_at)}</span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <p className="text-xs text-muted-foreground">{t('Research notice: notifications are general information, not personal advice.')}</p>
    </div>
  );
}
