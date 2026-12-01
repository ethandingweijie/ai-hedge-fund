/**
 * NotificationBell — the bell with an unread badge (owner, 2026-12-02). Shared by the desktop sidebar header and the
 * mobile top bar; opens #/notifications. Polls the unread count every minute and when the tab regains focus.
 */
import { useCallback, useEffect, useState } from 'react';
import { Bell } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { getUnreadCount } from '@/lib/api';
import { refreshPushSubscription } from '@/lib/push';
import { useAuth } from '@/contexts/auth-context';
import { useI18n } from '@/i18n';

export function NotificationBell({ className = '', size = 18 }: { className?: string; size?: number }) {
  const { user } = useAuth();
  const navigate = useNavigate();
  const { t } = useI18n();
  const [unread, setUnread] = useState(0);

  const refresh = useCallback(() => {
    if (!user) return;
    getUnreadCount().then((r) => setUnread(r.unread)).catch(() => {});
  }, [user]);

  useEffect(() => {
    refresh();
    void refreshPushSubscription();
    const id = window.setInterval(refresh, 60_000);
    const onFocus = () => refresh();
    window.addEventListener('focus', onFocus);
    window.addEventListener('notifications:changed', onFocus);
    return () => {
      window.clearInterval(id);
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('notifications:changed', onFocus);
    };
  }, [refresh]);

  if (!user) return null;
  const label = unread > 0 ? t('Notifications ({n} unread)', { n: unread }) : t('Notifications');
  return (
    <button type="button" onClick={() => navigate('/notifications')} aria-label={label} title={label}
            className={`relative inline-flex items-center justify-center ${className}`}>
      <Bell size={size} />
      {unread > 0 && (
        <span className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 px-1 rounded-full bg-foreground text-background text-[10px] font-semibold leading-4 text-center tabular-nums">
          {unread > 99 ? '99+' : unread}
        </span>
      )}
    </button>
  );
}
