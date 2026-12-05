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
    // Tallest visible height seen while no keyboard was up. Comparing with window.innerHeight alone missed the
    // keyboard on iPhones where innerHeight shrinks with it (home-screen app), so the page still scrolled away.
    let full = Math.max(vv.height, window.innerHeight);
    const update = () => {
      full = Math.max(full, vv.height);
      const open = full - vv.height > KEYBOARD_MIN_PX;
      if (open) window.scrollTo(0, 0);           // undo iOS's scroll-into-view; the landing re-pins below
      setVp(open ? { top: vv.offsetTop, height: vv.height } : null);
    };
    const onRotate = () => { full = 0; update(); };
    // Some browsers fire the event before the new height lands; read again on the next frame.
    const onChange = () => { update(); requestAnimationFrame(update); };
    update();
    vv.addEventListener('resize', onChange);
    vv.addEventListener('scroll', onChange);
    window.addEventListener('orientationchange', onRotate);
    window.addEventListener('resize', onChange);          // home-screen apps resize the window with the keyboard
    return () => {
      vv.removeEventListener('resize', onChange);
      vv.removeEventListener('scroll', onChange);
      window.removeEventListener('orientationchange', onRotate);
      window.removeEventListener('resize', onChange);
    };
  }, []);
  return vp;
}
