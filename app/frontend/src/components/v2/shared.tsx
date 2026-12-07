/**
 * v2/shared.tsx — Shared UI kit for the reimagined Equitable UI
 *
 * Wise-inspired aesthetic: token-driven cream/forest palette, 1px borders,
 * Anthropic Serif (self-hosted, tabular numerics). Brand green reserved for
 * logo, primary CTAs, positive deltas, ongoing-run state, deep-research accents.
 *
 * Exports: Icons, Leaf, Divider, ActionPill, GradeChip, Delta, Card
 */

import React, { useRef, useState } from 'react';
import { actionTone, gradeTone } from '@/lib/semanticColors';
import { useI18n } from '@/i18n';
import { wordsFromAction } from '@/lib/ratingVocab';

// Resolves through the --brand token, so it tracks the theme (cobalt
// #2563EB light / #3B82F6 dark) and stays in step with `text-brand`.
// Valid in inline styles and SVG fill/stroke alike.
export const BRAND = 'hsl(var(--brand))';
/** Same accent at partial alpha, for washes and glows. */
export const brandAlpha = (a: number) => `hsl(var(--brand) / ${a})`;

/* ───────── Icons ───────── */
const I = (p: React.SVGProps<SVGSVGElement>) => (
  <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="currentColor"
       strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" {...p} />
);
export const Menu       = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/></I>;
export const X          = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></I>;
export const Search     = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></I>;
export const Filter     = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/></I>;
export const ArrowLeft  = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><line x1="19" y1="12" x2="5" y2="12"/><polyline points="12 19 5 12 12 5"/></I>;
export const ArrowUp    = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><line x1="12" y1="19" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/></I>;
export const ArrowDown  = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><line x1="12" y1="5" x2="12" y2="19"/><polyline points="19 12 12 19 5 12"/></I>;
export const Clock      = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></I>;
export const Sun        = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></I>;
export const Moon       = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></I>;
export const Monitor    = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></I>;
export const Zap        = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></I>;
export const LogOut     = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></I>;
export const ChevRight  = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><polyline points="9 18 15 12 9 6"/></I>;
export const Check      = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><polyline points="20 6 9 17 4 12"/></I>;
export const Sparkles   = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><path d="M12 2l1.9 5.7L19.6 9l-5.7 1.9L12 16l-1.9-5.7L4.4 9l5.7-1.3L12 2zM19 14l.7 2.1L22 17l-2.3.7L19 20l-.7-2.3L16 17l2.3-.9L19 14zM5 14l.7 2.1L8 17l-2.3.7L5 20l-.7-2.3L2 17l2.3-.9L5 14z"/></I>;
export const Scales     = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><path d="M6 3v18M18 3v18"/><path d="M3 9l3-6 3 6H3zM15 9l3-6 3 6h-6z"/><path d="M6 21h12"/></I>;
export const Shield     = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></I>;
export const Book       = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></I>;
export const ChevronDn  = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><polyline points="6 9 12 15 18 9"/></I>;
export const Brain      = (p: React.SVGProps<SVGSVGElement>) => (
  <I {...p}>
    <path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15A2.5 2.5 0 0 1 7 19.5a2.5 2.5 0 0 1-3-3 2.5 2.5 0 0 1-1-4.5 2.5 2.5 0 0 1 1-4.5 2.5 2.5 0 0 1 3-3A2.5 2.5 0 0 1 9.5 2z"/>
    <path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 5 0 2.5 2.5 0 0 0 3-3 2.5 2.5 0 0 0 1-4.5 2.5 2.5 0 0 0-1-4.5 2.5 2.5 0 0 0-3-3A2.5 2.5 0 0 0 14.5 2z"/>
  </I>
);
export const Users      = (p: React.SVGProps<SVGSVGElement>) => (
  <I {...p}>
    <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/>
    <circle cx="9" cy="7" r="4"/>
    <path d="M23 21v-2a4 4 0 0 0-3-3.87"/>
    <path d="M16 3.13a4 4 0 0 1 0 7.75"/>
  </I>
);
export const Star       = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></I>;
export const Plus       = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></I>;
export const Bookmark   = (p: React.SVGProps<SVGSVGElement>) => <I {...p}><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></I>;

/* ───────── Brand ───────── */
export function Leaf({ size = 22 }: { size?: number }) {
  return (
    <div
      className="rounded-[6px] flex items-center justify-center text-white font-extrabold"
      style={{
        backgroundColor: BRAND,
        width: size,
        height: size,
        fontSize: size * 0.65,
        lineHeight: 1,
        letterSpacing: '-0.04em',
      }}
    >
      e
    </div>
  );
}

/* ───────── Primitives ───────── */
export const Divider = ({ className = '' }: { className?: string }) =>
  <div className={`h-px bg-border/60 ${className}`} />;


export function ActionPill({ action, size = 'sm' }: { action?: string | null; size?: 'sm' | 'md' | 'lg' }) {
  const { t } = useI18n();
  // Owner, 2026-11-27: one vocabulary, Buy / Hold / Sell (a SHORT reads Sell, its detail on hover).
  const w = wordsFromAction(action);
  const base = actionTone(w?.toneKey ?? action);
  // 'md' is the menu's Recent-list pill (owner, 2026-12-07): History rows use the same.
  const sz = size === 'lg' ? 'text-xs px-2.5 py-1 font-semibold tracking-wide'
    : size === 'md' ? 'text-sm px-2 py-1 font-bold leading-none'
    : 'text-xs px-1.5 py-0.5 font-semibold tracking-wide';
  return (
    <span className={`inline-flex items-center rounded-md ${sz} ${base}`} title={w?.secondary ? t(w.secondary) : undefined}>
      {w ? t(w.primary) : action ? t(action.toUpperCase()) : '—'}
    </span>
  );
}


export function GradeChip({ grade, label, tooltip, size = 'sm' }: { grade?: string | null; label?: string; tooltip?: string; size?: 'sm' | 'md' }) {
  // 'sm' is the original compact chip (screener rows, report cards). 'md' is
  // a step up for list rows where the chip is a primary column value (History).
  const pill = size === 'md'
    ? 'min-w-[24px] h-[22px] px-2 text-[13px]'
    : 'min-w-[22px] h-[20px] px-1.5 text-xs';
  return (
    <div className="flex flex-col items-center gap-1 min-w-[28px]">
      {label && <span className="text-xs font-medium uppercase tracking-[0.08em] text-muted-foreground/70">{label}</span>}
      <span
        title={tooltip}
        className={`inline-flex items-center justify-center rounded-md font-bold tabular-nums ${pill} ${tooltip ? 'cursor-help' : ''} ${gradeTone(grade)}`}
      >
        {grade || '—'}
      </span>
    </div>
  );
}

export function Delta({ v, unit = '%' }: { v: number | null | undefined; unit?: string }) {
  if (v == null) return <span className="text-muted-foreground/70">—</span>;
  const up = v >= 0;
  return (
    <span className={`inline-flex items-center gap-0.5 font-medium tabular-nums ${up ? 'text-gain' : 'text-loss'}`}>
      {up ? <ArrowUp width={11} height={11} strokeWidth={2.2}/> : <ArrowDown width={11} height={11} strokeWidth={2.2}/>}
      {Math.abs(v).toFixed(1)}{unit}
    </span>
  );
}

export function Card({ children, className = '' }: { children: React.ReactNode; className?: string }) {
  return (
    <div className={`rounded-xl border border-border/70 bg-card shadow-[0_1px_2px_rgb(0_0_0/0.04),0_2px_10px_rgb(0_0_0/0.04)] ${className}`}>
      {children}
    </div>
  );
}

/* ───────── TopBar (hamburger only) ───────── */
export function TopBar({ onMenu }: { onMenu: () => void }) {
  return (
    <div className="sticky top-0 z-30 h-12 px-3 flex items-center bg-background/85 backdrop-blur border-b border-border/60">
      <button
        onClick={onMenu}
        aria-label="Open menu"
        className="w-9 h-9 -ml-1 rounded-lg active:bg-muted flex items-center justify-center text-foreground/80"
      >
        <Menu />
      </button>
    </div>
  );
}

/* ───────── SwipeRow (touch + mouse drag) ───────── */
export function SwipeRow({
  onClick,
  actions = [],
  children,
  className = '',
}: {
  onClick?: () => void;
  /** `textColor` defaults to white; pass the fill's paired foreground when white would fail contrast. */
  actions?: { icon: React.ReactNode; color: string; textColor?: string; onClick?: () => void; label?: string }[];
  children: React.ReactNode;
  className?: string;
}) {
  const { t } = useI18n();
  const [dx, setDx] = useState(0);
  const [open, setOpen] = useState(false);
  const start = useRef<number | null>(null);
  const base = useRef(0);
  const moved = useRef(false);
  const downTarget = useRef<Element | null>(null);
  const actionsWidth = actions.length * 64;

  const onPointerDown = (e: React.PointerEvent) => {
    start.current = e.clientX;
    base.current = open ? -actionsWidth : 0;
    moved.current = false;
    downTarget.current = e.target as Element;
    try { (e.target as Element).setPointerCapture?.(e.pointerId); } catch { /* ignore */ }
  };
  const onPointerMove = (e: React.PointerEvent) => {
    if (start.current == null) return;
    const delta = e.clientX - start.current;
    if (Math.abs(delta) > 4) moved.current = true;
    setDx(Math.max(-actionsWidth - 20, Math.min(0, base.current + delta)));
  };
  const onPointerEnd = () => {
    if (start.current == null) return;
    const wasMove = moved.current;
    start.current = null;
    const shouldOpen = Math.abs(dx) > actionsWidth * 0.4;
    setOpen(shouldOpen);
    setDx(shouldOpen ? -actionsWidth : 0);
    // Only fire onClick if the tap landed inside a data-tap="open" element.
    // This lets consumers restrict the click-through target (e.g. only the
    // ticker column, not the price / VGPM cells) while the swipe gesture
    // still works across the full row.
    const target = downTarget.current;
    downTarget.current = null;
    if (wasMove) return;
    if (target && target.closest('[data-tap="open"]')) {
      onClick?.();
    }
  };

  return (
    <div className={`relative overflow-hidden select-none ${className}`}>
      {/* Hidden at rest (owner, 2026-12-07): on a flat dark page the red action bled a sub-pixel strip at the
          row's right edge. The hide waits for the 0.24s slide-back so the action never vanishes mid-swipe. */}
      <div className="absolute right-0 top-0 bottom-0 flex"
           style={{ visibility: dx === 0 ? 'hidden' : 'visible', transition: dx === 0 ? 'visibility 0s linear 0.24s' : 'none' }}>
        {actions.map((a, i) => (
          <button
            key={i}
            onClick={(e) => {
              e.stopPropagation();
              a.onClick?.();
              setDx(0);
              setOpen(false);
            }}
            style={{ backgroundColor: a.color, color: a.textColor ?? '#fff', width: 64 }}
            className="flex flex-col items-center justify-center gap-0.5 text-white active:opacity-85 transition-opacity"
            aria-label={a.label ? t(a.label) : undefined}
          >
            {a.icon}
            {a.label && <span className="text-xs font-medium tracking-wide">{t(a.label)}</span>}
          </button>
        ))}
      </div>
      <div
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerEnd}
        onPointerCancel={onPointerEnd}
        style={{
          transform: `translateX(${dx}px)`,
          transition: start.current == null ? 'transform 0.24s ease' : 'none',
          touchAction: 'pan-y',
        }}
        // Opaque page background, not bg-card: this layer must hide the
        // swipe actions underneath, and the flat-page rule (.ui-flat /
        // .report-flat) makes bg-card transparent.
        className="bg-background relative"
      >
        {children}
      </div>
    </div>
  );
}
