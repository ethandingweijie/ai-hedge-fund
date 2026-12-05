/**
 * The visible area above the on-screen keyboard (owner, 2026-12-05).
 *
 * iOS does not shrink the page when the keyboard opens: it scrolls the whole page up so the focused box stays in
 * view, which pushed the landing greeting and Popular tape off the top. While the keyboard is open this returns the
 * visual viewport's top and height, so the landing can pin itself to exactly that area and keep its content centred
 * above the composer (as the Claude app does). Returns null when no keyboard is showing.
 */
import { useEffect, useState } from 'react';

export type KeyboardViewport = { top: number; height: number } | null;

const KEYBOARD_MIN_PX = 120;   // smaller differences are browser chrome (URL bar), not a keyboard

export function useKeyboardViewport(): KeyboardViewport {
  const [vp, setVp] = useState<KeyboardViewport>(null);
  useEffect(() => {
    const vv = typeof window !== 'undefined' ? window.visualViewport : null;
    if (!vv) return;
    const update = () => {
      const open = window.innerHeight - vv.height > KEYBOARD_MIN_PX;
      setVp(open ? { top: vv.offsetTop, height: vv.height } : null);
    };
    update();
    vv.addEventListener('resize', update);
    vv.addEventListener('scroll', update);
    return () => {
      vv.removeEventListener('resize', update);
      vv.removeEventListener('scroll', update);
    };
  }, []);
  return vp;
}
