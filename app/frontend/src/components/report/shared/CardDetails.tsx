/**
 * CardDetails — the "Show details" drop-down under a report card's summary.
 *
 * Owner, 2026-12-03: the management-guidance, valuation-methodology and sector cards
 * printed every table at once. Each card now shows a short summary (the figures a reader
 * needs) and folds the working behind this toggle. Closed by default; nothing inside is
 * computed for display, it only hides what the card already rendered.
 */
import { useEffect, useId, useState, type ReactNode } from 'react';
import { ChevronDown } from 'lucide-react';

export function CardDetails({ children, label = 'details', defaultOpen = false, openOn }: {
  children: ReactNode;
  /** What the toggle reveals, e.g. "estimates and forecast" → "Show estimates and forecast". */
  label?: string;
  defaultOpen?: boolean;
  /** A window event that opens the section (owner, 2026-12-16: the price target's "Disagree?" link opens the
   *  estimate workbench folded in here). */
  openOn?: string;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const id = useId();
  useEffect(() => {
    if (!openOn) return;
    const h = () => setOpen(true);
    window.addEventListener(openOn, h);
    return () => window.removeEventListener(openOn, h);
  }, [openOn]);
  return (
    <div className="mt-3">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between gap-2 border-t border-border/60 pt-3 text-left text-[13px] font-medium text-muted-foreground hover:text-foreground"
      >
        <span>{open ? `Hide ${label}` : `Show ${label}`}</span>
        <ChevronDown className={`h-4 w-4 shrink-0 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
      </button>
      {open ? <div id={id}>{children}</div> : null}
    </div>
  );
}

export default CardDetails;
