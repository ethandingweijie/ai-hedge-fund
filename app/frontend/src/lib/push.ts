/**
 * Web push on this browser (owner, 2026-12-02): register the service worker (public/sw.js), subscribe with the
 * server's VAPID key, and hand the subscription to the backend. Works on desktop Chrome/Edge/Firefox/Safari,
 * Android, and iPhone/iPad (iOS 16.4+) only once the app is added to the Home Screen.
 */
import { getPushConfig, savePushSubscription, removePushSubscription } from '@/lib/api';

export type PushSupport = 'supported' | 'ios-needs-home-screen' | 'native-app' | 'unsupported';

export function pushSupport(): PushSupport {
  if (typeof window === 'undefined') return 'unsupported';
  const cap = (window as unknown as { Capacitor?: { isNativePlatform?: () => boolean } }).Capacitor;
  if (cap?.isNativePlatform?.()) return 'native-app';
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const standalone = window.matchMedia?.('(display-mode: standalone)').matches
    || (navigator as unknown as { standalone?: boolean }).standalone === true;
  const apis = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  if (ios && !standalone) return 'ios-needs-home-screen';
  return apis ? 'supported' : 'unsupported';
}

function keyBytes(b64url: string): Uint8Array {
  const pad = '='.repeat((4 - (b64url.length % 4)) % 4);
  const raw = atob((b64url + pad).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

async function registration(): Promise<ServiceWorkerRegistration> {
  const existing = await navigator.serviceWorker.getRegistration('/');
  return existing ?? navigator.serviceWorker.register('/sw.js', { scope: '/' });
}

export async function currentSubscription(): Promise<PushSubscription | null> {
  if (pushSupport() !== 'supported') return null;
  const reg = await navigator.serviceWorker.getRegistration('/');
  return reg ? reg.pushManager.getSubscription() : null;
}

/** Ask permission (must run from a click), subscribe, and register this device with the server. */
export async function enablePush(): Promise<'on' | 'denied' | 'unavailable'> {
  if (pushSupport() !== 'supported') return 'unavailable';
  const cfg = await getPushConfig();
  if (!cfg.enabled || !cfg.public_key) return 'unavailable';
  const perm = await Notification.requestPermission();
  if (perm !== 'granted') return 'denied';
  const reg = await registration();
  await navigator.serviceWorker.ready;
  let sub = await reg.pushManager.getSubscription();
  if (!sub) {
    sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(cfg.public_key) as BufferSource });
  }
  const j = sub.toJSON() as { endpoint?: string; keys?: { p256dh?: string; auth?: string } };
  await savePushSubscription({ endpoint: j.endpoint ?? sub.endpoint, keys: { p256dh: j.keys?.p256dh ?? '', auth: j.keys?.auth ?? '' } });
  return 'on';
}

export async function disablePush(): Promise<void> {
  const sub = await currentSubscription();
  if (!sub) return;
  try { await removePushSubscription(sub.endpoint); } finally { await sub.unsubscribe(); }
}

/** Keep the server's copy fresh when permission is already granted (a browser may rotate the subscription). */
export async function refreshPushSubscription(): Promise<void> {
  try {
    if (pushSupport() !== 'supported' || Notification.permission !== 'granted') return;
    const sub = await currentSubscription();
    if (!sub) return;
    const j = sub.toJSON() as { endpoint?: string; keys?: { p256dh?: string; auth?: string } };
    await savePushSubscription({ endpoint: j.endpoint ?? sub.endpoint, keys: { p256dh: j.keys?.p256dh ?? '', auth: j.keys?.auth ?? '' } });
  } catch { /* best effort */ }
}
