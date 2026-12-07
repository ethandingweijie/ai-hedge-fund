"""One-glance architecture of the AI Hedge Fund system as of 2026-12-07 (v2.25.0). Matplotlib, monochrome
with one accent, exported as PNG (for the reference document and the chat) and SVG."""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

OUT = "docs/architecture/architecture_v2_25_0"

INK, MID, PALE, ACC, ACCF, BG = "#111111", "#555555", "#f2f2f2", "#1f4e79", "#e8eef5", "#ffffff"
fig, ax = plt.subplots(figsize=(22, 14.5), dpi=150)
ax.set_xlim(0, 220); ax.set_ylim(-3, 143); ax.axis("off"); fig.patch.set_facecolor(BG)


def box(x, y, w, h, title, lines=(), fill=PALE, edge=INK, lw=1.0, tsize=10.5, lsize=8.2):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=1.2", fc=fill, ec=edge, lw=lw))
    ax.text(x + 1.6, y + h - 2.0, title, fontsize=tsize, fontweight="bold", color=INK, va="top", ha="left")
    for i, ln in enumerate(lines):
        ax.text(x + 1.6, y + h - 5.3 - i * 2.9, ln, fontsize=lsize, color=INK, va="top", ha="left")


def band(x, y, w, h, label):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=1.5", fc="none", ec=MID, lw=0.8, ls=(0, (3, 2))))
    ax.text(x + 1.5, y + h - 0.9, label, fontsize=9.5, color=MID, va="top", ha="left", fontweight="bold", zorder=5,
            bbox=dict(boxstyle="square,pad=0.15", fc=BG, ec="none"))      # the label sits over the arrows crossing it


def arrow(x1, y1, x2, y2, color=INK, lw=1.3, style="-|>"):
    ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle=style, mutation_scale=12, color=color, lw=lw))


ax.text(2, 142, "AI Hedge Fund — system architecture at one glance (v2.25.0, 7 December 2026)", fontsize=16, fontweight="bold", color=INK, va="top")
ax.text(2, 138, "One run of a ticker flows left to right through the pipeline; every surface reads the one stored run on read (never rewritten); the loops at the bottom feed the next run.",
        fontsize=10, color=MID, va="top")

# ── INPUTS ──
band(2, 116, 216, 18.5, "INPUTS")
yi, hi = 117.2, 13.5
box(4, yi, 36, hi, "Market & filings", ["FMP: US, HK, SG, CN, JP, KR; FX rates", "EDGAR, HKEX, TDnet, EDINET, DART, cninfo", "Filed facts win within tolerance"])
box(42, yi, 40, hi, "Web research", ["DashScope qwen3.8-flash, web search", "Sections 2A–2G; Brief with numbered sources", "Source registry v2: tiered, wrong company out"])
box(84, yi, 42, hi, "Owner-set configuration", ["145+ profiles (map v30) → legs and weights", "Each market owns multiples and firm-CAPM WACC", "valuation_constants: PROPOSED until accepted"])
box(128, yi, 44, hi, "Review-gated inputs", ["industry_inputs: PV-10, SOTP, NAV, PPA, EV, pipelines", "Holdco look-through templates (US, HK, SG, JP, KR)", "Accepted by the owner before a leg prices"])
box(174, yi, 42, hi, "Memory", ["Research archive; fast path under 14 days", "Assumption ledger R1–R3, prior-run recap", "Guidance track record; filings and news since"])

# ── PIPELINE ──
band(2, 56, 216, 57, "THE PIPELINE   (FastAPI web service → queue → worker on Railway)")
y2, h2 = 82, 27
box(4, y2, 25, h2, "1–2.9  Front block", ["Archive and freshness delta", "Macro regime", "Strategic router: profile,", "  5y raw financials, sector", "Filings resolver, filed facts", "Developments since last run", "  >20% move → Under Review"])
box(31, y2, 30, h2, "3  Deep research", ["Industry Intelligence Brief,", "  [n] markers → numbered sources", "2G GUIDANCE_BLOCK; extractors:", "  guidance_estimates, family_metrics", "Scope gate: no quarter read as FY", "TDnet filed forecast outranks (JP)"])
box(63, y2, 32, h2, "4  Guidance → forecast", ["bear / base / bull FY+1, FY+2,", "  medium-term target", "Gap year on street consensus", "  (3+ analysts, chained from FY0)", "Archetype curve, fade, terminal,", "  five invariants; 9-step trace"], fill=ACCF, edge=ACC)
box(97, y2, 40, h2, "4.5  Valuation engine", ["DCF: unlevered FCFF off the Model,", "  firm-CAPM WACC, mid-year timing", "Forward legs: own metric × peer median", "  (USD mcap floor, like-for-like EV)", "Banks GGM / RI / P/TBV; insurers P/EV;", "  REIT NAV; PPA DCF; holdco SOTP", "Loss-maker path DCF (flag off)"], fill=ACCF, edge=ACC)
box(139, y2, 36, h2, "Statements & checks", ["3 statements FY+1E..FY+5E: IS → CF → BS", "Opex = fixed + variable from the filings;", "  gross margin held in the filed range", "Filed D&A split: PP&E vs intangibles", "5 assertions; a failure → DEGRADED", "Bank / insurer earnings-and-capital"])
box(177, y2, 39, h2, "5–9  Decision", ["Scenarios bear / base / bull,", "  probabilities the median of 3 samples", "Sector card, power law, value trap", "Risk manager; PM: action and size,", "  rationale and 18-word headline", "Card QA; archive"])
box(97, 59, 78, 17, "Blend & target", ["Legs at the profile's weights, no display-only figures  ·  IV = Σ w × leg", "Target = spot + carry + 0.5 × (IV − spot)  ·  12m PT probability-weighted, same side of spot as IV", "Every leg traced: inputs, basis, gates, provenance  ·  Unrated withholds IV and target"], fill=ACCF, edge=ACC)
box(4, 59, 91, 17, "Archive of the run", ["web_runs.full_result_json: the one stored run every surface reads; never rewritten", "ticker_signals / agent_signals; per-ticker source registry; phase durations; progress log", "Applied on read: overrides, statement refresh, review holds, sources, year labels"])
for x1, x2 in ((29, 31), (61, 63), (95, 97), (137, 139), (175, 177)):
    arrow(x1, y2 + 13.5, x2, y2 + 13.5)
arrow(117, y2, 117, 76)
arrow(196, y2, 196, 67.5); arrow(196, 67.5, 175.5, 67.5)
arrow(97, 67.5, 95.5, 67.5)
for x in (22, 62, 105, 150, 195):
    arrow(x, 116.2, x, 113, color=MID, lw=0.9)        # band to band: never across a band label

# ── SURFACES ──
band(2, 27, 216, 26.5, "SURFACES   (all built from the stored run at read time; a saved estimate override is applied on read)")
ys, hs, ws = 28.2, 21.5, 40.8
xs = [4 + i * (ws + 2) for i in range(5)]
box(xs[0], ys, ws, hs, "Web report (desktop and mobile)", ["Rating pin, verdict, valuation ladder", "Guidance card: 9-step trace, workbench", "Quality vs price; guidance track record", "News tab; numbered source citations", "Ask the agent: proposes, never writes"])
box(xs[1], ys, ws, hs, "PDF (reportlab)", ["Valuation summary and guidance block", "Statements FY2022 → FY2030E, D&A memo", "Reconciliation suite beneath", "Rationale and 18-word headline", "Numbered, tiered Sources"])
box(xs[2], ys, ws, hs, "Excel workbook (live formulas)", ["IS / BS / CFS linked to the Model tab", "WACC, DCF bridge, Multiples, Comps, SOTP", "Guidance, Family, Blend, Target", "Checks: 3 integrity flags; 7. DCF tie", "Unrated: N/A, audit tabs indicative"])
box(xs[3], ys, ws, hs, "MCP connector (Claude, ChatGPT)", ["get_report, get_valuation, get_model", "Rating logic, thesis, consistency notes", "DCF rows: FY, WACC, discount, PV; bridge", "Per-figure source numbers, as the PDF", "OAuth; the same on-read run as the web"])
box(xs[4], ys, ws, hs, "Browse, distribution & owner", ["Screener (5 markets); Research Ideas", "News, calendar, bell and web push", "Compare; Portfolio; free tier", "Model Accuracy: accept, overrides", "Owner Console: steward, holds, builds"])
for x in xs:
    arrow(x + ws / 2, 56.2, x + ws / 2, 53.5, color=MID, lw=0.9)

# ── CLOSED LOOPS ──
band(2, 1, 216, 24, "CLOSED LOOPS   (what the next run inherits)")
yl, hl = 2.2, 19.5
box(4, yl, 42, hl, "Estimate overrides", ["User disagrees → the same engine recomputes", "Applied on read: web, PDF, Excel, MCP agree", "Agent proposes; only the user saves", "Carried into the next run; revocable"])
box(48, yl, 40, hl, "Review gate & constants", ["Owner accepts inputs and SOTP memory", "Constants: quarterly clock, inertia band", "Calibration proposes; only --accept records", "Value moves need before/after sign-off"])
box(90, yl, 40, hl, "Golden harness & pins", ["Fixtures replayed offline on every change", "New behaviour behind kill switches,", "  pinned off in replay", "Pins restate each move with its reason"])
box(132, yl, 40, hl, "Steward & watchers", ["Valuation steward (nightly): hygiene,", "  issue ledger, revalue proposals", "Filing & news watch (hourly) → banner,", "  notifications, next run, steward"])
box(174, yl, 42, hl, "Accuracy & monitoring", ["Outcomes score matured targets (agent only)", "Covered-universe builds (20:00 UTC)", "Canary 22:30 UTC, health report 23:30 UTC", "Weekly 100-question batch, daily sweep"])
for x in (25, 68, 110, 152, 195):
    arrow(x, 27, x, 25, color=MID, lw=0.9, style="<|-")

ax.text(2, -0.6, "Infrastructure: Vercel (React / Vite, HashRouter) · Railway web (FastAPI, multi-replica) and worker (queue, scheduled jobs) · Postgres (runs, signals, overrides, "
        "reviews, steward issues, filing and news events, notifications, tokens) · Redis (queue, dedupe locks, admission slots, Qwen limiter)", fontsize=8, color=MID, va="top")
ax.text(2, -2.4, "Models: qwen3.8-flash (pipeline agents, extractors, research with web search; Anthropic fallback) · DeepSeek v4-flash (estimate agent, what-if, screens, "
        "100-question layer) · Gemini 3.x (review-gate pre-fills)", fontsize=8, color=MID, va="top")

fig.savefig(OUT + ".png", dpi=150, bbox_inches="tight", facecolor=BG)
fig.savefig(OUT + ".svg", bbox_inches="tight", facecolor=BG)
print("saved", OUT + ".png")
