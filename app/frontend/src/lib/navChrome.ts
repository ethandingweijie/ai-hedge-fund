/**
 * Whether the floating bottom tab bar is shown (owner, 2026-12-05): the landing screen hides it, as the Claude app
 * keeps its home screen to a greeting and a composer. The five destinations stay one tap away in the avatar menu.
 */
import { useEffect, useSyncExternalStore } from 'react';

let hidden = false;
const listeners = new Set<() => void>();

function setHidden(v: boolean) {
  if (hidden === v) return;
  hidden = v;
  listeners.forEach((l) => l());
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => { listeners.delete(l); };
}

export function useNavHidden(): boolean {
  return useSyncExternalStore(subscribe, () => hidden, () => false);
}

/** Hide the bottom bar while `when` is true and the caller is mounted. */
export function useHideNav(when: boolean) {
  useEffect(() => {
    setHidden(when);
    return () => setHidden(false);
  }, [when]);
}
