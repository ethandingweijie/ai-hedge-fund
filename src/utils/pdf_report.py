"""
Auto PDF report — Industry Intelligence Brief + full Result Summary.

No truncation: every field is written verbatim from the pipeline result dict.
A post-generation validation pass confirms no trailing '...' or broken
sentences remain in the collected text.

Usage:
    from src.utils.pdf_report import generate_pdf_report
    path = generate_pdf_report(result)          # auto-named in cwd
    path = generate_pdf_report(result, "out.pdf")
"""

from typing import Optional
import html
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime
from urllib.parse import quote as _urlquote

from src.utils.company_name import fetch_company_name as _fetch_company_name_shared

# Dual-mode DB layer — production run records live in Postgres.
from src.data import db as _db

# Project root = two levels up from this file (src/utils/pdf_report.py)
_PROJECT_ROOT   = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_REPORTS_FOLDER = os.path.join(_PROJECT_ROOT, "Generated Reports")
_ARCHIVE_DB     = os.path.join(_PROJECT_ROOT, "src", "data", "run_archive.db")

# Sentinel prefix written by specialist.py when brief_text is empty
_BRIEF_ERROR_PREFIX = "[Industry brief generation incomplete"


def _fetch_db_brief(tickers: list[str]) -> str:
    """
    Query the run archive for the most recent deep_research_text that covers
    all requested tickers.  Returns "" if not found or DB unavailable.

    Dual-mode: production run records live in Postgres (run_archive.save_run
    writes via src.data.db), so reading only the SQLite file would never see
    them.  Locally (no DATABASE_URL) this falls back to the SQLite file.
    """
    if not tickers:
        return ""
    sql = (
        "SELECT tickers, deep_research_text FROM runs "
        "WHERE deep_research_text IS NOT NULL "
        "ORDER BY run_at DESC LIMIT 50"
    )
    try:
        if _db.is_postgres():
            rows = _db.query(sql)
        else:
            if not os.path.exists(_ARCHIVE_DB):
                return ""
            conn = sqlite3.connect(_ARCHIVE_DB)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(sql).fetchall()
            finally:
                conn.close()
        import json
        for row in rows:
            try:
                stored = json.loads(row["tickers"] or "[]")
            except (json.JSONDecodeError, TypeError):
                stored = []
            if all(t in stored for t in tickers):
                return row["deep_research_text"] or ""
        return ""
    except Exception:
        return ""

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as _rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Flowable,
    Frame,
    FrameBreak,
    HRFlowable,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph as _RLParagraph,
    Spacer,
    Table,
    TableStyle,
)
from src.utils.cjk_font import cjk_markup as _cjk_markup

#: The report's market script ("ja" on a Tokyo report, "ko" on Seoul, None otherwise); set per report. Used to
#: rewrite a bare yen sign on Tokyo reports; the CJK font itself is chosen per run by src/utils/cjk_font.
_CJK_HINT: "str | None" = None


class Paragraph(_RLParagraph):
    """Paragraph whose CJK runs (Japanese / Chinese / Korean names and terms) are drawn in a CJK font -- Helvetica
    has no such glyphs and drew them as black boxes. Everything else is ReportLab's Paragraph unchanged."""

    def __init__(self, text, *args, **kwargs):
        if _CJK_HINT == "ja":                 # a Tokyo report: a bare "¥3,384" in the narrative is yen -> "JP¥3,384"
            from src.markets.japan import normalize_yen
            text = normalize_yen(text)
        elif _PX_CODE in ("CNY", "CNH") and isinstance(text, str) and "¥" in text:
            # An RMB report: the narrative's "¥368.56B" is renminbi, written the way the report writes it
            # (A-share review 2026-12-15: ICBC printed 15 "¥" amounts beside RMB figures).
            text = re.sub(r"(?<![A-Z])¥\s?(?=[0-9])", "RMB ", text)
        super().__init__(_cjk_markup(text), *args, **kwargs)

# ── Company name lookup (FMP /stable/profile, cached) ──────────────────────────
# _fetch_company_name is now provided by src.utils.company_name (shared with
# deep_research.py and strategic_router.py to ensure consistent name resolution).
_fetch_company_name = _fetch_company_name_shared


# ── ANSI strip ─────────────────────────────────────────────────────────────────
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _cap_pct(c) -> str:
    """A capture share for display: one decimal, dropped when whole (35%, 44.5%). Owner, 2026-11-27: the
    unanimity bonus ramps, so a capture of 44.5% must not print as 45%."""
    s = f"{float(c):.1%}"
    return s[:-3] + "%" if s.endswith(".0%") else s


def _strip(text) -> str:
    """Remove ANSI escape codes, strip whitespace, and escape XML entities.

    ReportLab Paragraph uses a mini XML parser — bare <, >, & in LLM-generated
    text corrupt the PDF and cause viewer crashes (Windows 0xc06d007e).
    html.escape() converts them to &lt; &gt; &amp; which ReportLab renders
    correctly as the original characters.
    quote=False: single quotes must NOT be escaped to &#x27; because ReportLab's
    XML parser does not decode hex numeric character references, so they render
    as literal text (e.g. "Burry&#x27;s" instead of "Burry's").
    """
    cleaned = _ANSI_RE.sub("", str(text or "")).strip()
    return html.escape(cleaned, quote=False)


# ── Source citations (P0-2, owner 2026-12-03) ──────────────────────────────────
# The ticker's source registry (src/utils/source_registry.py) while its blocks render: a block appends the numbered
# marker of the sources behind a figure, and the SOURCES list at the end prints the same numbers. A figure with no
# source gets no marker. A ContextVar so concurrent exports (asyncio.to_thread) never see each other's registry.
import contextvars as _ctxv
_SRC_REG: "_ctxv.ContextVar[dict | None]" = _ctxv.ContextVar("pdf_source_registry", default=None)


def _src_mark(*fields: str) -> str:
    """' [3,7]' for the current ticker's sources behind `fields`, '' when there are none."""
    try:
        from src.utils.source_registry import marker
        m = marker(_SRC_REG.get(), *fields)
        return f' <font size="5.5" color="#555555">{m}</font>' if m else ""
    except Exception:                                      # noqa: BLE001
        return ""


def _unresolved_brief_markers(text: str, reg: "dict | None") -> str:
    """[n] markers in the brief that the registry cannot place print as [?] (owner, 2026-12-07 backfill). A marker
    with no footnote entry (MSFT 4aaca525, 8031.T 6e59b8b5, AMZN fc0835a7) used to pass through raw, so [85] read as
    SOURCES item 85, an unrelated source; text with no registry at all (the deep-research fallback) numbers its notes
    its own way. Markers the registry knows are left for replace_brief_markers to renumber."""
    if not text:
        return text
    refs = (reg or {}).get("brief_refs") or {}
    return re.sub(r"\[(\d{1,3})\](?!\()", lambda m: m.group(0) if (reg and m.group(1) in refs) else "[?]", text)


# ── Colour palette ─────────────────────────────────────────────────────────────
C_NAVY  = colors.HexColor("#0d1b2a")
# Monochrome (Uber Base design system): green and red are reserved for price change, and the report prints none,
# so ratings, flags, pass/miss and headings are black and greys (A-share review 2026-12-15). The names are kept so
# callers read the same; severity is carried by the bold label text, not by colour.
C_BLUE  = colors.HexColor("#0d1b2a")
C_GREEN = colors.HexColor("#0d1b2a")
C_RED   = colors.HexColor("#0d1b2a")
C_AMBER = colors.HexColor("#424242")
C_GREY  = colors.HexColor("#424242")
C_LGREY = colors.HexColor("#e0e0e0")
C_PALE  = colors.HexColor("#f5f5f5")

# ── Price currency (per report) ────────────────────────────────────────────────
# Per-share figures (price, targets, intrinsic values) are in the listing's
# trading currency: an ANTA report is in HK$, not $. Set once per report from
# the valuation's currency; every per-share amount renders through _cs().
# Statement amounts (key financials) carry their own currency label instead.
_CCY_SYMBOLS = {"USD": "$", "HKD": "HK$", "SGD": "S$", "CNY": "RMB ", "CNH": "RMB ",
                "EUR": "\u20ac", "GBP": "\u00a3", "JPY": "JP\u00a5", "KRW": "KRW ",
                "TWD": "NT$", "AUD": "A$", "CAD": "C$", "INR": "INR "}
_PX_SYM = "$"
#: Currencies with no minor unit in practice: a KRW 1,110,000 share price is not printed as "1110000.00".
_ZERO_DP_CCY = frozenset({"KRW", "JPY", "IDR", "VND"})
_PX_DP: "int | None" = None
_PX_CODE = "USD"


def _cs() -> str:
    return _PX_SYM


def _set_price_currency(ccy) -> None:
    global _PX_SYM, _PX_DP, _CJK_HINT, _PX_CODE
    code = str(ccy or "USD").upper()
    _PX_CODE = code
    _PX_SYM = _CCY_SYMBOLS.get(code, f"{code} ")
    _PX_DP = 0 if code in _ZERO_DP_CCY else None
    _CJK_HINT = {"JPY": "ja", "KRW": "ko"}.get(code)

# ── Helper: bold text for table header cells (light-gray background) ───────────
# All data table headers now use C_PALE background with dark bold text.
# The sensitivity heatmap is the only table that keeps navy — it uses _wh_s()
# defined locally inside _sensitivity_table().
def _wh(txt: str) -> str:
    return f'<b>{txt}</b>'


# ── Style registry ─────────────────────────────────────────────────────────────
def _build_styles():
    base = getSampleStyleSheet()

    def _add(name, **kw):
        base.add(ParagraphStyle(name=name, **kw))

    _add("RptTitle",
         fontName="Helvetica-Bold", fontSize=16, leading=20,
         textColor=C_NAVY, spaceAfter=3)
    _add("RptSubtitle",
         fontName="Helvetica", fontSize=8, leading=11,
         textColor=C_GREY, spaceAfter=6)
    _add("RptSection",          # now used only for bold section labels (no backColor)
         fontName="Helvetica-Bold", fontSize=9.5, leading=12,
         textColor=C_NAVY, spaceAfter=2, spaceBefore=8)
    _add("RptSubsection",
         fontName="Helvetica-Bold", fontSize=9, leading=11,
         textColor=C_BLUE, spaceAfter=2, spaceBefore=6)
    _add("RptBody",
         fontName="Helvetica", fontSize=8, leading=11,
         textColor=colors.black, spaceAfter=2)
    _add("RptLabel",
         fontName="Helvetica-Bold", fontSize=7.5, leading=10,
         textColor=C_NAVY)
    _add("RptValue",
         fontName="Helvetica", fontSize=7.5, leading=10,
         textColor=colors.black)
    _add("RptSource",           # source/footnote attribution line
         fontName="Helvetica-Oblique", fontSize=7, leading=9,
         textColor=C_GREY, spaceAfter=4, spaceBefore=4)
    _add("RptPriceLine",        # compact price data line under title
         fontName="Helvetica", fontSize=8, leading=10,
         textColor=C_GREY, spaceAfter=4)
    # Executive summary block styles
    _add("RptExecLine",
         fontName="Helvetica-Oblique", fontSize=9, leading=12,
         textColor=C_NAVY, spaceAfter=4)
    _add("RptExecHeader",
         fontName="Helvetica-Bold", fontSize=9, leading=11,
         textColor=C_NAVY, spaceAfter=3, spaceBefore=6)
    _add("RptBullet",
         fontName="Helvetica", fontSize=8, leading=11,
         textColor=colors.black, spaceAfter=2,
         leftIndent=10, firstLineIndent=0)
    # Signal colours
    _add("SigBUY",   fontName="Helvetica-Bold", fontSize=8.5, textColor=C_GREEN)
    _add("SigSELL",  fontName="Helvetica-Bold", fontSize=8.5, textColor=C_RED)
    _add("SigSHORT", fontName="Helvetica-Bold", fontSize=8.5, textColor=C_RED)
    _add("SigHOLD",  fontName="Helvetica-Bold", fontSize=8.5, textColor=C_AMBER)
    _add("SigCOVER", fontName="Helvetica-Bold", fontSize=8.5, textColor=C_GREEN)
    # Value-trap status colours
    _add("TrapRED",   fontName="Helvetica-Bold", fontSize=8, textColor=C_RED)
    _add("TrapAMBER", fontName="Helvetica-Bold", fontSize=8, textColor=C_AMBER)
    _add("TrapGREEN", fontName="Helvetica-Bold", fontSize=8, textColor=C_GREEN)
    _add("TrapNA",    fontName="Helvetica-Bold", fontSize=8, textColor=colors.HexColor("#555555"))
    return base


_AGENT_DISPLAY = {
    "buffett":       "Warren Buffett",
    "munger":        "Charlie Munger",
    "graham":        "Ben Graham",
    "damodaran":     "Aswath Damodaran",
    "lynch":         "Peter Lynch",
    "fisher":        "Phil Fisher",
    "ackman":        "Bill Ackman",
    "cathie_wood":   "Cathie Wood",
    "burry":         "Michael Burry",
    "pabrai":        "Mohnish Pabrai",
    "druckenmiller": "Stanley Druckenmiller",
    "jhunjhunwala":  "Rakesh Jhunjhunwala",
}

_SIG_STYLE_MAP = {
    "BUY": "SigBUY", "SELL": "SigSELL", "SHORT": "SigSHORT",
    "HOLD": "SigHOLD", "COVER": "SigCOVER",
}
_TRAP_STYLE_MAP = {"RED": "TrapRED", "AMBER": "TrapAMBER", "GREEN": "TrapGREEN", "NOT ASSESSED": "TrapNA"}

_TRAP_CHECKS = [
    "dividend_sustainability",
    "structural_decline",
    "earnings_cashflow_mismatch",
    "insider_behaviour",
    "balance_sheet_deterioration",
]

_SKIP_AGENTS = {"risk_management_agent", "advanced_risk_manager"}

# ── Price history cache + fetch (6D) ─────────────────────────────────────────────
_PRICE_HISTORY_CACHE: dict[str, list] = {}


def _fetch_price_history(ticker: str, months: int = 12) -> list[tuple[str, float]]:
    """Fetch 12-month daily EOD prices from FMP.
    Returns [(date_str, close_price), ...] in chronological order.
    Returns [] if the API key is absent or the request fails.
    """
    if ticker in _PRICE_HISTORY_CACHE:
        return _PRICE_HISTORY_CACHE[ticker]
    try:
        import requests as _req
        from datetime import datetime as _dt, timedelta as _td
        key = os.environ.get("FMP_API_KEY") or os.environ.get("FINANCIAL_DATASETS_API_KEY", "")
        if not key:
            return []
        end_d   = _dt.now()
        start_d = end_d - _td(days=months * 31)
        resp = _req.get(
            "https://financialmodelingprep.com/stable/historical-price-eod/light",
            params={
                "symbol": ticker,
                "from":   start_d.strftime("%Y-%m-%d"),
                "to":     end_d.strftime("%Y-%m-%d"),
                "apikey": key,
            },
            timeout=8,
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                pairs = [
                    (row["date"], float(row["close"] or row.get("price", 0)))
                    for row in data
                    if row.get("date") and (row.get("close") or row.get("price"))
                ]
                pairs.sort(key=lambda x: x[0])
                _PRICE_HISTORY_CACHE[ticker] = pairs
                return pairs
    except Exception:
        pass
    _PRICE_HISTORY_CACHE[ticker] = []
    return []


# ── Helpers ────────────────────────────────────────────────────────────────────
def _hr():
    return HRFlowable(width="100%", thickness=0.5, color=C_LGREY, spaceAfter=4, spaceBefore=2)


def _kv_table(rows: list, col1_w: float, col2_w: float, styles) -> Table:
    """Build a 2-column label-value table from plain string pairs."""
    data = []
    for label, value in rows:
        data.append([
            Paragraph(_strip(label), styles["RptLabel"]),
            Paragraph(_strip(value), styles["RptValue"]),
        ])
    t = Table(data, colWidths=[col1_w, col2_w], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("VALIGN",       (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",   (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 3),
        ("LEFTPADDING",  (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS",(0, 0), (-1, -1), [colors.white, C_PALE]),
        ("LINEBELOW",    (0, 0), (-1, -1), 0.25, C_LGREY),
    ]))
    return t


def _fmt_billions(v) -> str:
    """Format a statement amount as XB / XM (currency stated by the table)."""
    if v is None:
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if abs(v) >= 1e9:
        return f"{v/1e9:.1f}B"
    if abs(v) >= 1e6:
        return f"{v/1e6:.0f}M"
    return f"{v:,.0f}"


# ── Price Sparkline Flowable (item 6D) ─────────────────────────────────────────
class _PriceSparkline(Flowable):
    """12-month price history line chart drawn with raw canvas operations.
    Renders gracefully as an empty box if fewer than 3 data points are supplied.
    """
    _H = 88  # total flowable height in points

    def __init__(self, price_data: list[tuple[str, float]], price_target, width: float):
        Flowable.__init__(self)
        self._data  = price_data
        self._pt    = price_target
        self.width  = width
        self.height = self._H

    def draw(self) -> None:
        c = self.canv
        if len(self._data) < 3:
            c.setFont("Helvetica", 7)
            c.setFillColor(colors.HexColor("#aaaaaa"))
            c.drawCentredString(self.width / 2, self._H / 2, "Price history unavailable")
            return

        narrow = self.width < 260          # page-1 side column
        PAD_L, PAD_R, PAD_T, PAD_B = (30, 34, 8, 22) if narrow else (44, 54, 8, 22)
        cw = self.width - PAD_L - PAD_R
        ch = self._H - PAD_T - PAD_B

        prices = [p for _, p in self._data]
        mn, mx = min(prices), max(prices)
        pt = self._pt
        if isinstance(pt, (int, float)) and pt > 0:
            mx = max(mx, pt * 1.01)
            mn = min(mn, pt * 0.99)                        # a target below the range is drawn too, not dropped
        p_range = mx - mn or 1

        def _lbl(v):                                       # whole units hid low-priced names ("PT RMB 10" for 9.67)
            return f"{_cs()}{v:,.0f}" if abs(v) >= 100 else f"{_cs()}{v:,.2f}"

        def xp(i):   return PAD_L + (i / max(len(self._data) - 1, 1)) * cw
        def yp(val): return PAD_B + ((val - mn) / p_range) * ch

        # Background
        c.setFillColor(colors.HexColor("#f7fafd"))
        c.rect(PAD_L, PAD_B, cw, ch, fill=1, stroke=0)

        # Horizontal grid
        c.setStrokeColor(colors.HexColor("#e6e6e6"))
        c.setLineWidth(0.25)
        for frac in [0.25, 0.5, 0.75]:
            yg = PAD_B + frac * ch
            c.line(PAD_L, yg, PAD_L + cw, yg)

        # Fill under price line
        c.setFillColor(colors.HexColor("#efefef"))
        fp = c.beginPath()
        fp.moveTo(PAD_L, PAD_B)
        for i in range(len(self._data)):
            fp.lineTo(xp(i), yp(prices[i]))
        fp.lineTo(xp(len(self._data) - 1), PAD_B)
        fp.close()
        c.drawPath(fp, stroke=0, fill=1)

        # Price target dashed line
        if isinstance(pt, (int, float)) and pt > 0 and mn <= pt <= mx:
            y_pt = yp(pt)
            c.setStrokeColor(colors.HexColor("#424242"))
            c.setLineWidth(0.7)
            c.setDash(3, 3)
            c.line(PAD_L, y_pt, PAD_L + cw, y_pt)
            c.setDash()
            c.setFont("Helvetica", 5.5)
            c.setFillColor(colors.HexColor("#424242"))
            c.drawString(PAD_L + cw + 3, y_pt - 3, f"PT {_lbl(pt)}")

        # Price line
        c.setStrokeColor(colors.HexColor("#0a2342"))
        c.setLineWidth(1.3)
        lp = c.beginPath()
        lp.moveTo(xp(0), yp(prices[0]))
        for i in range(1, len(prices)):
            lp.lineTo(xp(i), yp(prices[i]))
        c.drawPath(lp, stroke=1, fill=0)

        # Y-axis labels
        c.setFont("Helvetica", 5.5)
        c.setFillColor(colors.HexColor("#555555"))
        for frac, val in [(0.0, mn), (0.5, (mn + mx) / 2), (1.0, mx)]:
            c.drawRightString(PAD_L - 2, PAD_B + frac * ch - 3, _lbl(val))

        # Current price dot + label
        last_p = prices[-1]
        xl, yl = xp(len(prices) - 1), yp(last_p)
        c.setFillColor(colors.HexColor("#0a2342"))
        c.circle(xl, yl, 2.5, fill=1, stroke=0)
        c.setFont("Helvetica-Bold", 6)
        lbl_y = yl + 5 if yl + 14 < PAD_B + ch else yl - 11
        c.drawCentredString(xl, lbl_y, _lbl(last_p))

        # Date labels
        c.setFont("Helvetica", 5.5)
        c.setFillColor(colors.HexColor("#888888"))
        c.drawString(PAD_L, PAD_B - 12, self._data[0][0][:7])
        c.drawRightString(PAD_L + cw, PAD_B - 12, self._data[-1][0][:7])

        # Border
        c.setStrokeColor(colors.HexColor("#c8d8e8"))
        c.setLineWidth(0.35)
        c.rect(PAD_L, PAD_B, cw, ch, stroke=1, fill=0)


# ── Forward Financial Model — Year 1–5 (item 5A) ───────────────────────────────
def _forward_financial_model(dcf_ticker: dict, styles, page_w) -> list:
    """Clean 5-year forward estimates table built from DCF base-case projection rows."""
    proj_rows = (dcf_ticker.get("projection_rows") or [])[:5]
    if not proj_rows:
        return []

    hdr = [
        Paragraph(_wh("FORWARD ESTIMATES (Base Case)"), styles["RptLabel"]),
        Paragraph(_wh("Revenue"),      styles["RptLabel"]),
        Paragraph(_wh("Growth"),       styles["RptLabel"]),
        Paragraph(_wh("FCF Margin"),   styles["RptLabel"]),
        Paragraph(_wh("Free Cash Flow"), styles["RptLabel"]),
        Paragraph(_wh("PV of FCF"),    styles["RptLabel"]),
    ]
    cw = [page_w * 0.14, page_w * 0.18, page_w * 0.12,
          page_w * 0.14, page_w * 0.22, page_w * 0.20]
    table_rows = [hdr]
    for r in proj_rows:
        yr     = _strip(str(r.get("year_label", "")))
        rev    = r.get("revenue")
        growth = r.get("growth_pct")
        margin = r.get("fcf_margin")
        fcf    = r.get("fcf")
        pv_fcf = r.get("pv_fcf")
        g_s    = f"{growth:+.0%}"  if isinstance(growth, (int, float)) else "—"
        m_s    = f"{margin:.0%}"   if isinstance(margin, (int, float)) else "—"
        table_rows.append([
            Paragraph(yr,                    styles["RptBody"]),
            Paragraph(_fmt_billions(rev),    styles["RptValue"]),
            Paragraph(g_s,                   styles["RptValue"]),
            Paragraph(m_s,                   styles["RptValue"]),
            Paragraph(_fmt_billions(fcf),    styles["RptValue"]),
            Paragraph(_fmt_billions(pv_fcf), styles["RptValue"]),
        ])

    t = Table(table_rows, colWidths=cw, hAlign="LEFT", repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
        ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
        ("FONTNAME",      (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, C_PALE]),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
        ("ALIGN",         (1, 0), (-1, -1), "RIGHT"),
    ]))
    return [t, Spacer(1, 6)]


# ── Industry Peer Comparison Table (item B) ────────────────────────────────────
def _peer_comparison_table(
    peer_data: dict,      # {ticker: row_dict} for one subject
    subject: str,
    styles,
    page_w: float,
) -> list:
    """
    Render a horizontal peer comparison table.

    Columns: Metric | Subject | Peer1 | Peer2 | ...
    Rows:    P/E, EV/EBITDA, EV/Revenue, FCF Yield, ROIC, Rev Growth, Gross Margin
    Subject column highlighted in navy; peers in alternating white/pale.
    Returns [] if peer_data is empty or has only the subject.
    """
    if not peer_data or len(peer_data) < 2:
        return []

    # Metric definitions: (label, key, formatter)
    # Use `v is not None` guards — 0.0 is a valid value and must not render as "—"
    _METRICS: list[tuple[str, str, callable]] = [
        ("P / E",          "pe_ratio",       lambda v: f"{v:.1f}x"     if v is not None else "—"),
        ("EV / EBITDA",    "ev_ebitda",      lambda v: f"{v:.1f}x"     if v is not None else "—"),
        ("EV / Revenue",   "ev_revenue",     lambda v: f"{v:.1f}x"     if v is not None else "—"),
        ("P / B",          "pb_ratio",       lambda v: f"{v:.2f}x"     if v is not None else "—"),
        ("FCF Yield",      "fcf_yield",      lambda v: f"{v*100:.1f}%" if v is not None else "—"),
        ("ROIC",           "roic",           lambda v: f"{v*100:.1f}%" if v is not None else "—"),
        ("Rev Growth",     "revenue_growth", lambda v: f"{v*100:.1f}%" if v is not None else "—"),
        ("Gross Margin",   "gross_margin",   lambda v: f"{v*100:.1f}%" if v is not None else "—"),
    ]

    # Order: subject, then local peers, then global peers (largest first, as built);
    # a table without groups (US sector list) keeps the alphabetical order.
    _grouped = any((r or {}).get("group") in ("local", "global") for r in peer_data.values())
    if _grouped:
        ordered = [subject] + [t for g in ("local", "global") for t, r in peer_data.items()
                               if t != subject and (r or {}).get("group") == g]
    else:
        ordered = [subject] + sorted(t for t in peer_data if t != subject)

    # Column widths — metric label takes 22%, rest split equally among tickers
    n_tickers = len(ordered)
    label_w   = page_w * 0.22
    tick_w    = (page_w - label_w) / n_tickers

    # Header row — all cells white-on-navy
    hdr = [Paragraph(_wh("Metric"), styles["RptLabel"])]
    for t in ordered:
        row = peer_data.get(t, {})
        cap = row.get("market_cap_usd")
        sym = "US$"
        if cap is None:
            cap, sym = row.get("market_cap"), _cs()
        cap_s = (
            f"{sym}{cap/1e12:.1f}T" if cap and cap >= 1e12 else
            f"{sym}{cap/1e9:.0f}B"  if cap and cap >= 1e9  else
            f"{sym}{cap/1e6:.0f}M"  if cap and cap >= 1e6  else ""
        )
        inner = f"{t}" + (f" {cap_s}" if cap_s else "")
        if row.get("name"):
            from src.agents.analysis.peer_comparison import short_company_name
            _nm = short_company_name(row.get("name")).replace("&", "&amp;").replace("<", "&lt;")
            inner = f"{t}<br/>{_nm}" + (f"<br/>{cap_s}" if cap_s else "")
        if _grouped and t != subject:
            inner += f"<br/>{row.get('market') or ''} · {row.get('group')}"
        hdr.append(Paragraph(_wh(inner), styles["RptLabel"]))

    rows: list[list] = [hdr]
    for metric_label, key, fmt in _METRICS:
        # A row no peer can fill compares nothing (the comps store carries no gross margin).
        if _grouped and all(peer_data.get(t, {}).get(key) is None for t in ordered if t != subject):
            continue
        row_cells = [Paragraph(metric_label, styles["RptLabel"])]
        for t in ordered:
            val = peer_data.get(t, {}).get(key)
            try:
                cell_text = fmt(val) if val is not None else "—"
            except Exception:
                cell_text = "—"
            row_cells.append(Paragraph(cell_text, styles["RptValue"]))
        rows.append(row_cells)

    col_widths = [label_w] + [tick_w] * n_tickers
    tbl = Table(rows, colWidths=col_widths, repeatRows=1)

    # Style — subject column (index 1) gets navy background
    ts = TableStyle([
        # Header row
        ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
        ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
        ("FONTNAME",      (0, 0), (-1, 0), "Helvetica-Bold"),
        # Subject column highlight
        ("BACKGROUND",    (1, 1), (1, -1), colors.HexColor("#e8f0e8")),
        ("FONTNAME",      (1, 1), (1, -1), "Helvetica-Bold"),
        # Metric label column
        ("BACKGROUND",    (0, 1), (0, -1), C_PALE),
        ("FONTNAME",      (0, 1), (0, -1), "Helvetica-Bold"),
        # Alternating rows for peer columns
        ("ROWBACKGROUNDS",(2, 1), (-1, -1), [colors.white, C_PALE]),
        # Global
        ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN",         (1, 0), (-1, -1), "CENTER"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
        ("BOX",           (0, 0), (-1, -1), 0.5, C_BLUE),
    ])
    tbl.setStyle(ts)
    return [tbl, Spacer(1, 6)]


# ── Key Financials Table (item 15) ─────────────────────────────────────────────
def _is_balance_sheet_financial_profile(profile_name) -> bool:
    """Banks, insurers, GSEs, holdcos and brokerages: the Tier 1 set the engine's
    balance-sheet-financial gate keys off, plus the Wave 6 card issuers."""
    try:
        from src.data.sector_profiles import BALANCE_SHEET_FINANCIAL_PROFILES
        return (profile_name or "") in BALANCE_SHEET_FINANCIAL_PROFILES
    except Exception:                                      # noqa: BLE001
        return False


def _key_financials_table(raw_financials: dict, styles, page_w, years: int = 5,
                          bank: bool = False, family: "str | None" = None,
                          currency: "str | None" = None) -> "Table | None":
    """Compact multi-year historical financials table (Revenue / Net Income / FCF / Net Debt).
    Returns None if raw_financials is absent or contains no parseable year-keyed data.
    `page_w` is the width available; `years` the most recent fiscal years shown.
    """
    if not raw_financials or not isinstance(raw_financials, dict):
        return None

    # Accept keys like "FY2020", "FY2021", "2020", "2021", etc. -- one column per fiscal year:
    # "FY2025 (Ending 2025-06-30)" merges into FY2025 rather than printing beside it (S68.SI).
    _ccy_raw = raw_financials.get("currency")
    from src.tools.financial_statements import normalise_period_keys
    _norm = normalise_period_keys({k: v for k, v in raw_financials.items() if isinstance(v, dict)})
    if _norm:
        raw_financials = {**_norm, **({"currency": _ccy_raw} if _ccy_raw else {})}
    fy_keys = sorted(k for k in raw_financials if isinstance(raw_financials.get(k), dict))
    if not fy_keys:
        return None
    fy_keys = fy_keys[-years:]      # the most recent fiscal years

    def _get(fy, key):
        v = raw_financials.get(fy, {})
        return v.get(key) if isinstance(v, dict) else None

    def _fcf(fy):
        # Prefer the direct free_cash_flow field (most reliable)
        fcf_direct = _get(fy, "free_cash_flow")
        if fcf_direct is not None:
            try:
                return float(fcf_direct)
            except (TypeError, ValueError):
                pass
        # Fallback: OCF - capex (field is "capital_expenditure", not "capex")
        ocf = _get(fy, "operating_cash_flow")
        cap = _get(fy, "capital_expenditure")
        if ocf is not None and cap is not None:
            try:
                return float(ocf) - abs(float(cap))
            except (TypeError, ValueError):
                pass
        return None

    # The statement currency, which can differ from the quote (A-share review 2026-12-15: SMIC reports in USD beside
    # an RMB price, and the table printed USD figures with no label). Raw records rarely carry `currency`, so the
    # caller passes the run's statement currency.
    _ccy = _strip(str(raw_financials.get("currency") or currency or "")).upper()
    hdr = [Paragraph(_wh(f"{_ccy} bn" if _ccy else "Key financials"), styles["RptLabel"])]
    for fy in fy_keys:
        hdr.append(Paragraph(_wh(_strip(str(fy))), styles["RptLabel"]))

    def _data_row(label, values):
        return [Paragraph(label, styles["RptBody"])] + [
            Paragraph(_fmt_billions(v), styles["RptValue"]) for v in values
        ]

    # Owner, 2026-09-27 (JPM production report review, then "proceed with the family
    # list"): the rows are the resolved profile FAMILY's (src/data/report_families.py). A
    # bank shows the book it is valued on, an energy name its cash and leverage, a
    # software name its margins and SBC. `bank=True` is the pre-family spelling and
    # maps to the Banks family.
    if family or bank:
        from src.data.report_families import family_rows, format_value
        _fam = family or "Banks"
        _fys, _rows = family_rows(raw_financials, _fam, years=years)
        if _rows:
            hdr = [Paragraph(_wh(f"{_ccy} bn" if _ccy else "Key financials"), styles["RptLabel"])]
            for fy in _fys:
                hdr.append(Paragraph(_wh(_strip(str(fy))), styles["RptLabel"]))
            fy_keys = _fys
            rows = [hdr] + [
                [Paragraph(label, styles["RptBody"])] + [Paragraph(format_value(v, kind), styles["RptValue"]) for v in vals]
                for label, kind, vals in _rows]
        else:
            rows = [hdr,
                    _data_row("Revenue",   [_get(fy, "revenue")    for fy in fy_keys]),
                    _data_row("Net Income", [_get(fy, "net_income") for fy in fy_keys])]
    else:
        rows = [
            hdr,
            _data_row("Revenue",          [_get(fy, "revenue")          for fy in fy_keys]),
            _data_row("Net Income",        [_get(fy, "net_income")        for fy in fy_keys]),
            _data_row("FCF",               [_fcf(fy)                      for fy in fy_keys]),
            _data_row("Net debt", [_get(fy, "net_debt")          for fy in fy_keys]),
        ]

    label_w = page_w * (0.34 if page_w < 260 else 0.22)
    data_w  = (page_w - label_w) / len(fy_keys)
    t = Table(rows, colWidths=[label_w] + [data_w] * len(fy_keys), hAlign="LEFT", repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
        ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
        ("FONTNAME",      (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING",    (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LEFTPADDING",   (0, 0), (-1, -1), 3),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 3),
        ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, C_PALE]),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
        ("ALIGN",         (1, 0), (-1, -1), "RIGHT"),
    ]))
    return t


# ── Intelligence Signals summary (Phase 2.5 — item I) ─────────────────────────
def _getv(obj, key, default=None):
    """Uniform getter: works on both Pydantic model instances and plain dicts."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _flag_colour(flag: str) -> str:
    """Return an HTML hex colour string matching the flag severity."""
    f = str(flag).upper()
    if f in ("RED", "HIGH", "HEAVILY_SHORTED", "INCREASING"):
        return "#0d1b2a"                                   # monochrome: severity is in the word, not the colour
    if f in ("AMBER", "MEDIUM", "MODERATELY_SHORTED", "STABLE"):
        return "#424242"
    if f in ("GREEN", "LOW", "LOW_SHORT_INTEREST", "DECREASING", "IMPROVING"):
        return "#555555"
    return "#555555"


def _flag_cell(flag: str, styles) -> "Paragraph":
    colour = _flag_colour(flag)
    return Paragraph(f'<font color="{colour}"><b>{_strip(str(flag))}</b></font>', styles["RptValue"])


def _intel_summary(
    ticker: str,
    short_int: dict,
    earn_q: dict,
    insider_act: dict = {},
    news_sent: dict = {},
    analyst_rev: dict = {},
    styles = None,
    page_w: float = 500,
) -> list:
    """Compact intelligence table: all five Phase 2.5 signal rows.
    Rows: Earnings Quality, Short Interest, Insider Activity, News Sentiment, Analyst Revisions.
    Returns [] if all sources are empty / absent.
    """
    if not short_int and not earn_q and not insider_act and not news_sent and not analyst_rev:
        return []

    rows = [[
        Paragraph(_wh("INTELLIGENCE"),       styles["RptLabel"]),
        Paragraph(_wh("Signal"),             styles["RptLabel"]),
        Paragraph(_wh("Score / Value"),      styles["RptLabel"]),
        Paragraph(_wh("Key Metrics"),        styles["RptLabel"]),
        Paragraph(_wh("Flags"),              styles["RptLabel"]),
    ]]

    # ── Earnings Quality row ──────────────────────────────────────────────────
    if earn_q:
        score   = _getv(earn_q, "overall_quality_score")
        verdict = _strip(str(_getv(earn_q, "quality_verdict", "—")))
        accrual = _strip(str(_getv(earn_q, "accrual_flag",       "—")))
        cash_cv = _strip(str(_getv(earn_q, "cash_conversion_flag","—")))
        fcf_ni  = _strip(str(_getv(earn_q, "fcf_ni_divergence",   "—")))
        sbc     = _strip(str(_getv(earn_q, "sbc_drag_flag",       "—")))
        score_s = f"{score:.1f}/10" if isinstance(score, (int, float)) else "—"
        metrics = f"Accrual: {accrual}  |  Cash Conv: {cash_cv}  |  DSO: {_strip(str(_getv(earn_q,'dso_trend','—')))}"
        flags_s = f"FCF/NI: {fcf_ni}  |  SBC drag: {sbc}"
        rows.append([
            Paragraph("Earnings Quality",   styles["RptBody"]),
            _flag_cell(verdict,              styles),
            Paragraph(score_s,              styles["RptValue"]),
            Paragraph(metrics,              styles["RptBody"]),
            Paragraph(flags_s,              styles["RptBody"]),
        ])

    # ── Short Interest row ────────────────────────────────────────────────────
    if short_int:
        signal  = _strip(str(_getv(short_int, "signal",               "—")))
        sf_pct  = _getv(short_int, "short_float_pct")
        dtc     = _getv(short_int, "days_to_cover")
        trend   = _strip(str(_getv(short_int, "short_interest_trend",  "—")))
        squeeze = bool(_getv(short_int, "squeeze_risk",  False))
        crowded = bool(_getv(short_int, "crowded_trade", False))
        sf_s    = f"{sf_pct:.1f}% of float" if isinstance(sf_pct, (int, float)) else "—"
        dtc_s   = f"DTC {dtc:.1f}d" if isinstance(dtc, (int, float)) else ""
        score_s = f"{sf_s}  |  {dtc_s}" if dtc_s else sf_s
        extra   = []
        if squeeze:  extra.append("⚠ Squeeze risk")
        if crowded:  extra.append("⚠ Crowded trade")
        flags_s = "  |  ".join(extra) if extra else f"Trend: {trend}"
        rows.append([
            Paragraph("Short Interest",     styles["RptBody"]),
            _flag_cell(signal,               styles),
            Paragraph(score_s,              styles["RptValue"]),
            Paragraph(f"Trend: {trend}",    styles["RptBody"]),
            Paragraph(flags_s,              styles["RptBody"]),
        ])

    # ── Insider Activity row (Phase 2.5) ──────────────────────────────────────
    if insider_act:
        ia_signal   = _strip(str(_getv(insider_act, "signal",             "—")))
        net_12m     = _getv(insider_act, "net_buying_12m_usd", 0.0)
        bsr         = _getv(insider_act, "buy_sell_ratio_12m", 0.0)
        cluster     = bool(_getv(insider_act, "cluster_buy", False))
        conv_sell   = bool(_getv(insider_act, "conviction_sell_flag", False))
        src         = _strip(str(_getv(insider_act, "data_source", "—")))
        net_s       = (
            f"{_cs()}{net_12m/1e6:+.1f}M net 12m" if isinstance(net_12m, (int, float)) else "—"
        )
        bsr_s       = f"B/S ratio: {bsr:.1f}x" if isinstance(bsr, (int, float)) else ""
        score_s     = f"{net_s}  |  {bsr_s}" if bsr_s else net_s
        extra_ia    = []
        if cluster:    extra_ia.append("Cluster buy")
        if conv_sell:  extra_ia.append("⚠ Conviction sell")
        flags_s     = "  |  ".join(extra_ia) if extra_ia else f"Source: {src}"
        rows.append([
            Paragraph("Insider Activity",   styles["RptBody"]),
            _flag_cell(ia_signal,            styles),
            Paragraph(score_s,              styles["RptValue"]),
            Paragraph(f"Source: {src}",     styles["RptBody"]),
            Paragraph(flags_s,              styles["RptBody"]),
        ])

    # ── News Sentiment row (Phase 2.5) ────────────────────────────────────────
    if news_sent:
        ns_signal   = _strip(str(_getv(news_sent, "signal",               "—")))
        composite   = _getv(news_sent, "composite_score", 0.0)
        art_count   = _getv(news_sent, "article_count",   0)
        pr_signal   = _strip(str(_getv(news_sent, "press_release_signal", "—")))
        vol_spike   = bool(_getv(news_sent, "volume_spike", False))
        headlines   = _getv(news_sent, "top_headlines", [])
        comp_s      = f"{composite:+.3f}" if isinstance(composite, (int, float)) else "—"
        art_s       = f"{art_count} articles" if isinstance(art_count, int) else ""
        score_s     = f"Score: {comp_s}  |  {art_s}" if art_s else f"Score: {comp_s}"
        hl_s        = headlines[0] if headlines else f"PR signal: {pr_signal}"
        extra_ns    = ["⚠ Vol spike"] if vol_spike else []
        flags_s     = "  |  ".join(extra_ns) if extra_ns else f"PR: {pr_signal}"
        rows.append([
            Paragraph("News Sentiment",     styles["RptBody"]),
            _flag_cell(ns_signal,            styles),
            Paragraph(score_s,              styles["RptValue"]),
            Paragraph(hl_s[:80] if hl_s else "—", styles["RptBody"]),
            Paragraph(flags_s,              styles["RptBody"]),
        ])

    # ── Analyst Revisions row (Phase 2.5) ─────────────────────────────────────
    if analyst_rev:
        rev_dir     = _strip(str(_getv(analyst_rev, "revision_direction",  "—")))
        streak      = _getv(analyst_rev, "surprise_streak", 0)
        streak_dir  = _strip(str(_getv(analyst_rev, "surprise_direction",  "—")))
        dispersion  = _strip(str(_getv(analyst_rev, "estimate_dispersion", "—")))
        ana_count   = _getv(analyst_rev, "analyst_count", 0)
        streak_s    = (
            f"{streak:+d} {'beats' if streak > 0 else 'misses'}" if streak != 0 else "No streak"
        )
        score_s     = f"{streak_s}  |  {ana_count} analysts" if ana_count else streak_s
        metrics_s   = f"Direction: {streak_dir}  |  Dispersion: {dispersion}"
        rows.append([
            Paragraph("Analyst Revisions",  styles["RptBody"]),
            _flag_cell(rev_dir,              styles),
            Paragraph(score_s,              styles["RptValue"]),
            Paragraph(metrics_s,            styles["RptBody"]),
            Paragraph(f"Dispersion: {dispersion}", styles["RptBody"]),
        ])

    if len(rows) == 1:
        return []   # header only — nothing to show

    cw = [page_w * 0.18, page_w * 0.18, page_w * 0.16, page_w * 0.28, page_w * 0.20]
    t  = Table(rows, colWidths=cw, hAlign="LEFT", repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
        ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
        ("FONTNAME",      (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, C_PALE]),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
    ]))
    return [t, Spacer(1, 6)]


# ── VGPM Scorecard ─────────────────────────────────────────────────────────────

# Grade colour palette
_GRADE_STYLES = {
    "A+": (colors.HexColor("#15803d"), colors.white),        # dark green / white
    "A":  (colors.HexColor("#22c55e"), colors.white),        # green / white
    "A-": (colors.HexColor("#bbf7d0"), colors.HexColor("#14532d")),  # light green / dark
    "B+": (colors.HexColor("#eab308"), colors.HexColor("#1c1917")),  # yellow / dark
    "B":  (colors.HexColor("#eab308"), colors.HexColor("#1c1917")),
    "B-": (colors.HexColor("#eab308"), colors.HexColor("#1c1917")),
    "C":  (colors.HexColor("#7f1d1d"), colors.white),        # maroon / white
    "D":  (colors.HexColor("#dc2626"), colors.white),        # red / white
}

def _score_to_grade(score: float) -> str:
    """Map 0–100 composite score to letter grade."""
    if score >= 90: return "A+"
    if score >= 80: return "A"
    if score >= 70: return "A-"
    if score >= 60: return "B+"
    if score >= 50: return "B"
    if score >= 40: return "B-"
    if score >= 28: return "C"
    return "D"


def _compute_vgpm(
    dcf_ticker: dict,
    scen_ticker: dict,
    raw_financials: dict,
    dcf_cal: dict,
    insider_summary: str,
    sector: str | None = None,
) -> dict:
    """
    Compute Valuation / Growth / Profitability / Momentum scores (0–100 each).
    Returns a dict keyed by dimension with 'score', 'grade', and 'subs' (sub-metric lines).
    All inputs are already available in state at PDF render time — no extra API calls.

    `sector` (added 2026-05-21) routes 4 of the 12 sub-scores to per-sector
    threshold tables (v3 / g1 / p1 / p2). Pre-fix these were cross-sector
    universal — a Bank with 8% growth and a Tech with 8% growth both hit
    the same B-band sub-score, washing out sector dynamics and collapsing
    letter grades to the B/B+/B- band. Sector-aware bands restore signal:
    Utility 5%-growth = A, Tech 5%-growth = B-band. See
    src/utils/vgpm_thresholds.py for the per-sector bands.

    When sector is None / unknown, falls back to "Technology" (the safe
    default — most aggressive thresholds, no regressions on saved runs
    that lack sector metadata).
    """
    from src.utils.vgpm_thresholds import (
        score_fcf_margin,
        score_growth,
        score_p_fcf,
        score_roic_spread,
    )
    base       = dcf_ticker.get("base") or {}
    current_p  = scen_ticker.get("current_price") or 0
    base_iv    = base.get("intrinsic_value") or 0
    # Analyst review 2026-12-09 (one WACC per report): no stand-in 10% when the run has no WACC -- the spread is N/A.
    wacc       = dcf_ticker.get("wacc") or None
    shares     = dcf_ticker.get("shares_outstanding") or 0
    rev_base   = dcf_ticker.get("revenue_base") or 0
    fcf_margin = dcf_ticker.get("fcf_margin_base") or 0
    growth     = base.get("growth_rate") or 0
    upside_pct = _iv_upside_pct(scen_ticker) or 0
    bull_fv    = _engine_scenario(scen_ticker, dcf_ticker, "bull")[0] or 0
    bear_fv    = _engine_scenario(scen_ticker, dcf_ticker, "bear")[0] or 0

    # ── Helper: clamp score to 0-100 ────────────────────────────────────────
    def _clamp(v): return max(0.0, min(100.0, float(v)))

    # ══════════════════════════════════════════════════════════════════════════
    # VALUATION  (DCF MoS 40% · EV Upside 35% · P/FCF 25%)
    # ══════════════════════════════════════════════════════════════════════════
    # Sub 1: DCF Margin of Safety
    mos = ((base_iv - current_p) / current_p * 100) if current_p > 0 and base_iv else 0
    if   mos >  40: v1 = 95
    elif mos >  20: v1 = 80
    elif mos >   0: v1 = 62
    elif mos > -20: v1 = 42
    elif mos > -40: v1 = 22
    else:           v1 = 8
    mos_lbl = f"DCF MoS: {mos:+.0f}%"

    # Sub 2: Scenario EV Upside
    if   upside_pct >  35: v2 = 95
    elif upside_pct >  20: v2 = 80
    elif upside_pct >   5: v2 = 65
    elif upside_pct >  -5: v2 = 50
    elif upside_pct > -20: v2 = 30
    else:                  v2 = 12
    ev_lbl = f"EV (Expected Value) upside: {upside_pct:+.1f}%"

    # Sub 3: P/FCF (forward; skip if negative FCF). SECTOR-AWARE bands.
    if shares > 0 and rev_base > 0 and fcf_margin > 0:
        fcf_ps  = rev_base * fcf_margin / shares
        p_fcf   = current_p / fcf_ps if fcf_ps > 0 else None
    else:
        p_fcf = None
    v3 = score_p_fcf(p_fcf, sector)
    if p_fcf is None:
        pfcf_lbl = "P/FCF: N/A (neg)"
    else:
        pfcf_lbl = f"P/FCF: {p_fcf:.1f}×"

    val_score = _clamp(v1 * 0.40 + v2 * 0.35 + v3 * 0.25)

    # ══════════════════════════════════════════════════════════════════════════
    # GROWTH  (Revenue growth 45% · Bull/Bear asymmetry 30% · Data confidence 25%)
    # ══════════════════════════════════════════════════════════════════════════
    # Sub 1: Revenue growth rate used in DCF (guided > analyst > historical).
    # SECTOR-AWARE: Utility 5% = A; Tech 5% = B-band. See vgpm_thresholds.
    gr_pct = growth * 100
    g1 = score_growth(gr_pct, sector)
    # Owner, 2026-11-27: the grade keeps this input (no conviction/sizing change); the label says what it
    # is -- the single base-case growth input, not the DCF's year-by-year schedule and not a trailing CAGR.
    gr_lbl = f"Base growth input: {gr_pct:+.1f}%"

    # Sub 2: Bull / Bear asymmetry (upside leverage)
    if bear_fv and bear_fv > 0 and bull_fv:
        asym = bull_fv / bear_fv
        if   asym > 3.0: g2 = 92
        elif asym > 2.0: g2 = 78
        elif asym > 1.5: g2 = 62
        elif asym > 1.0: g2 = 48
        else:            g2 = 25
        asym_lbl = f"Bull/Bear: {asym:.1f}×"
    else:
        g2 = 50; asym_lbl = "Bull/Bear: N/A"

    # Sub 3: Growth data confidence (guided=95, analyst=75, historical=50)
    data_src = dcf_ticker.get("data_source", "historical")
    if   data_src == "guided":   g3 = 92; src_lbl = "Source: guided"
    elif data_src == "analyst":  g3 = 74; src_lbl = "Source: analyst est"
    else:                        g3 = 50; src_lbl = "Source: historical"

    grw_score = _clamp(g1 * 0.45 + g2 * 0.30 + g3 * 0.25)

    # ══════════════════════════════════════════════════════════════════════════
    # PROFITABILITY  (FCF Margin 50% · ROIC proxy 30% · Margin trend 20%)
    # ══════════════════════════════════════════════════════════════════════════
    # Sub 1: FCF Margin. SECTOR-AWARE bands — Tech 12% = B+, Utility 12% = A+.
    fm_pct = fcf_margin * 100
    p1 = score_fcf_margin(fm_pct, sector)
    fm_lbl = f"FCF margin: {fm_pct:.1f}%"

    # Sub 2: ROIC proxy from most recent raw_financials
    # ROIC ≈ net_income / (revenue × 0.35)  — rough invested-capital proxy
    _ni, _rev = 0.0, 0.0
    for yr in sorted(raw_financials.keys(), reverse=True)[:1]:
        yr_data = raw_financials.get(yr) or {}
        if isinstance(yr_data, dict):
            _ni  = float(yr_data.get("net_income") or 0)
            _rev = float(yr_data.get("revenue")    or 0)
    if _rev > 0 and isinstance(wacc, (int, float)) and wacc > 0:
        roic_proxy = _ni / (_rev * 0.35)
        roic_spread = roic_proxy - wacc
        # SECTOR-AWARE: Bank +2pp spread = A; Tech needs +15pp for the
        # same letter grade. Reflects sector ROIC norms.
        p2 = score_roic_spread(roic_spread, sector)
        roic_lbl = f"ROIC−WACC: {roic_spread*100:+.1f}pp"
    else:
        p2 = 45; roic_lbl = "ROIC−WACC: N/A"

    # Sub 3: Margin trend from DCF calibration signal
    margin_dir = (dcf_cal.get("margin_direction") or "stable").lower()
    if   "expan" in margin_dir: p3 = 85;  mtrd_lbl = "Margin trend: ↑"
    elif "comp"  in margin_dir: p3 = 25;  mtrd_lbl = "Margin trend: ↓"
    else:                       p3 = 55;  mtrd_lbl = "Margin trend: →"

    prof_score = _clamp(p1 * 0.50 + p2 * 0.30 + p3 * 0.20)

    # ══════════════════════════════════════════════════════════════════════════
    # MOMENTUM  (Scenario upside 40% · Insider activity 35% · Risk flag 25%)
    # ══════════════════════════════════════════════════════════════════════════
    # Sub 1: Scenario EV Upside (reused from valuation — forward-looking signal)
    if   upside_pct >  35: m1 = 95
    elif upside_pct >  20: m1 = 80
    elif upside_pct >   5: m1 = 62
    elif upside_pct >  -5: m1 = 50
    elif upside_pct > -20: m1 = 30
    else:                  m1 = 12
    mom_ev_lbl = f"EV (Expected Value) upside: {upside_pct:+.1f}%"

    # Sub 2: Insider activity from insider_summary text
    # Guard: insider_summary may arrive as a dict if the pipeline stores structured
    # insider data — stringify before calling .lower() to prevent AttributeError.
    _ins_raw_inner = insider_summary if isinstance(insider_summary, str) else str(insider_summary or "")
    _ins = _ins_raw_inner.lower()
    _buy_words  = ["buy", "purchas", "acquir", "accumul"]
    _sell_words = ["sell", "sold", "disposed", "transfer"]
    _n_buy  = sum(_ins.count(w) for w in _buy_words)
    _n_sell = sum(_ins.count(w) for w in _sell_words)
    if   _n_buy  > _n_sell + 1: m2 = 82; ins_lbl = "Insider: net buying ↑"
    elif _n_sell > _n_buy  + 1: m2 = 22; ins_lbl = "Insider: net selling ↓"
    else:                        m2 = 50; ins_lbl = "Insider: neutral →"

    # Sub 3: Deep-research risk flag
    risk_flag = (dcf_cal.get("risk_flag") or "MEDIUM").upper()
    if   risk_flag == "LOW":    m3 = 80; rf_lbl = "Risk flag: LOW"
    elif risk_flag == "HIGH":   m3 = 22; rf_lbl = "Risk flag: HIGH"
    else:                       m3 = 52; rf_lbl = "Risk flag: MEDIUM"

    mom_score = _clamp(m1 * 0.40 + m2 * 0.35 + m3 * 0.25)

    def _dim(score, subs):
        return {"score": round(score, 1), "grade": _score_to_grade(score), "subs": subs}

    return {
        "valuation":     _dim(val_score,  [mos_lbl, ev_lbl,    pfcf_lbl]),
        "growth":        _dim(grw_score,  [gr_lbl,  asym_lbl,  src_lbl]),
        "profitability": _dim(prof_score, [fm_lbl,  roic_lbl,  mtrd_lbl]),
        "momentum":      _dim(mom_score,  [mom_ev_lbl, ins_lbl, rf_lbl]),
    }


def _fmt_hex(colour) -> str:
    """Convert a ReportLab Color to hex string for inline XML markup."""
    try:
        r = int(colour.red   * 255)
        g = int(colour.green * 255)
        b = int(colour.blue  * 255)
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return "#888888"


def _margin_delta_abs(scenario: dict) -> float:
    """The ONE-SHOT absolute FCF-margin delta the engine applied to every year.

    Published as ``margin_delta_absolute`` since 2026-09-17. Archived runs carry
    only the earlier misnomer ``margin_delta_per_year`` — but that key always
    held this same one-shot value: dcf_agent called ``_project_dcf`` with
    ``margin_delta_per_year=0.0`` (commented "superseded by md_abs") and
    ``margin_delta_absolute=md_abs``, then published ``md_abs`` under the
    per-year name. So both keys are read with identical semantics, and neither
    is ever scaled by ``t``.

    That scaling was the bug this helper exists to prevent. Both sensitivity
    grids below rebuilt the projection as ``margin + delta * t``, drifting the
    margin over ten years when the engine holds it flat after one step.

    How far that reached is worth stating precisely, because it is narrower than
    it looks and wider than nothing. Both grids read ``dcf_ticker["base"]``, so
    the delta they mis-scaled is the BASE scenario's — which is
    ``guidance_margin_adj``, and is 0 for every one of the 14 golden fixtures and
    for any run where management guidance does not move the margin. ``0 * t`` is
    still 0, so for those runs the two formulas agree exactly and the misreading
    produced identical output. It was latent, not inert.

    For a guided name whose base delta is non-zero it was very much live. On a
    synthetic base with ``md = -0.04`` the old grid's centre cell read -$0.75
    against the engine's +$4.14 (a 118% divergence); at ``md = +0.04``, +$13.93
    against +$6.26 (123%). And the divergence the grid's own ``_sens_warn`` check
    exists to report would have fired with a diagnosis blaming "revenue_base or
    shares_outstanding unit mismatch (check FX conversion)" — sending the reader
    to two fields that were perfectly fine. ``tests/test_valuation_fixes_0917e.py``
    pins the corrected identity and transcribes the old closure as the control.

    The third consumer, ``_section_2f``'s traceability table, had the arithmetic
    right all along (``base + delta``, one step) and the LABEL wrong: it printed
    ``±X.XX%/yr`` under a row headed "Margin delta / year", telling the reader
    the margin kept moving every year when the engine moves it once. That one was
    unconditional — it misdescribed every PDF ever produced.
    """
    v = scenario.get("margin_delta_absolute")
    if v is None:
        v = scenario.get("margin_delta_per_year", 0.0)
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _dcf_assumptions_used(scenario: dict) -> dict:
    """The growth and FCF-margin figures the DCF leg actually discounted.

    Owner rule: no display-only valuation. ``growth_rate`` / ``fcf_margin_start``
    are the legacy single-value inputs; when the guidance forecast is active the
    DCF runs on its own year-by-year schedules instead (Z74.SI base: legacy
    4.5% / 17.7% vs Y1 growth 3.5%, 5-yr CAGR 2.7%, Y1 margin 8.3% used). The
    used figures are ``leg_inputs.DCF.projection_rows`` (growth_pct,
    fcf_margin per year — the rows pv_fcf is computed on). Growth falls back
    to ``leg_inputs.DCF.growth_schedule``; the legacy fields are read only when
    no schedule exists (archived runs). Mirrors app/frontend/src/lib/
    dcfAssumptions.ts so web and PDF print the same numbers.

    Returns ``{source: "schedule"|"legacy", y1_growth, cagr5, y1_margin,
    terminal_margin, years}`` (fractions, None when unknown).
    """
    def _f(v):
        try:
            x = float(v)
        except (TypeError, ValueError):
            return None
        return x if x == x and x not in (float("inf"), float("-inf")) else None

    scenario = scenario or {}
    leg = ((scenario.get("leg_inputs") or {}).get("DCF")) or {}
    rows = leg.get("projection_rows") or []
    if not isinstance(rows, list):
        rows = []
    growths = [_f((r or {}).get("growth_pct")) for r in rows if isinstance(r, dict)]
    if not any(g is not None for g in growths) and isinstance(leg.get("growth_schedule"), list):
        growths = [_f(g) for g in leg["growth_schedule"]]
    margins = [_f((r or {}).get("fcf_margin")) for r in rows if isinstance(r, dict)]
    has_g = bool(growths) and growths[0] is not None
    has_m = bool(margins) and margins[0] is not None

    if not has_g and not has_m:
        return {
            "source": "legacy",
            "y1_growth": _f(scenario.get("growth_rate")),
            "cagr5": None,
            "y1_margin": _f(scenario.get("fcf_margin_start")),
            "terminal_margin": None,
            "years": 0,
        }

    cagr5 = None
    if has_g and len(growths) >= 5 and all(g is not None for g in growths[:5]):
        f = 1.0
        for g in growths[:5]:
            f *= 1.0 + g
        cagr5 = f ** (1.0 / 5.0) - 1.0 if f > 0 else None
    return {
        "source": "schedule",
        "y1_growth": growths[0] if has_g else _f(scenario.get("growth_rate")),
        "cagr5": cagr5,
        "y1_margin": margins[0] if has_m else _f(scenario.get("fcf_margin_start")),
        "terminal_margin": margins[-1] if has_m else None,
        "years": len(margins) if has_m else len(growths),
    }


# ── Markdown rendering helpers ──────────────────────────────────────────────

def _md_inline(text: str) -> str:
    """Convert **bold** and *italic* markdown in already-HTML-escaped text.
    Must be called AFTER html.escape() so the tags we insert aren't re-escaped.
    """
    # Bold: **text**
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text, flags=re.DOTALL)
    # Italic: *text* (not already wrapped by bold)
    text = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', r'<i>\1</i>', text)
    return text


def _is_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.endswith("|") and s.count("|") >= 2


def _is_separator_row(line: str) -> bool:
    if not _is_table_row(line):
        return False
    cells = [c.strip() for c in line.strip()[1:-1].split("|")]
    return all(re.fullmatch(r"[-:]+", c) for c in cells if c)


def _parse_md_table(lines: list, page_w: float, styles) -> "Table | None":
    """Convert a list of raw markdown table lines into a styled ReportLab Table."""
    data_rows: list = []
    is_header = True
    for line in lines:
        if _is_separator_row(line):
            is_header = False
            continue
        cells = [c.strip() for c in line.strip()[1:-1].split("|")]
        rl_row = []
        for c in cells:
            formatted = _md_inline(html.escape(c))
            if is_header:
                rl_row.append(Paragraph(f"<b>{formatted}</b>", styles["RptLabel"]))
            else:
                rl_row.append(Paragraph(formatted, styles["RptBody"]))
        data_rows.append(rl_row)

    if not data_rows:
        return None

    ncols = max(len(r) for r in data_rows)
    for row in data_rows:          # normalise ragged rows
        while len(row) < ncols:
            row.append(Paragraph("", styles["RptBody"]))

    col_w = page_w / ncols
    t = Table(data_rows, colWidths=[col_w] * ncols, hAlign="LEFT", repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
        ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
        ("FONTNAME",      (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, C_PALE]),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
        ("GRID",          (0, 0), (-1, -1), 0.25, C_LGREY),
    ]))
    return t


_BRIEF_TITLE_RE = re.compile(
    r"\s*#*\s*(?:SECTION\s+\d+\s*[\u2014\-]\s*)?INDUSTRY INTELLIGENCE BRIEF\s*", re.I)


_LATEX_MATH_RE = re.compile(r"\$([^$\n]{1,200}?(?:=|\\[a-zA-Z%])[^$\n]{0,200}?)\$")


def _strip_latex(text: str) -> str:
    """LaTeX the model wrote into a brief (A-share review 2026-12-15, Hengrui: "$310.34 / 7.71 = 40.25$",
    "$11.37\\% - 8.5\\% = 2.87\\%$"): the math delimiters go -- a "$" reads as US dollars on an RMB report -- and the
    common escapes become their characters. A "$" amount with no math inside ("$5.2bn") is left alone."""
    if not text or ("$" not in text and "\\" not in text):
        return text
    text = _LATEX_MATH_RE.sub(lambda m: m.group(1), text)
    for a, b in (("\\%", "%"), ("\\times", "×"), ("\\cdot", "·"), ("\\approx", "≈"), ("\\,", " "),
                 ("\\text{", "{"), ("\\left", ""), ("\\right", "")):
        text = text.replace(a, b)
    return text


def _render_md_block(
    text: str,
    story: list,
    styles,
    page_w: float,
    collector=None,
) -> None:
    """Render a block of LLM-generated markdown into the ReportLab story.

    Handles:
      - Markdown tables  (| col | col |  +  |---|---|  separator rows)
      - ATX headings     (# / ## / ###)
      - Horizontal rules (--- or === lines)
      - Inline bold      (**text**)
      - Inline italic    (*text*)
      - Blank lines      → small spacer
    """
    lines = [l for l in _strip_latex(_ANSI_RE.sub("", text)).splitlines() if not _BRIEF_TITLE_RE.fullmatch(l)]
    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()

        if not stripped:
            story.append(Spacer(1, 3))
            i += 1
            continue

        # ── Markdown table: collect all consecutive table/separator lines ──
        if _is_table_row(stripped):
            table_lines = []
            while i < len(lines):
                tl = lines[i].strip()
                if _is_table_row(tl) or _is_separator_row(tl):
                    table_lines.append(tl)
                    i += 1
                else:
                    break
            tbl = _parse_md_table(table_lines, page_w, styles)
            if tbl:
                story.append(tbl)
                story.append(Spacer(1, 4))
            continue

        # ── Standalone horizontal rule ──
        if re.fullmatch(r"[-=\u2500-\u257f\u25a0]{3,}\s*", stripped):
            story.append(_hr())
            i += 1
            continue

        # ── ATX headings ──
        for prefix, n in (("### ", 3), ("## ", 2), ("# ", 1)):
            if stripped.startswith(prefix):
                content = _md_inline(html.escape(stripped[n + 1:]))
                story.append(Paragraph(content, styles["RptSubsection"]))
                i += 1
                break
        else:
            # ── Regular body text with inline markdown ──
            if collector:
                collector(stripped)
            formatted = _md_inline(html.escape(stripped))
            story.append(Paragraph(formatted, styles["RptBody"]))
            i += 1


# ── Valuation Analysis (DCF, blend, assumptions, projection) ─────────────────

def _model_notes(dcf_data: dict) -> list:
    """The engine's forward flags for one ticker: base first, then bear and bull, deduped (owner, 2026-09-26)."""
    notes = list((dcf_data or {}).get("forward_flags") or [])
    for _sc in ("base", "bear", "bull"):
        for _f in (((dcf_data or {}).get(_sc) or {}).get("forward_flags") or []):
            if _f not in notes:
                notes.append(_f)
    return notes


def _backtest_text(note) -> str:
    """The T-1 backtest note in plain words: 'Calibration Error: ' / 'T-1 passed on outcome (blended): ' prefixes dropped."""
    t = str(note or "").strip()
    for pre in ("Calibration Error:", "T-1 passed on outcome (blended):"):
        if t.startswith(pre):
            t = t[len(pre):].strip()
    return t.replace("T-1 blended IV", "Prior-year blended IV", 1)


def _model_notes_appendix(result: dict, tickers, styles, page_w: float) -> list:
    """APPENDIX -- MODEL NOTES: the engine notes moved off the valuation page (CFA review 2026-12), one bullet each."""
    out: list = []
    dr = result.get("dcf_range") or {}
    multi = len(list(tickers)) > 1
    for t in tickers:
        notes = _model_notes(dr.get(t) or {})
        if not notes:
            continue
        if multi:
            out.append(Paragraph(f"Ticker: {t}", styles["RptSubsection"]))
        for n in notes:
            out.append(Paragraph(_strip(str(n)), styles["RptSource"], bulletText="•"))
    if out:
        out = _section_header("APPENDIX — MODEL NOTES", page_w) + [
            Paragraph("Inputs the engine adjusted, replaced or flagged for this valuation, as recorded by the model.",
                      styles["RptBody"]), Spacer(1, 3)] + out
    return out


def _section_2f(
    ticker: str,
    dcf_data: dict,
    decision: dict,
    scenario: dict,
    styles,
    page_w: float,
) -> list:
    """Build Section 2f — Valuation Model flowables. Returns [] if no DCF data."""
    story = []
    if not dcf_data or not dcf_data.get("base"):
        story.append(Paragraph(
            "Valuation model not available for this ticker (insufficient financial history).",
            styles["RptBody"],
        ))
        return story

    bear  = dcf_data.get("bear", {})
    base  = dcf_data.get("base", {})
    bull  = dcf_data.get("bull", {})
    wacc  = dcf_data.get("wacc")          # None prints "—", never a 0.0% WACC (review 2026-12-09)
    profile  = dcf_data.get("profile", "—")
    data_src = dcf_data.get("data_source", "—")
    cal_err  = dcf_data.get("calibration_error", False)
    cal_note = dcf_data.get("calibration_note", "")
    # Owner, 2026-09-26 (audit): flags live on each scenario; the ticker level
    # carried none, so no flag ever printed. Base first, then the others, deduped.
    fwd_flags = _model_notes(dcf_data)
    shares   = dcf_data.get("shares_outstanding", 0)
    net_debt = dcf_data.get("net_debt", None)
    revenue_base = dcf_data.get("revenue_base", 0)
    proj_rows = dcf_data.get("projection_rows", [])
    reported_currency = dcf_data.get("reported_currency", "USD") or "USD"
    fx_rate   = dcf_data.get("fx_rate", 1.0) or 1.0
    fx_note   = dcf_data.get("fx_note", "") or ""

    # ── Header info block ────────────────────────────────────────────────────
    # The T-1 gate re-runs today's methodology on the previous fiscal year and
    # compares it with the price at that year end: a backtest of the method,
    # not today's valuation. A skipped test is neither a pass nor a miss.
    if cal_err:
        cal_status, cal_color = "MISS", C_AMBER
    elif str(cal_note).startswith("Skipped"):
        cal_status, cal_color = "SKIPPED", colors.black
    else:
        cal_status, cal_color = "PASS", C_GREEN

    ds_display = (data_src.replace("analyst", "Analyst consensus")
                          .replace("historical", "Historical CAGR")
                          .replace("guided", "Company guidance"))

    header_rows = [
        ("Profile",        _strip(profile)),
        ("Data Source",    _strip(ds_display)),
        # CFA review 2026-12: the retired macro modifier is no longer printed (no display-only figures), and the
        # backtest note prints whole -- a 120-character cut left an unclosed bracket mid-sentence.
        ("Methodology Backtest", f"{cal_status}  {_strip(_backtest_text(cal_note))}"),
    ]
    if reported_currency != "USD":
        fx_display = f"{dcf_data.get('source_currency') or reported_currency}→{dcf_data.get('trading_currency') or reported_currency} @ {fx_rate:.4f}  |  {_strip(fx_note[:100])}"
        header_rows.insert(1, ("Currency (FX)", fx_display))
    if fwd_flags:
        # CFA review 2026-12: the engine notes (500-900 words) moved off the valuation page to the Model Notes appendix.
        header_rows.append(("Model notes", f"{len(fwd_flags)} engine notes on inputs and adjustments: see Appendix "
                                           f"(Model notes) and the workbook."))

    col1 = page_w * 0.22
    col2 = page_w * 0.78
    h_data = []
    for label, val in header_rows:
        is_cal = label == "Methodology Backtest"
        val_style = ParagraphStyle(
            name=f"_cal_{label}",
            parent=styles["RptValue"],
            textColor=cal_color if is_cal else colors.black,
            fontName="Helvetica-Bold" if is_cal else "Helvetica",
        )
        h_data.append([
            Paragraph(label, styles["RptLabel"]),
            Paragraph(val, val_style),
        ])
    ht = Table(h_data, colWidths=[col1, col2], hAlign="LEFT")
    ht.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, C_PALE]),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
        ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
    ]))
    story.append(ht)
    story.append(Spacer(1, 6))

    # ── A. Multi-Method Blended Intrinsic Value (§6 of valuation framework) ─────
    # Each method has DISTINCT bear/base/bull values — blending occurs at the BOTTOM.
    # Per-method values come from dcf_agent's method_iv_table (stored per scenario).
    story.append(Paragraph("A — Multi-Method Blended Intrinsic Value (§6)", styles["RptSubsection"]))

    # P1.1 — Valuation profile: anchor method + rationale
    _anchor_method    = dcf_data.get("anchor_method", "")
    _profile_rationale = _current_profile_rationale(dcf_data.get("profile")) or dcf_data.get("profile_rationale", "")
    if _anchor_method or _profile_rationale:
        _prof_header = (
            f"<b>Valuation Profile:</b> {profile}"
            + (f"  |  <b>Primary Anchor:</b> {_anchor_method}" if _anchor_method else "")
        )
        story.append(Paragraph(_prof_header, styles["RptBody"]))
        if _profile_rationale:
            story.append(Paragraph(
                f"<i>Profile rationale:</i> {_profile_rationale}",
                styles["RptBody"],
            ))
        story.append(Spacer(1, 4))

    bear_iv = bear.get("intrinsic_value", 0)
    base_iv = base.get("intrinsic_value", 0)
    bull_iv = bull.get("intrinsic_value", 0)
    methods_count = base.get("methods_count", 1)

    current_price = scenario.get("current_price") or 0.0
    try:
        current_price = float(current_price)
    except (TypeError, ValueError):
        current_price = 0.0

    # P0.1 — scenario probabilities for EV-per-method column
    _bear_p = float(((scenario.get("bear") or {}).get("probability")) or 0.25)
    _base_p = float(((scenario.get("base") or {}).get("probability")) or 0.50)
    _bull_p = float(((scenario.get("bull") or {}).get("probability")) or 0.25)

    def _updown(iv):
        if not current_price or not iv:
            return "—"
        pct = (float(iv) - current_price) / current_price * 100
        sign = "+" if pct >= 0 else ""
        return f"{sign}{pct:.1f}%"

    def _fmtiv(v):
        # Whole units hid low-priced names (601816 printed "RMB 4" in every column for 3.63 / 3.95 / 4.30).
        try:
            return (f"{_cs()}{float(v):,.0f}" if abs(float(v)) >= 100 else f"{_cs()}{float(v):,.2f}") if v else "—"
        except Exception:
            return "—"

    # Build per-method rows using the individual method_iv_table from each scenario
    bear_method_ivs = bear.get("method_iv_table", {})
    base_method_ivs = base.get("method_iv_table", {})
    bull_method_ivs = bull.get("method_iv_table", {})

    # Build weight lookup from profile_weights stored on base scenario
    _pw_list = base.get("profile_weights", [])
    _pw_map: dict[str, float] = {pw["name"]: pw["weight"] for pw in _pw_list if "name" in pw and "weight" in pw}
    total_weight = sum(_pw_map.values()) or 1.0

    # Determine all methods that produced at least one non-None value across scenarios
    all_method_names: list[str] = []
    seen: set[str] = set()
    for scen_ivs in (bear_method_ivs, base_method_ivs, bull_method_ivs):
        for mn in scen_ivs:
            if mn not in seen:
                all_method_names.append(mn)
                seen.add(mn)

    method_header = [
        Paragraph(_wh("Method"),        styles["RptLabel"]),
        Paragraph(_wh("Wt"),            styles["RptLabel"]),
        Paragraph(_wh("Bear IV"),       styles["RptLabel"]),
        Paragraph(_wh("Base IV"),       styles["RptLabel"]),
        Paragraph(_wh("Bull IV"),       styles["RptLabel"]),
        Paragraph(_wh("EV (prob-wtd)"), styles["RptLabel"]),  # P0.1
    ]
    aw6 = [page_w * 0.25, page_w * 0.08, page_w * 0.17, page_w * 0.17, page_w * 0.17, page_w * 0.16]
    method_rows = [method_header]

    # Owner, 2026-09-27 (MOH): only the legs that carry weight are listed, at the share of the
    # blend they carried. Legs computed but not weighted (the former "cross-checks") are not
    # printed: the report shows the valuation that was computed, nothing computed for display.
    _eff_w: dict[str, float] = {}
    for _e in base.get("effective_weights") or []:
        _k = _e.get("value_key") or _e.get("method")
        if _k:
            _eff_w[_k] = _eff_w.get(_k, 0.0) + float(_e.get("weight") or 0.0)
    _blend = _legs_in_blend({"bear": bear, "base": base, "bull": bull})
    if _blend:
        _ordered_names = [mn for mn in all_method_names if mn in _blend]
    else:
        _xchk = set(base.get("cross_check_methods") or [])
        _ordered_names = [mn for mn in all_method_names if mn not in _xchk]
    for mn in _ordered_names:
        w = _eff_w.get(mn)
        if w is None and _pw_map.get(mn):
            w = _pw_map[mn] / total_weight
        wt_str = f"{w:.0%}" if w else "—"
        b_iv  = bear_method_ivs.get(mn)
        ba_iv = base_method_ivs.get(mn)
        bu_iv = bull_method_ivs.get(mn)
        # P0.1: per-method probability-weighted expected value
        _ev_m = None
        if b_iv is not None and ba_iv is not None and bu_iv is not None:
            _ev_m = float(b_iv) * _bear_p + float(ba_iv) * _base_p + float(bu_iv) * _bull_p
        # Owner, 2026-12-01 (D-new-5): the basis the leg priced on, as the engine recorded it (the memory
        # P/E (norm) leg's through-cycle P/E and the peers / years it was derived from).
        _ln = ((base.get("leg_notes") or {}).get(mn)) if isinstance(base.get("leg_notes"), dict) else None
        method_rows.append([
            Paragraph(_strip(mn) + (f"<br/><font size='7'>{_strip(str(_ln))}</font>" if _ln else ""),
                      styles["RptBody"]),
            Paragraph(wt_str, styles["RptValue"]),
            Paragraph(_fmtiv(b_iv),  styles["RptValue"]),
            Paragraph(_fmtiv(ba_iv), styles["RptValue"]),
            Paragraph(_fmtiv(bu_iv), styles["RptValue"]),
            Paragraph(_fmtiv(_ev_m), styles["RptValue"]),  # P0.1
        ])

    # Blended IV row — only 1 method available → label clearly
    blended_label = (
        "<b>Blended IV</b>" if methods_count > 1
        else "<b>Blended IV (single method)</b>"
    )
    # P0.1: probability-weighted blended EV across all methods
    _blended_ev = (
        float(bear_iv or 0) * _bear_p
        + float(base_iv or 0) * _base_p
        + float(bull_iv or 0) * _bull_p
    )
    method_rows.append([
        Paragraph(blended_label, styles["RptLabel"]),
        Paragraph("100%", styles["RptLabel"]),
        Paragraph(f"<b>{_fmtiv(bear_iv)}</b>", styles["RptLabel"]),
        Paragraph(f"<b>{_fmtiv(base_iv)}</b>", styles["RptLabel"]),
        Paragraph(f"<b>{_fmtiv(bull_iv)}</b>", styles["RptLabel"]),
        Paragraph(f"<b>{_fmtiv(_blended_ev)}</b>", styles["RptLabel"]),  # P0.1
    ])
    if current_price:
        method_rows.append([
            Paragraph("Current price", styles["RptBody"]),
            Paragraph("—", styles["RptValue"]),
            Paragraph(_money(current_price), styles["RptValue"]),
            Paragraph(_money(current_price), styles["RptValue"]),
            Paragraph(_money(current_price), styles["RptValue"]),
            Paragraph("—", styles["RptValue"]),
        ])
        method_rows.append([
            Paragraph("<b>Upside / Downside vs Current Price</b>", styles["RptLabel"]),
            Paragraph("—", styles["RptLabel"]),
            Paragraph(f"<b>{_updown(bear_iv)}</b>", styles["RptLabel"]),
            Paragraph(f"<b>{_updown(base_iv)}</b>", styles["RptLabel"]),
            Paragraph(f"<b>{_updown(bull_iv)}</b>", styles["RptLabel"]),
            Paragraph(f"<b>{_updown(_blended_ev)}</b>", styles["RptLabel"]),  # P0.1
        ])

    mt = Table(method_rows, colWidths=aw6, hAlign="LEFT", repeatRows=1)
    mt.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
        ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
        ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS",(0, 1), (-1, -4), [colors.white, C_PALE]),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
        ("BACKGROUND",    (0, -3), (-1, -1), C_PALE),
    ]))
    story.append(mt)
    story.append(Spacer(1, 6))

    # ── B. DCF Key Assumptions ───────────────────────────────────────────────
    # A-share review 2026-12-15: sections B and C describe the standard DCF. On a run whose blend carries no DCF leg
    # (banks, brokers, multiples-only names) they printed a WACC, a projection and an equity bridge that value
    # nothing -- display-only valuation (owner, 2026-09-27). They are kept only when a DCF leg carries weight.
    _has_dcf = (not _blend) or any(k == "DCF" or str(k).startswith("DCF ") for k in _blend)
    _bc_start = len(story)
    story.append(Paragraph("B — DCF Key Assumptions", styles["RptSubsection"]))

    def _pct(v):
        try:
            return f"{float(v)*100:.1f}%"
        except Exception:
            return "—"

    bear_gr  = bear.get("growth_rate", 0)
    base_gr  = base.get("growth_rate", 0)
    bull_gr  = bull.get("growth_rate", 0)
    bear_fcf = bear.get("fcf_margin_start", 0)
    base_fcf = base.get("fcf_margin_start", 0)
    bull_fcf = bull.get("fcf_margin_start", 0)
    bear_tgr = bear.get("tgr", 0)
    base_tgr = base.get("tgr", 0)
    bull_tgr = bull.get("tgr", 0)
    bear_tv  = bear.get("tv_pct", 0)
    base_tv  = base.get("tv_pct", 0)
    bull_tv  = bull.get("tv_pct", 0)

    shares_str = (
        f"{shares/1e9:.2f}B" if shares and shares >= 1e9
        else (f"{shares/1e6:.0f}M" if shares else "—")
    )

    assump_hdr = [
        Paragraph(_wh("Parameter"), styles["RptLabel"]),
        Paragraph(_wh("Bear"),      styles["RptLabel"]),
        Paragraph(_wh("Base"),      styles["RptLabel"]),
        Paragraph(_wh("Bull"),      styles["RptLabel"]),
    ]
    # CHECK 2 traceability: pull the scenario margin delta for each scenario.
    # It is a ONE-SHOT absolute shift applied from Year 1 and held flat to
    # Year 10 — not a per-year drift. It was published under the name
    # `margin_delta_per_year` and this table labelled it "%/yr" accordingly,
    # which told the reader the margin kept moving every year when the engine
    # moves it once.
    bear_md = _margin_delta_abs(bear)
    base_md = _margin_delta_abs(base)
    bull_md = _margin_delta_abs(bull)

    def _pct_delta(v):
        """Format the one-shot margin delta as ±X.XXpp for traceability."""
        try:
            f = float(v) * 100
            return f"{f:+.2f}pp"
        except Exception:
            return "—"

    # Year-1 projected FCF margins = fcf_margin_start + the one-shot delta,
    # which is also the Year-2..10 margin — the engine holds it flat.
    bear_yr1_fcf = (float(bear_fcf or 0) + float(bear_md or 0)) * 100
    base_yr1_fcf = (float(base_fcf or 0) + float(base_md or 0)) * 100
    bull_yr1_fcf = (float(bull_fcf or 0) + float(bull_md or 0)) * 100

    def _pct_abs(v):
        try:
            return f"{float(v):.1f}%"
        except Exception:
            return "—"

    # Growth and margin rows: the figures the DCF leg discounted (its own
    # projection rows) whenever a schedule exists -- the legacy single-value
    # growth_rate / fcf_margin_start are superseded by the guidance forecast
    # and printing them was display-only valuation (Z74.SI base read 4.5% /
    # 17.7% while the DCF ran 3.5% / 8.3% in Year 1). Legacy rows only for
    # archived runs with no schedule.
    _used = {k: _dcf_assumptions_used(v) for k, v in (("bear", bear), ("base", base), ("bull", bull))}
    if any(u["source"] == "schedule" for u in _used.values()):
        _n_yrs = max((u["years"] for u in _used.values()), default=0)
        _term_lbl = f"FCF Margin — terminal (Yr {_n_yrs})" if _n_yrs else "FCF Margin — terminal"

        def _row(label, key):
            return [Paragraph(label, styles["RptBody"])] + [
                Paragraph(_pct(_used[s_][key]) if _used[s_][key] is not None else "—",
                          styles["RptValue"])
                for s_ in ("bear", "base", "bull")
            ]
        _growth_margin_rows = [
            _row("Revenue Growth — Year 1", "y1_growth"),
            _row("Revenue Growth — 5-yr CAGR (Y1–Y5)", "cagr5"),
            _row("FCF Margin — Year 1", "y1_margin"),
            _row(_term_lbl, "terminal_margin"),
        ]
    else:
        _growth_margin_rows = [
            [Paragraph("Revenue Growth (applied)", styles["RptBody"]),
             Paragraph(_pct(bear_gr), styles["RptValue"]),
             Paragraph(_pct(base_gr), styles["RptValue"]),
             Paragraph(_pct(bull_gr), styles["RptValue"])],
            # CHECK 2 FIX: split margin into base-year anchor + one-shot delta + Year-1 projected
            [Paragraph("FCF Margin (base year, pre-delta)", styles["RptBody"]),
             Paragraph(_pct(bear_fcf), styles["RptValue"]),
             Paragraph(_pct(base_fcf), styles["RptValue"]),
             Paragraph(_pct(bull_fcf), styles["RptValue"])],
            [Paragraph("Margin delta (one-shot, Y1–Y10)", styles["RptBody"]),
             Paragraph(_pct_delta(bear_md), styles["RptValue"]),
             Paragraph(_pct_delta(base_md), styles["RptValue"]),
             Paragraph(_pct_delta(bull_md), styles["RptValue"])],
            [Paragraph("FCF Margin — Year 1 (projected)", styles["RptBody"]),
             Paragraph(_pct_abs(bear_yr1_fcf), styles["RptValue"]),
             Paragraph(_pct_abs(base_yr1_fcf), styles["RptValue"]),
             Paragraph(_pct_abs(bull_yr1_fcf), styles["RptValue"])],
        ]

    assump_rows = [
        assump_hdr,
        [Paragraph("Revenue Base", styles["RptBody"]),
         Paragraph(_fmt_billions(revenue_base), styles["RptValue"]),
         Paragraph(_fmt_billions(revenue_base), styles["RptValue"]),
         Paragraph(_fmt_billions(revenue_base), styles["RptValue"])],
        *_growth_margin_rows,
        [Paragraph("WACC", styles["RptBody"]),
         Paragraph(_pct(wacc), styles["RptValue"]),
         Paragraph(_pct(wacc), styles["RptValue"]),
         Paragraph(_pct(wacc), styles["RptValue"])],
        [Paragraph("Terminal Growth Rate", styles["RptBody"]),
         Paragraph(_pct(bear_tgr), styles["RptValue"]),
         Paragraph(_pct(base_tgr), styles["RptValue"]),
         Paragraph(_pct(bull_tgr), styles["RptValue"])],
        [Paragraph("Terminal Value % of total", styles["RptBody"]),
         Paragraph(_pct(bear_tv) if bear_tv else "—", styles["RptValue"]),
         Paragraph(_pct(base_tv) if base_tv else "—", styles["RptValue"]),
         Paragraph(_pct(bull_tv) if bull_tv else "—", styles["RptValue"])],
        [Paragraph("Shares outstanding", styles["RptBody"]),
         Paragraph(shares_str, styles["RptValue"]),
         Paragraph("", styles["RptValue"]),
         Paragraph("", styles["RptValue"])],
        [Paragraph("Data source", styles["RptBody"]),
         Paragraph(_strip(data_src), styles["RptValue"]),
         Paragraph("", styles["RptValue"]),
         Paragraph("", styles["RptValue"])],
    ]

    aw2 = [page_w * 0.40, page_w * 0.20, page_w * 0.20, page_w * 0.20]
    at = Table(assump_rows, colWidths=aw2, hAlign="LEFT", repeatRows=1)
    at.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
        ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
        ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, C_PALE]),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
    ]))
    story.append(at)
    story.append(Spacer(1, 6))

    # ── C. 10-Year Projection Table (base case) ──────────────────────────────
    if proj_rows:
        story.append(Paragraph(
            "C — 10-Year Revenue &amp; FCF Projection (Base Case)",
            styles["RptSubsection"],
        ))

        proj_hdr = [
            Paragraph(_wh("Year"),        styles["RptLabel"]),
            Paragraph(_wh("Revenue"),     styles["RptLabel"]),
            Paragraph(_wh("Growth"),      styles["RptLabel"]),
            Paragraph(_wh("FCF Margin"),  styles["RptLabel"]),
            Paragraph(_wh("FCF"),         styles["RptLabel"]),
            Paragraph(_wh("Disc. Factor"),styles["RptLabel"]),
            Paragraph(_wh("PV of FCF"),   styles["RptLabel"]),
        ]
        proj_table_rows = [proj_hdr]

        for row in proj_rows:
            proj_table_rows.append([
                Paragraph(str(row.get("year_label", "—")), styles["RptValue"]),
                Paragraph(_fmt_billions(row.get("revenue")),  styles["RptValue"]),
                Paragraph(_pct(row.get("growth_pct")),        styles["RptValue"]),
                Paragraph(_pct(row.get("fcf_margin")),        styles["RptValue"]),
                Paragraph(_fmt_billions(row.get("fcf")),      styles["RptValue"]),
                Paragraph(f"{row.get('discount_factor', 0):.3f}", styles["RptValue"]),
                Paragraph(_fmt_billions(row.get("pv_fcf")),   styles["RptValue"]),
            ])

        # Summary rows
        pv_fcf_base = dcf_data.get("pv_fcf_base", 0)
        pv_tv_base  = dcf_data.get("pv_tv_base", 0)
        if pv_fcf_base and shares:
            pv_fcf_abs = pv_fcf_base * shares
            pv_tv_abs  = pv_tv_base  * shares if pv_tv_base else None
            ev_abs     = (pv_fcf_abs + pv_tv_abs) if pv_tv_abs else None

            def _sum_row(label, val, bold=False):
                sty = styles["RptLabel"] if bold else styles["RptBody"]
                val_text = f"<b>{_fmt_billions(val)}</b>" if bold else _fmt_billions(val)
                return [
                    Paragraph(f"<b>{label}</b>" if bold else label, sty),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph(val_text, sty),
                ]

            proj_table_rows.append(_sum_row("PV of FCFs (Yr 1-10)", pv_fcf_abs, bold=True))
            if pv_tv_abs:
                proj_table_rows.append(_sum_row("Terminal Value (PV)", pv_tv_abs, bold=True))
            if ev_abs:
                proj_table_rows.append(_sum_row("Enterprise Value", ev_abs, bold=True))
            if net_debt is not None:
                proj_table_rows.append(_sum_row("Less: Net debt / (cash)", net_debt))
                eq_val = ev_abs - net_debt if ev_abs else None
                if eq_val:
                    proj_table_rows.append(_sum_row("Equity Value", eq_val, bold=True))
            if shares:
                shares_disp = (f"{shares/1e9:.2f}B" if shares >= 1e9
                               else f"{shares/1e6:.0f}M")
                proj_table_rows.append([
                    Paragraph("Shares outstanding", styles["RptBody"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph(shares_disp, styles["RptValue"]),
                ])
            # The DCF leg's own value per share, not the blended IV (A-share review 2026-12-15: BYD's bridge
            # implied 41 but printed the 88.78 blend under it).
            _dcf_ps = base.get("iv_dcf")
            if not isinstance(_dcf_ps, (int, float)):
                _dcf_ps = (base.get("method_iv_table") or {}).get("DCF")
            if isinstance(_dcf_ps, (int, float)):
                proj_table_rows.append([
                    Paragraph("<b>DCF value / share (base)</b>", styles["RptLabel"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph("", styles["RptValue"]),
                    Paragraph(f"<b>{_money(_dcf_ps)}</b>", styles["RptLabel"]),
                ])

        pw = [page_w * 0.10, page_w * 0.15, page_w * 0.10, page_w * 0.13,
              page_w * 0.15, page_w * 0.12, page_w * 0.25]
        pt = Table(proj_table_rows, colWidths=pw, hAlign="LEFT", repeatRows=1)
        pt.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
            ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
            ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
            ("VALIGN",        (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING",    (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING",   (0, 0), (-1, -1), 4),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
            ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, C_PALE]),
            ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
        ]))
        story.append(pt)
        story.append(Spacer(1, 6))

    if not _has_dcf:
        del story[_bc_start:]
    return story



# ── Report building blocks (page 1, valuation summary, decision) ──────────────

def _company_label(ticker: str, raw_financials: dict) -> str:
    """Company name: live lookup, else the covered universe's name, else the name stored with the run, else the
    ticker. A-share review 2026-12-15: when the lookup failed the title read "600000.SS (600000.SS)" although the
    covered universe names every covered A-share."""
    try:
        name = _fetch_company_name(ticker)
    except Exception:  # noqa: BLE001
        name = None
    if not name or name == ticker:
        try:
            from src.data.covered_universe import entry as _cu_entry
            _e = _cu_entry(ticker) or {}
            if _e.get("name") and _e["name"] != _e.get("ticker"):
                name = _e["name"]
        except Exception:  # noqa: BLE001
            pass
    if name and name != ticker:
        try:                                       # A-shares carry their Chinese short name (贵州茅台) too
            from src.markets.china import company_name_zh
            _zh = company_name_zh(ticker)
            if _zh and _zh not in name:
                name = f"{name} {_zh}"
        except Exception:  # noqa: BLE001
            pass
        return _strip(name)
    stored = (raw_financials or {}).get("company") if isinstance(raw_financials, dict) else None
    return _strip(stored) if stored else ticker


def _money(v, dp: int = 2) -> str:
    try:
        dp = dp if _PX_DP is None else _PX_DP
        return f"{_cs()}{float(v):,.{dp}f}"
    except (TypeError, ValueError):
        return "—"


def _pct_s(v, dp: int = 1, signed: bool = True) -> str:
    try:
        return f"{float(v):+.{dp}f}%" if signed else f"{float(v):.{dp}f}%"
    except (TypeError, ValueError):
        return "—"


_BULLET_MARK = re.compile(r"^(?:[•·▪◦‣*-]|\d+[.)])\s+")


def _rationale_points(text: str) -> list[str]:
    """The PM rationale as its themes: one point per line/paragraph, markers dropped.

    Same split the web report uses (RationaleBlock): themes are separated by
    newlines; a leading bullet or number marker is removed.
    """
    lines = [l.strip() for l in re.split(r"\n+", _strip(text or "")) if l.strip()]
    return [_BULLET_MARK.sub("", l) for l in lines]


def _block_table(rows, col_w, styles, header: bool = True, total_rows: int = 0) -> Table:
    t = Table(rows, colWidths=col_w, hAlign="LEFT", repeatRows=1 if header else 0)
    st = [
        ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
    ]
    if header:
        st += [("BACKGROUND", (0, 0), (-1, 0), C_PALE), ("TEXTCOLOR", (0, 0), (-1, 0), C_NAVY)]
    if total_rows:
        st += [("BACKGROUND", (0, -total_rows), (-1, -1), C_PALE)]
    t.setStyle(TableStyle(st))
    return t


def _decision_block(decision: dict, scen: dict, dcf_t: dict, styles, width: float) -> list:
    """Page 1, left column: rating, headline numbers, the PM thesis as bullets."""
    out: list = []
    rv = decision.get("research_view") or {}
    action = _strip(decision.get("action", "")).upper() or "—"
    rating = _strip(rv.get("rating_label") or decision.get("rating_label") or "")
    pill_txt = f"{rating.upper()}  ·  {action}" if rating else action
    pill = Table([[Paragraph(f'<font color="white"><b>{pill_txt}</b></font>', styles["RptLabel"])]],
                 hAlign="LEFT")
    pill.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), C_NAVY),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    out += [pill, Spacer(1, 5)]
    # Owner, 2026-11-27: what this report did with material news since the prior one.
    _mu_s = (rv.get("material_update") or {}).get("sentence")
    if _mu_s:
        out += [Paragraph(_strip(str(_mu_s)), styles["RptBody"]), Spacer(1, 4)]
    # Owner, 2026-12-02 (filing watcher): material filings made after this report, attached when the PDF is built.
    _fwv = rv.get("filing_watch") or {}
    if _fwv.get("events"):
        _fe = _fwv["events"][:3]
        def _fw_one(e: dict) -> str:
            body = str(e.get('why') or e.get('title') or '').rstrip('. ')
            if e.get("kind") == "news":
                # Owner, 2026-12-05: a press-reported event is labelled as one, with the outlets that reported it.
                outlets = ", ".join(dict.fromkeys(str(s.get("site")) for s in (e.get("sources") or [])[:6]
                                                  if isinstance(s, dict) and s.get("site")))
                return (f"{str(e.get('filed_at'))[:10]} Material event (news): {body}"
                        + (f" (reported by {outlets})" if outlets else ""))
            return f"{str(e.get('filed_at'))[:10]} {e.get('source')}: {body}"
        _fw_txt = ("New since this report (not yet reflected in the estimates or target): "
                   + "; ".join(_fw_one(e) for e in _fe)
                   + (f"; and {_fwv['count'] - len(_fe)} more" if (_fwv.get("count") or 0) > len(_fe) else "") + ".")
        out += [Paragraph(_strip(_fw_txt), styles["RptBody"]), Spacer(1, 4)]
    # Owner, 2026-10-03: the PM's one-line headline (at most 18 words), featured under the rating.
    if decision.get("headline"):
        _hl_style = ParagraphStyle("_pm_headline", parent=styles["RptBody"], fontName="Helvetica-Bold",
                                   fontSize=11.5, leading=14.5, spaceAfter=2)
        out += [Paragraph(_strip(str(decision["headline"])), _hl_style), Spacer(1, 5)]

    price = scen.get("current_price") or rv.get("price")
    _unrated = ((dcf_t.get("rating_state") or {}).get("state") == "unrated")
    target = None if _unrated else (decision.get("price_target") or scen.get("12m_price_target"))
    iv = None if _unrated else ((scen.get("reconciliation") or {}).get("blended_iv") or rv.get("intrinsic_value")
                                or ((dcf_t.get("base") or {}).get("intrinsic_value")))
    up = ((float(target) - float(price)) / float(price) * 100
          if isinstance(target, (int, float)) and isinstance(price, (int, float)) and price else None)
    weight = decision.get("position_size_pct")
    tsr = rv.get("tsr_12m")
    _pub = _range_publication(decision) or {}
    _range = bool(_pub)
    cells = [
        # D3 (owner, 2026-11-28): methods disagree -> the bear-to-bull range is published, no single target or IV.
        (("12m target range", f"{_money(_pub['low'])} – {_money(_pub['high'])}", "methods disagree")
         if _range else ("12m target", _money(target), f"{_pct_s(up)} vs price" if up is not None else "")),
        ("Fair value (IV)", "—" if _range else _money(iv), "not a single figure" if _range else "blended intrinsic value"),
        ("Price", _money(price), _strip(str(rv.get("price_as_of") or ""))),
        ("Weight", f"{float(weight):.1%}" if isinstance(weight, (int, float)) else "—",
         "12-month horizon"),
    ]
    cw = width / len(cells)
    row = [[Paragraph(f'<font size="6.5" color="#555555">{a}</font><br/>'
                      f'<font size="11"><b>{b}</b></font><br/>'
                      f'<font size="6.5" color="#555555">{c}</font>', styles["RptBody"])
            for a, b, c in cells]]
    kt = Table(row, colWidths=[cw] * len(cells), hAlign="LEFT")
    kt.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, C_LGREY), ("INNERGRID", (0, 0), (-1, -1), 0.25, C_LGREY),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    out += [kt, Spacer(1, 4)]
    if _range and _pub.get("reason"):
        out.append(Paragraph(_strip(f"No single target: {_pub['reason']}."), styles["RptSource"]))
    if rv.get("callout"):
        out.append(Paragraph(_strip(rv["callout"]), styles["RptSource"]))
    # Owner, 2026-09-27: the computed reconciliation when momentum signals run against the rating.
    if decision.get("signals_reconciliation"):
        out.append(Paragraph(_strip(str(decision["signals_reconciliation"])), styles["RptSource"]))
    points = _rationale_points(decision.get("rationale") or decision.get("reasoning") or "")
    for p in points:
        out.append(Paragraph(p, styles["RptBullet"], bulletText="•"))
    return out


def _current_profile_rationale(profile) -> Optional[str]:
    """The profile's description as it reads now. The run stores the text of its day, and a corrected description
    (A-share review 2026-12-15: EM Bank still said "CoE 13%" against the 9.75% used) should reach older reports."""
    if not profile:
        return None
    try:
        from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES as _ivp
        for _profiles in _ivp.values():
            _p = (_profiles or {}).get(profile) if isinstance(_profiles, dict) else None
            if isinstance(_p, dict) and _p.get("rationale"):
                return str(_p["rationale"])
    except Exception:                                      # noqa: BLE001
        pass
    return None


def _range_publication(decision: dict) -> Optional[dict]:
    """The research view's published range ({"low", "high", "reason"}) when the run publishes a range instead of a
    single target (owner D3, 2026-11-28), else None. Title, decision box and scenario table all read this one test."""
    pub = ((decision or {}).get("research_view") or {}).get("publication") or {}
    if pub.get("mode") == "range" and isinstance(pub.get("low"), (int, float)) and isinstance(pub.get("high"), (int, float)):
        return pub
    return None


def _engine_scenario(scen: dict, dcf_t: dict, s: str) -> tuple:
    """(intrinsic value, probability) of scenario `s` as the ENGINE priced it: the target decomposition's scenario
    (the IV the 12-month target is built on), else the DCF range's scenario IV. Never the LLM's illustrative
    scenario fair value (A-share review 2026-12-15: 601088 printed 24 / 38.5 / 48.5 against an engine 22 / 28 / 33)."""
    td = ((scen or {}).get("target_decomposition") or {}).get("scenarios") or {}
    row = td.get(s) if isinstance(td, dict) else None
    iv = (row or {}).get("intrinsic_value")
    if not isinstance(iv, (int, float)):
        iv = ((dcf_t or {}).get(s) or {}).get("intrinsic_value")
    p = (row or {}).get("probability")
    if not isinstance(p, (int, float)):
        p = ((scen or {}).get(s) or {}).get("probability")
    return (iv if isinstance(iv, (int, float)) else None), (p if isinstance(p, (int, float)) else None)


def _pw_iv(scen: dict) -> Optional[float]:
    """The probability-weighted IV the engine reconciled to (the blended IV), else the stored expected value."""
    rec = (scen or {}).get("reconciliation") or {}
    v = rec.get("blended_iv")
    if not isinstance(v, (int, float)):
        v = (scen or {}).get("expected_value")
    return float(v) if isinstance(v, (int, float)) else None


def _iv_upside_pct(scen: dict) -> Optional[float]:
    """Upside of the probability-weighted IV over the run's own price, computed here: the stored `upside_pct` can
    predate a price refresh (A-share review 2026-12-15: 300502 printed +334.8% against a true +300.7%)."""
    v, px = _pw_iv(scen), (scen or {}).get("current_price")
    if v is None or not isinstance(px, (int, float)) or not px:
        return None
    return (v / float(px) - 1.0) * 100.0


def _p_of(scen: dict, s: str) -> str:
    v = (scen.get(s) or {}).get("probability")
    return f"{float(v):.0%}" if isinstance(v, (int, float)) else "—"


def _scenario_block(scen: dict, dcf_t: dict, styles, width: float, decision: Optional[dict] = None) -> list:
    """Page 1, left column: bear / base / bull value, probability, 12m target."""
    if not scen:
        return []
    by12 = scen.get("12m_targets_by_scenario") or {}
    pb = (dcf_t.get("pt_bridge") or {}).get("scenarios") or {}
    names = ("bear", "base", "bull")
    # Unrated / Pre-Revenue: the scenarios are qualitative. The LLM's per-scenario
    # fair values and its expected value are illustrations, and printing them
    # under "Fair value (IV)" would publish the number the engine withheld.
    _rs = (dcf_t or {}).get("rating_state") or {}
    if _rs.get("state") == "unrated":
        out = [Paragraph(f"<b>{_strip(_rs.get('label') or 'Unrated')}</b>. No intrinsic value or 12-month "
                         f"target is published: {_strip(_rs.get('reason') or 'no valuation could be formed')}. "
                         "The scenarios below are qualitative.", styles["RptBody"]), Spacer(1, 4)]
        for s in names:
            a = _strip((scen.get(s) or {}).get("assumptions") or "")
            if a:
                out.append(Paragraph(f"<b>{s.title()}</b> ({_p_of(scen, s)}): {a}", styles["RptBody"]))
        return out

    def _p(s):
        v = _engine_scenario(scen, dcf_t, s)[1]
        return f"{float(v):.0%}" if isinstance(v, (int, float)) else "—"

    def _fv(s):
        return _engine_scenario(scen, dcf_t, s)[0]

    def _t(s):
        return by12.get(s) if by12.get(s) is not None else (pb.get(s) or {}).get("target")

    hdr = [Paragraph(_wh(x), styles["RptLabel"]) for x in ("", "Bear", "Base", "Bull")]
    rows = [hdr,
            [Paragraph("Probability", styles["RptBody"])] + [Paragraph(_p(s), styles["RptValue"]) for s in names],
            [Paragraph("Fair value (IV)", styles["RptBody"])] + [Paragraph(_money(_fv(s)), styles["RptValue"]) for s in names],
            [Paragraph("12m target", styles["RptBody"])] + [Paragraph(_money(_t(s)), styles["RptValue"]) for s in names]]
    tot = 0
    # A range-published run has no single target or IV (owner D3): the weighted rows are left out, as on the
    # decision box above, so page 1 never quotes a point the report says it does not publish.
    _ranged = _range_publication(decision or {}) is not None
    if scen.get("12m_price_target") is not None and not _ranged:
        rows.append([Paragraph("<b>12m target (probability-weighted)</b>", styles["RptLabel"]),
                     "", Paragraph(f"<b>{_money(scen['12m_price_target'])}</b>", styles["RptLabel"]), ""])
        tot += 1
    _ev = _pw_iv(scen)
    if _ev is not None and not _ranged:
        up = _iv_upside_pct(scen)
        rows.append([Paragraph("<b>Expected value (probability-weighted IV)</b>", styles["RptLabel"]),
                     "", Paragraph(f"<b>{_money(_ev)}</b>"
                                   + (f"  ({_pct_s(up)})" if up is not None else ""), styles["RptLabel"]), ""])
        tot += 1
    t = _block_table(rows, [width * 0.40, width * 0.20, width * 0.20, width * 0.20], styles, total_rows=tot)
    out = [t, Spacer(1, 4)]
    for s in names:
        a = _strip((scen.get(s) or {}).get("assumptions") or "")
        if a:
            out.append(Paragraph(f"<b>{s.title()}:</b> {a}", styles["RptBody"]))
    return out


def _intel_compact(short_int: dict, earn_q: dict, insider_act: dict, news_sent: dict,
                   analyst_rev: dict, styles, width: float) -> list:
    """Page 1, side column: one line per intelligence signal."""
    rows = [[Paragraph(_wh("Signals"), styles["RptLabel"]), Paragraph(_wh("Reading"), styles["RptLabel"])]]
    if earn_q:
        sc = _getv(earn_q, "overall_quality_score")
        v = _strip(str(_getv(earn_q, "quality_verdict", "—")))
        rows.append(["Earnings quality", f"{v} ({sc:.1f}/10)" if isinstance(sc, (int, float)) else v])
    if short_int:
        sf = _getv(short_int, "short_float_pct")
        v = _strip(str(_getv(short_int, "signal", "—")))
        rows.append(["Short interest", f"{v} ({sf:.1f}% float)" if isinstance(sf, (int, float)) else v])
    if insider_act:
        rows.append(["Insider activity", _strip(str(_getv(insider_act, "signal", "—")))])
    if news_sent:
        rows.append(["News sentiment", _strip(str(_getv(news_sent, "signal", "—")))])
    if analyst_rev:
        rows.append(["Analyst revisions", _strip(str(_getv(analyst_rev, "revision_direction", "—")))])
    if len(rows) == 1:
        return []
    body = [rows[0]] + [[Paragraph(a, styles["RptBody"]), Paragraph(b.replace("_", " "), styles["RptValue"])]
                        for a, b in rows[1:]]
    return [_block_table(body, [width * 0.50, width * 0.50], styles)]


_SEG_TYPE_LABEL = {
    "refining": "Refining", "midstream": "Midstream", "chemicals": "Chemicals",
    "renewable_fuels": "Renewable fuels", "ethanol": "Ethanol",
    "fuel_marketing": "Fuel marketing", "upstream": "Upstream",
    "oilfield_services": "Oilfield services", "equity_method": "Equity-accounted",
    "non_business": "Not a business",
}


_SOTP_ANALYST_LEGS = frozenset({"SOTP (analyst)", "Analyst SOTP"})
_SOTP_SEGMENT_LEGS = frozenset({"SOTP (segments)", "Sum of Parts", "SOTP", "SOTP (Segments)"})
#: Owner, 2026-10-03: every SOTP leg prints in the one analyst format (dcf_range.sotp_breakdown).
_SOTP_FAMILY_LEGS = _SOTP_ANALYST_LEGS | _SOTP_SEGMENT_LEGS | frozenset({
    "SOTP / NAV", "SOTP / NAV (look-through)", "NAV Discount", "SOTP (published)", "Published SOTP",
    "SOTP (FRE + carry)", "SOTP (FRE+Carry)"})


def _legs_in_blend(dcf_t: dict) -> dict:
    """Legs carrying weight in any scenario: value key -> largest weight (owner, 2026-09-27:
    the report prints the valuation that was computed, never a leg computed only for display).
    Read off the scenarios rather than a payload flag, so an archived run follows the same rule."""
    out: dict = {}
    for s in ("bear", "base", "bull"):
        sc = (dcf_t or {}).get(s) or {}
        eff = sc.get("effective_weights") or []
        if eff:
            for e in eff:
                k = e.get("value_key") or e.get("method")
                w = e.get("weight") or 0.0
                if k and w > 0:
                    out[k] = max(out.get(k, 0.0), float(w))
        else:
            for k in sc.get("methods_used") or []:
                out.setdefault(k, 0.0)
    return out


def _sotp_analyst_declared(dcf_t: dict) -> bool:
    pw = ((dcf_t or {}).get("base") or {}).get("profile_weights")
    if not pw:
        return True                                # no weight record (legacy payload): keep the block
    return any(isinstance(m, dict) and m.get("name") in _SOTP_ANALYST_LEGS for m in pw)


def _leg_carries_weight(dcf_t: dict, names: frozenset) -> bool:
    """True when one of `names` carries weight, or when the payload records no weights at all."""
    blend = _legs_in_blend(dcf_t)
    return (not blend) or bool(set(blend) & names)


def _degraded_sotp_block_pdf(dcf_t: dict, styles, width: float) -> list:
    """Owner, 2026-09-26: a Degraded analyst SOTP prints its rows and the reason
    each segment could not price, and says plainly that no per-share value is
    published. Before this the block returned nothing and the reason lived only
    in a flag the PDF never printed."""
    d = dcf_t.get("sotp_analyst_degraded") or {}
    rows = d.get("rows") or []
    if not rows or not _sotp_analyst_declared(dcf_t):
        return []
    st_l = ParagraphStyle("_dsl", fontName="Helvetica", fontSize=6.5, leading=8)
    st_lb = ParagraphStyle("_dslb", parent=st_l, fontName="Helvetica-Bold")

    def _bn(v):
        try:
            return f"{float(v) / 1e9:,.2f}bn"
        except (TypeError, ValueError):
            return "—"
    body = [[Paragraph(_wh(h), st_lb) for h in ("Segment", "Fwd revenue (USD)", "Method", "Value (USD)", "Reason")]]
    for r in rows:
        body.append([Paragraph(_strip(str(r.get("name") or "")), st_l), Paragraph(_bn(r.get("revenue_fwd")), st_l),
                     Paragraph(_strip(str(r.get("method") or "")), st_l),
                     Paragraph(_bn(r.get("value")) if r.get("value") is not None else "not priced", st_l),
                     Paragraph(_strip(str(r.get("degraded_reason") or "")), st_l)])
    t = Table(body, colWidths=[width * 0.24, width * 0.14, width * 0.12, width * 0.12, width * 0.38], hAlign="LEFT")
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 6.5), ("LINEBELOW", (0, 0), (-1, 0), 0.5, C_NAVY),
                           ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return [Paragraph("<b>Analyst sum-of-the-parts — Degraded, not published</b>", styles["RptLabel"]),
            Paragraph(_strip(str(d.get("degraded_reason") or "")), st_l), Spacer(1, 3), t, Spacer(1, 4)]


def _guidance_estimates_block_pdf(dcf_t: dict, styles, width: float) -> list:
    """Management guidance → the model's estimates (dcf_range.guidance_estimates;
    owner, 2026-10-03): guidance as stated, consensus, the bear / base / bull
    estimates, and how the DCF used them. The same block the web and the Excel
    model show; [] when the research produced none."""
    ge = dcf_t.get("guidance_estimates") or {}
    est = ge.get("estimates") or {}
    if not est or not isinstance(est, dict):
        return []
    g = ge.get("guidance") or {}
    c = ge.get("consensus") or {}
    st_l = ParagraphStyle("_gel", fontName="Helvetica", fontSize=6.5, leading=8)
    st_lb = ParagraphStyle("_gelb", parent=st_l, fontName="Helvetica-Bold")
    st_v = ParagraphStyle("_gev", parent=st_l, alignment=2)

    def _p(v, signed=True):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return "—"
        return f"{f:+.1%}" if signed else f"{f:.1%}"

    def _n(v):
        try:
            return f"{float(v):,.2f}"
        except (TypeError, ValueError):
            return "—"

    def _rng(r, fmt):
        if not isinstance(r, dict):
            return "—"
        lo, mid, hi = r.get("low"), r.get("mid"), r.get("high")
        if lo is None and mid is None and hi is None:
            return "—"
        if lo is not None and hi is not None and lo != hi:
            return f"{fmt(lo)} – {fmt(hi)}" + (f" (mid {fmt(mid)})" if mid is not None else "")
        return fmt(mid if mid is not None else (lo if lo is not None else hi))

    fy1 = ge.get("fiscal_year_1") or "FY+1"
    fy2 = ge.get("fiscal_year_2") or "FY+2"
    hdr = [Paragraph(_wh(h), st_lb) for h in ("Estimate", "Guidance", "Consensus", "Bear", "Base", "Bull")]
    body = [hdr]
    _rows = (
        (f"Revenue growth {fy1}", "revenue_growth_fy1", _rng(g.get("revenue_growth"), _p), _p(c.get("revenue_growth_fy1")), _p),
        (f"Revenue growth {fy2}", "revenue_growth_fy2", "—", "—", _p),
        (f"EBITDA margin {fy1}", "ebitda_margin_fy1", _rng(g.get("ebitda_margin"), lambda v: _p(v, signed=False)), "—", lambda v: _p(v, signed=False)),
        (f"EBITDA margin {fy2}", "ebitda_margin_fy2", "—", "—", lambda v: _p(v, signed=False)),
        (f"EPS {fy1}", "eps_fy1", _rng(g.get("eps"), _n), _n(c.get("eps_fy1")), _n),
        (f"EPS {fy2}", "eps_fy2", "—", "—", _n),
    )
    for label, field, g_cell, c_cell, fmt in _rows:
        vals = [(est.get(sc) or {}).get(field) for sc in ("bear", "base", "bull")]
        if all(v is None for v in vals) and g_cell == "—" and c_cell == "—":
            continue
        body.append([Paragraph(_strip(label), st_l), Paragraph(_strip(g_cell), st_v), Paragraph(_strip(c_cell), st_v)]
                    + [Paragraph(fmt(v), st_v) for v in vals])
    lab_w = width * 0.26
    col_w = (width - lab_w) / 5.0
    t = Table(body, colWidths=[lab_w, col_w, col_w, col_w, col_w, col_w])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.black),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]))
    ch = ge.get("channel") or {}
    sf = ge.get("street_fallback") or {}
    if ge.get("applied") and ch:
        _E, _F = int(ch.get("explicit_years") or 0), int(ch.get("fade_years") or 0)
        _how = (f"Applied: the base DCF's years 1–{_E} run on these estimates (engine year 1 was "
                f"{_p(ch.get('engine_year1'))}), fading onto the engine path by year {_E + _F + 1}; the terminal is untouched.")
    elif sf.get("applied"):
        # Owner, 2026-12-01 (scope gate): the table above holds the street figures the DCF ran on.
        _how = (f"Research estimates NOT applied — {_strip(str(ge.get('not_applied_reason') or ''))}. The Bear / Base / Bull "
                f"columns above are the street consensus the DCF ran on.")
    else:
        _how = f"Shown, not applied — {_strip(str(ge.get('not_applied_reason') or 'the DCF did not use it'))}."
    out = [Paragraph(f"Management guidance → estimates · confidence {_strip(str(ge.get('confidence') or '—'))}"
                     + (f" · as of {_strip(str(ge.get('as_of')))}" if ge.get("as_of") else ""), styles["RptSubsection"]),
           t, Spacer(1, 3), Paragraph(_how, st_l)]
    _re = ge.get("research_estimates") or {}
    if sf and _re:
        _rb = (_re.get("base") or {})
        out.append(Paragraph("Research estimate (base), not applied: "
                             + "; ".join(f"{lab} {fmt(_rb.get(k))}" for lab, k, fmt in (
                                 (f"revenue growth {fy1}", "revenue_growth_fy1", _p), (f"revenue growth {fy2}", "revenue_growth_fy2", _p),
                                 (f"EBITDA margin {fy1}", "ebitda_margin_fy1", lambda v: _p(v, signed=False)), (f"EPS {fy1}", "eps_fy1", _n))
                                 if _rb.get(k) is not None), st_l))
    if c.get("eps_fy1_note"):
        out.append(Paragraph(f"Consensus EPS shown as —: {_strip(str(c.get('eps_fy1_note')))}.", st_l))
    if g.get("status") == "filed":
        # Owner D4 (2026-12-01): the company's filed forecast replaced the web-derived guidance.
        _ff = ge.get("filed_forecast") or {}
        _yen = lambda v: (f"¥{float(v) / 1e9:,.1f}bn" if v is not None else "—")   # noqa: E731
        out.append(Paragraph(
            f"Company forecast (filed): {_strip(str(g.get('source') or 'TDnet 決算短信'))}"
            + (f" — revenue {_yen(_ff.get('revenue'))}, operating income {_yen(_ff.get('operating_income'))}"
               f", EPS {_n(_ff.get('eps'))}, DPS {_n(_ff.get('dps'))}" if _ff else "")
            + (" (revised this quarter)" if g.get("revised") else "")
            + (f"; replaces web-derived guidance ({_strip(str(_ff.get('replaced_guidance_source')))})" if _ff.get("replaced_guidance_source") else "")
            + (f". {_strip(str(g.get('url')))}" if g.get("url") else "") + _src_mark("guidance", "filed_forecast"), st_l))
        if _ff.get("revenue_growth_note"):
            out.append(Paragraph(_strip(str(_ff["revenue_growth_note"])), st_l))
    elif g.get("quote"):
        out.append(Paragraph(f"<i>“{_strip(str(g.get('quote')))}”</i>" + (f" — {_strip(str(g.get('source')))}" if g.get("source") else "")
                             + _src_mark("guidance"), st_l))
    # P0-2 (owner, 2026-12-03): the consensus the guidance was compared with, and the research's citations, by number.
    _cons_m, _cit_m = _src_mark("guidance.consensus"), _src_mark("guidance.citations")
    if c.get("source") and _cons_m:
        out.append(Paragraph(f"Consensus: {_strip(str(c.get('source')))}{_cons_m}", st_l))
    if _cit_m:
        out.append(Paragraph(f"Guidance sources:{_cit_m}", st_l))
    _mc = ge.get("margin_carry") or {}
    if _mc:
        _yrs = "; ".join(f"Y{y.get('year')} {y.get('fy')} {y.get('basis')} "
                         + (_p(y.get("estimate"), signed=False) if y.get("basis") == "EBITDA margin" else _n(y.get("estimate")))
                         + f" -> EBIT margin {_p(y.get('ebit_margin'), signed=False)}" for y in (_mc.get("years") or []))
        _eps = "; ".join(f"{e.get('fy')} EPS est. {_n(e.get('estimate'))} vs model {_n(e.get('model'))}"
                         + (f" ({_p(e.get('gap'))})" if e.get("gap") is not None else "") for e in (_mc.get("eps") or []))
        out.append(Paragraph("Margin and EPS in DCF years 1-2: " + (_yrs or "none carried")
                             + (f". {_eps}" if _eps else "")
                             + (f". {'Partly carried' if _mc.get('carried') else 'Not carried'}: {_strip(str(_mc.get('reason')))}" if _mc.get("reason") else "")
                             + ".", st_l))
    if ge.get("rationale"):
        out.append(Paragraph(_strip(str(ge.get("rationale"))), st_l))
    if ge.get("track_record"):
        out.append(Paragraph(f"Track record: {_strip(str(ge.get('track_record')))}", st_l))
    out.extend(_guidance_forecast_block_pdf(dcf_t, styles, width))
    # Owner, 2026-10-03: an operating company's forecast prints on the Financial Statements page
    # beside the actuals; the bank / insurer model keeps its block here (its layout is not the reported one).
    _th = dcf_t.get("three_statements") or {}
    if _th.get("kind") in ("bank", "insurer") or _th.get("skipped"):
        out.extend(_three_statement_block_pdf(dcf_t, styles, width))
    out.append(Spacer(1, 6))
    return out


def _bank_model_block_pdf(th: dict, dcf_t: dict, st_l, st_lb, st_v, width: float) -> list:
    """The bank / insurer earnings-and-capital model (owner, 2026-10-03): drivers, earnings, capital, per share."""
    labels, rows, op = th["fy_labels"], th.get("rows") or {}, th.get("opening") or {}
    kind = th.get("kind")
    ovr = th.get("override") or dcf_t.get("estimate_override") or {}
    # the model's own currency (sanity 2026-12-07: 00005.HK's model is in HKD, the valuation currency, while its
    # statements are filed in USD); an opening stored without its year is the year before FY+1
    if th.get("currency") == "valuation":
        ccy = (((dcf_t.get("forecast_context") or {}).get("inputs") or {}).get("valuation_currency")
               or dcf_t.get("trading_currency") or "")
    else:
        ccy = dcf_t.get("statement_currency") or dcf_t.get("reported_currency") or ""
    op_label = op.get("fy_label") or (f"FY{int(str(labels[0])[2:6]) - 1}" if re.fullmatch(r"FY\d{4}E", str(labels[0] if labels else "")) else "Opening")
    out = [Spacer(1, 4), Paragraph(f"{'Bank' if kind == 'bank' else 'Insurer'} earnings-and-capital model ({ccy or 'statement currency'} millions) — {op_label}{'A' if op_label != 'Opening' else ''} as filed, "
                                   f"{labels[0]}–{labels[-1]} on the valuation agent's drivers"
                                   + ("; guided: " + _strip(", ".join(th.get("guided_fields") or [])) if th.get("guided_fields") else "; drivers from the bank-metrics extraction and the filings")
                                   + (f"; USER OVERRIDE ({str(ovr.get('created_at') or '')[:10]}): {_strip(', '.join(ovr.get('fields') or []))}" if ovr else ""), st_lb),
           Paragraph("Flow: " + " → ".join(_strip(str(x)) for x in (th.get("flow") or [])), st_l)]

    def _fmt(v, f):
        try:
            x = float(v)
        except (TypeError, ValueError):
            return "—"
        return f"{x / 1e6:,.0f}" if f == "m" else f"{x:.1%}" if f == "p" else f"{x:,.1f}" if f == "b" else f"{x:,.2f}"

    bank_lines = [("Total assets", "total_assets", "m"), ("Asset growth", "asset_growth", "p"), ("Net interest margin", "nim", "p"), ("Net interest income", "net_interest_income", "m"),
                  ("Non-interest income", "fee_income", "m"), ("Total income", "total_income", "m"), ("Cost-to-income", "cost_to_income", "p"), ("Operating expenses", "operating_expenses", "m"),
                  ("Pre-provision profit", "pre_provision_profit", "m"), ("Credit cost (bps)", "credit_cost_bps", "b"), ("Provisions", "provisions", "m"), ("Pre-tax profit", "pretax", "m"), ("Tax", "tax", "m"),
                  ("Net income", "net_income", "m"), ("Dividends", "dividends", "m"), ("Shareholders' equity", "equity", "m"), ("Risk-weighted assets", "rwa", "m"), ("CET1 ratio", "cet1_ratio", "p"),
                  ("EPS", "eps", "n"), ("Dividend per share", "dividend_per_share", "n"), ("Book value per share", "bvps", "n"), ("Tangible BVPS", "tbvps", "n"), ("ROE", "roe", "p"), ("RoTE", "rote", "p")]
    ins_lines = [("Net earned premiums", "net_earned_premiums", "m"), ("Premium growth", "premium_growth", "p"), ("Combined ratio", "combined_ratio", "p"), ("Underwriting result", "underwriting_result", "m"),
                 ("Average float", "float_avg", "m"), ("Investment yield", "investment_yield", "p"), ("Investment income", "investment_income", "m"), ("Pre-tax profit", "pretax", "m"), ("Tax", "tax", "m"),
                 ("Net income", "net_income", "m"), ("Dividends", "dividends", "m"), ("Shareholders' equity", "equity", "m"), ("EPS", "eps", "n"), ("Dividend per share", "dividend_per_share", "n"),
                 ("Book value per share", "bvps", "n"), ("ROE", "roe", "p")]
    opening_map = {"total_assets": op.get("total_assets"), "equity": op.get("equity"), "net_income": op.get("net_income"), "total_income": op.get("total_income"), "bvps": op.get("bvps"),
                   "tbvps": op.get("tbvps"), "roe": op.get("roe"), "net_earned_premiums": None}
    body = [[Paragraph(_wh("Line"), st_lb), Paragraph(_wh(f"{op_label}{'A' if op_label != 'Opening' else ''}"), st_lb)] + [Paragraph(_wh(l), st_lb) for l in labels]]
    for label, key, f in (bank_lines if kind == "bank" else ins_lines):
        series = rows.get(key)
        if not series:
            continue
        o = opening_map.get(key)
        body.append([Paragraph(_wh(label), st_l), Paragraph(_fmt(o, f) if o is not None else "", st_v)] + [Paragraph(_fmt(x, f), st_v) for x in series[:len(labels)]])
    t = Table(body, colWidths=[width * 0.30, width * 0.11] + [width * 0.59 / len(labels)] * len(labels))
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 0.8), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.8)]))
    out.append(t)
    rc = th.get("reconciliation") or {}
    if rc.get("assertions"):
        by_id: dict = {}
        for asrt in rc["assertions"]:
            by_id.setdefault(asrt["id"], (asrt["name"], []))[1].append(asrt["ok"])
        b2 = [[Paragraph(_wh("Reconciliation suite"), st_lb)] + [Paragraph(_wh(l), st_lb) for l in labels]]
        for aid in sorted(by_id):
            name, oks = by_id[aid]
            b2.append([Paragraph(_wh(f"{aid}. {name}"), st_l)] + [Paragraph("OK" if ok else "FAIL", st_v) for ok in oks[:len(labels)]])
        b2.append([Paragraph(_wh("Suite result"), st_lb)] + [Paragraph("ALL OK" if rc.get("ok") else "FAIL", st_v) for _ in labels])
        t2 = Table(b2, colWidths=[width * 0.45] + [width * 0.55 / len(labels)] * len(labels))
        t2.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.black), ("TOPPADDING", (0, 0), (-1, -1), 0.8), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.8)]))
        out += [Spacer(1, 3), t2]
    for c in (th.get("checks") or [])[:5]:
        if c.get("roe_over_coe") is not None:
            out.append(Paragraph(f"{c['year']}: ROE {c['roe']:.1%} vs cost of equity {c['coe']:.1%} ({c['roe_over_coe'] * 1e4:+,.0f} bp)" + (f"; CET1 {c['cet1_ratio']:.1%} vs target {c['cet1_target']:.1%}" if c.get("cet1_ratio") is not None else ""), st_l))
    for note in th.get("notes") or []:
        out.append(Paragraph(_strip(str(note))[:300], st_l))
    cov = [c for c in (th.get("coverage") or []) if str(c.get("status", "")).startswith(("missing", "default"))]
    if cov:
        out.append(Paragraph("Assumptions not from guidance or the filings: " + "; ".join(f"{_strip(str(c.get('assumption')))} ({_strip(str(c.get('status')))})" for c in cov)[:400], st_l))
    return out


def _three_statement_block_pdf(dcf_t: dict, styles, width: float) -> list:
    """IS, CF and BS for FY+1E..FY+5E on the agent's estimates (owner, 2026-10-03); or why there are none."""
    th = dcf_t.get("three_statements") or {}
    st_l = ParagraphStyle("_tsl", fontName="Helvetica", fontSize=6.3, leading=7.6)
    st_lb = ParagraphStyle("_tslb", parent=st_l, fontName="Helvetica-Bold")
    st_v = ParagraphStyle("_tsv", parent=st_l, alignment=2)
    if not th:
        return []
    if th.get("kind") in ("bank", "insurer") and th.get("fy_labels") and not th.get("skipped"):
        return _bank_model_block_pdf(th, dcf_t, st_l, st_lb, st_v, width)
    if th.get("skipped") or not th.get("fy_labels"):
        out = [Spacer(1, 3), Paragraph("Three-statement forecast: " + _strip(str(th.get("skipped") or "not built")), st_lb if str(th.get("skipped", "")).startswith("RECONCILIATION") else st_l)]
        for f in ((th.get("reconciliation") or {}).get("failures") or [])[:10]:
            out.append(Paragraph(f"{_strip(str(f.get('year')))} #{f.get('id')} {_strip(str(f.get('name')))}: LHS {float(f.get('lhs') or 0) / 1e6:,.1f}m vs RHS {float(f.get('rhs') or 0) / 1e6:,.1f}m", st_l))
        return out
    labels = th["fy_labels"]
    op = th.get("opening") or {}
    ccy = dcf_t.get("reported_currency") or ""
    ovr = th.get("override") or dcf_t.get("estimate_override") or {}
    out = [Spacer(1, 4), Paragraph(f"Three-statement forecast ({ccy or 'statement currency'} millions) — {op.get('fy_label')}A as filed, {labels[0]}–{labels[-1]} on the valuation agent's estimates"
                                   + (f"; USER OVERRIDE ({str(ovr.get('created_at') or '')[:10]}): {_strip(', '.join(ovr.get('fields') or []))}" if ovr else ""), st_lb),
           Paragraph("Flow: " + " → ".join(_strip(str(x)) for x in (th.get("flow") or [])), st_l)]

    def _m(v):
        try:
            return f"{float(v) / 1e6:,.0f}"
        except (TypeError, ValueError):
            return "—"

    def _p(v):
        try:
            return f"{float(v):.1%}"
        except (TypeError, ValueError):
            return "—"

    def _n(v):
        try:
            return f"{float(v):,.2f}"
        except (TypeError, ValueError):
            return "—"

    def table(title, lines, opening_keys):
        body = [[Paragraph(_wh(title), st_lb)] + [Paragraph(_wh(f"{op.get('fy_label')}A"), st_lb)] + [Paragraph(_wh(l), st_lb) for l in labels]]
        for label, key, fmt in lines:
            series = (th.get(opening_keys[0]) or {}).get(key) or []
            if not series:
                continue
            o = opening_keys[1].get(key)
            f = {"m": _m, "p": _p, "n": _n}[fmt]
            body.append([Paragraph(_wh(label), st_l), Paragraph(f(o) if o is not None else "", st_v)] + [Paragraph(f(x), st_v) for x in series])
        cw = [width * 0.30, width * 0.11] + [width * 0.59 / len(labels)] * len(labels)
        t = Table(body, colWidths=cw)
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 0.8), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.8)]))
        return t

    o_is = {"revenue": op.get("revenue"), "ebit": op.get("ebit"), "net_income": op.get("net_income"), "shares": op.get("shares"),
            "cogs": (-abs(op["cost_of_revenue"]) if op.get("cost_of_revenue") else None), "gross_profit": op.get("gross_profit"), "pretax": op.get("pretax")}
    o_bs = {k: op.get(k) for k in ("cash", "sti", "receivables", "inventory", "other_current_assets", "ppe", "goodwill_intangibles", "other_noncurrent_assets", "total_assets",
                                     "payables", "short_term_debt", "other_current_liabilities", "long_term_debt", "other_noncurrent_liabilities", "total_liabilities", "equity", "minority_interest")}
    o_cf = {"da": op.get("da"), "capex": (-abs(op["capex"]) if op.get("capex") else None), "dividends": (-abs(op["dividends"]) if op.get("dividends") else None),
            "buybacks": (-abs(op["buybacks"]) if op.get("buybacks") else None), "sbc": op.get("sbc"), "net_income": op.get("net_income")}
    out.append(table("Income statement", [("Revenue", "revenue", "m"), ("  growth", "growth", "p"), ("Cost of goods sold", "cogs", "m"), ("Gross profit", "gross_profit", "m"),
                                          *([("Operating expenses (gross profit − EBIT)", "opex", "m"), ("  Research & development", "rnd", "m"),
                                             ("  SG&A and other", "sga_other", "m")] if "opex" in (th.get("income") or {})    # owner, 2026-12-07
                                            else [("Operating expenses excl. D&A", "opex_ex_da", "m")]),
                                          ("EBIT", "ebit", "m"), ("  EBIT margin", "ebit_margin", "p"), ("D&A (memo; inside the cost lines)", "da", "m"), ("EBITDA", "ebitda", "m"),
                                          ("Interest expense", "interest_expense", "m"), ("Interest income", "interest_income", "m"), ("Pre-tax income", "pretax", "m"), ("Tax", "tax", "m"),
                                          ("Net income to common", "net_income", "m"), ("Diluted shares (m)", "shares", "m"), ("Diluted EPS", "eps", "n"), ("Dividend per share", "dividends_per_share", "n")],
                     ("income", o_is)))
    out.append(Spacer(1, 3))
    o_sch = {"ppe_close": op.get("ppe"), "wc_receivables": op.get("receivables"), "wc_inventory": op.get("inventory"), "wc_payables": op.get("payables"),
             "debt_close": ((op.get("short_term_debt") or 0.0) + (op.get("long_term_debt") or 0.0)) if op else None}
    out.append(table("Supporting schedules", [("Receivables", "wc_receivables", "m"), ("Inventory", "wc_inventory", "m"), ("Payables", "wc_payables", "m"),
                                              ("Working capital absorbed", "wc_change", "m"), ("PP&E, opening", "ppe_open", "m"), ("+ Capex", "ppe_capex", "m"), ("− D&A", "ppe_da", "m"),
                                              ("PP&E, closing", "ppe_close", "m"), ("Debt, opening", "debt_open", "m"), ("+ Revolver draw", "debt_draw", "m"), ("Debt, closing", "debt_close", "m"),
                                              ("Interest expense", "debt_interest", "m")], ("schedules", o_sch)))
    out.append(Spacer(1, 3))
    out.append(table("Cash flow statement", [("Net income", "net_income", "m"), ("D&A", "da", "m"), ("Stock-based compensation", "sbc", "m"), ("Change in working capital", "change_nwc", "m"),
                                             ("Cash from operations", "cfo", "m"), ("Capital expenditure", "capex", "m"), ("Cash from investing", "cfi", "m"), ("Dividends", "dividends", "m"),
                                             ("Share repurchases", "buybacks", "m"), ("Revolver draw", "debt_change", "m"), ("Cash from financing", "cff", "m"), ("Net change in cash", "net_change_cash", "m"),
                                             ("Free cash flow", "fcf", "m")], ("cashflow", o_cf)))
    out.append(Spacer(1, 3))
    out.append(table("Balance sheet", [("Cash & equivalents", "cash", "m"), ("Short-term investments", "sti", "m"), ("Receivables", "receivables", "m"), ("Inventory", "inventory", "m"),
                                       ("Other current assets", "other_current_assets", "m"), ("PP&E", "ppe", "m"), ("Goodwill & intangibles", "goodwill_intangibles", "m"),
                                       ("Other non-current assets", "other_noncurrent_assets", "m"), ("Total assets", "total_assets", "m"), ("Payables", "payables", "m"),
                                       ("Short-term debt (incl. revolver)", "short_term_debt", "m"), ("Other current liabilities", "other_current_liabilities", "m"), ("Long-term debt", "long_term_debt", "m"),
                                       ("Other non-current liabilities", "other_noncurrent_liabilities", "m"), ("Total liabilities", "total_liabilities", "m"), ("Equity", "equity", "m"),
                                       ("Minority interest", "minority_interest", "m"), ("Total liabilities & equity", "total_liabilities_equity", "m"), ("Balance check", "balance_check", "m"),
                                       ("Net debt", "net_debt", "m")], ("balance", o_bs)))
    rc = th.get("reconciliation") or {}
    if rc.get("assertions"):
        body = [[Paragraph(_wh("Reconciliation suite"), st_lb)] + [Paragraph(_wh(l), st_lb) for l in labels]]
        for aid in (1, 2, 3, 4, 5):
            rows_a = [r for r in rc["assertions"] if r.get("id") == aid]
            if rows_a:
                body.append([Paragraph(_wh(f"{aid}. {rows_a[0]['name']}"), st_l)] + [Paragraph("OK" if r["ok"] else "FAIL", st_v) for r in rows_a])
        body.append([Paragraph(_wh("Suite result"), st_lb)] + [Paragraph("ALL OK" if rc.get("ok") else "FAIL", st_v) for _ in labels])
        t = Table(body, colWidths=[width * 0.45] + [width * 0.55 / len(labels)] * len(labels))
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.black), ("TOPPADDING", (0, 0), (-1, -1), 0.8), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.8)]))
        out += [Spacer(1, 3), t]
    cov = [c for c in (th.get("coverage") or []) if str(c.get("status", "")).lower().startswith("missing") or "default" in str(c.get("status", ""))]
    if cov:
        out.append(Paragraph("Assumptions not from the agent or the filings: " + "; ".join(f"{_strip(str(c.get('assumption')))} ({_strip(str(c.get('status')))})" for c in cov)[:400], st_l))
    for note in th.get("notes") or []:
        out.append(Paragraph(_strip(str(note))[:300], st_l))
    return out


def _guidance_track_block_pdf(track: "dict | None", styles, width: float) -> list:
    """Guidance track record (P1-4, owner 2026-12-03): data.guidance_track[ticker], attached on read. The latest
    four periods, one row per metric; [] when no period has both a guide and a reported figure."""
    periods = (track or {}).get("periods") if isinstance(track, dict) else None
    if not periods:
        return []
    st_l = ParagraphStyle("_gtl", fontName="Helvetica", fontSize=6.5, leading=8)
    st_lb = ParagraphStyle("_gtlb", parent=st_l, fontName="Helvetica-Bold")
    st_v = ParagraphStyle("_gtv", parent=st_l, alignment=2)

    def _fig(v, row):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return "—"
        if row.get("kind") == "rate":
            return f"{f:.1%}"
        if row.get("kind") == "per_share":
            return f"{f:,.2f}"
        a = abs(f)
        body = (f"{f / 1e12:,.2f}tn" if a >= 1e12 else f"{f / 1e9:,.1f}bn" if a >= 1e9
                else f"{f / 1e6:,.0f}m" if a >= 1e6 else f"{f:,.0f}")
        return f"{body} {row.get('currency') or ''}".strip()

    def _guide(row):
        g = row.get("guided") or {}
        if g.get("low") is not None and g.get("high") is not None and g["low"] != g["high"]:
            return f"{_fig(g['low'], row)} – {_fig(g['high'], row)}"
        return _fig(g.get("mid"), row)

    def _vs(row):
        v = row.get("vs_guide")
        if v is None:
            return "—"
        return f"{v * 100:+.1f} pts" if row.get("vs_unit") == "pts" else f"{v:+.1%}"

    body = [[Paragraph(_wh(h), st_lb) for h in ("Year", "Measure", "Management guided", "Reported", "On the midpoint", "Guided by, on")]]
    for p in periods[:4]:
        for i, r in enumerate(p.get("rows") or []):
            body.append([Paragraph(_strip(p.get("period") if i == 0 else ""), st_l), Paragraph(_strip(r.get("label")), st_l),
                         Paragraph(_strip(_guide(r)), st_v), Paragraph(_strip(_fig(r.get("actual"), r)), st_v),
                         Paragraph(_strip(_vs(r)), st_v),
                         Paragraph(_strip(f"{r.get('guide_source_kind')}, {r.get('given')}"), st_l)])
    w = [width * 0.10, width * 0.17, width * 0.22, width * 0.15, width * 0.12, width * 0.24]
    t = Table(body, colWidths=w)
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]))
    more = len(periods) - 4
    note = (_strip(track.get("summary") or "") + (f" {more} earlier period{'s' if more != 1 else ''} on the web report." if more > 0 else "")
            + " Delivered = at or above the low end of the guided range; gaps on the midpoint. Guided by: filed = the company's "
              "filed forecast, research = management guidance recorded by the research on that date.")
    return [Paragraph("Guidance track record", styles["RptSubsection"]), t, Spacer(1, 3), Paragraph(note, st_l)]


def _guidance_forecast_block_pdf(dcf_t: dict, styles, width: float) -> list:
    """The guidance-to-forecast table the DCF ran on (owner's five principles, 2026-10-03):
    archetype, the path to the target, the per-year operating lines, the invariants."""
    fc = dcf_t.get("guidance_forecast") or {}
    rows = fc.get("rows") or []
    if not rows:
        return []
    st_l = ParagraphStyle("_gfl", fontName="Helvetica", fontSize=6.5, leading=8)
    st_lb = ParagraphStyle("_gflb", parent=st_l, fontName="Helvetica-Bold")
    st_v = ParagraphStyle("_gfv", parent=st_l, alignment=2)
    ccy = dcf_t.get("reported_currency") or ""

    def _bn(v):
        try:
            return f"{float(v) / 1e9:,.1f}"
        except (TypeError, ValueError):
            return "—"

    def _p(v, signed=False):
        try:
            return f"{float(v):+.1%}" if signed else f"{float(v):.1%}"
        except (TypeError, ValueError):
            return "—"

    def _n(v):
        try:
            return f"{float(v):,.2f}"
        except (TypeError, ValueError):
            return "—"

    T = int(fc.get("horizon_years") or 0)
    tgt = fc.get("target") or {}
    head = (f"Guidance forecast — {_strip(str(fc.get('archetype_name') or ''))}: {T}-year path to "
            + (f"the {_strip(str(tgt.get('target_year')))} {_strip(str(tgt.get('metric')))} target" if tgt else "the FY+2 estimate")
            + f", EBIT margin {_p(fc.get('margin_start'))} → {_p(fc.get('margin_target'))} ({_strip(str(fc.get('margin_source') or ''))}), "
            f"then a {fc.get('fade_years')}-year fade")
    out = [Spacer(1, 4), Paragraph(head, st_lb)]
    # Owner, 2026-10-03 (interactive agent): a user's accepted override is printed where it acts.
    ovr = fc.get("override") or dcf_t.get("estimate_override") or {}
    if ovr:
        _b, _a = (ovr.get("before") or {}), (ovr.get("after") or {})
        out.append(Paragraph(_strip(
            f"USER OVERRIDE ({str(ovr.get('created_at') or '')[:10]}): {', '.join(ovr.get('fields') or [])}"
            + (f" — {ovr.get('note')}" if ovr.get("note") else "")
            + (f". The agent's base intrinsic value {float(_b['intrinsic_value']):,.2f} → {float(_a['intrinsic_value']):,.2f}; "
               f"12-month target {float(_b['12m_price_target']):,.2f} → {float(_a['12m_price_target']):,.2f}."
               if isinstance(_b.get("intrinsic_value"), (int, float)) and isinstance(_a.get("intrinsic_value"), (int, float))
               and isinstance(_b.get("12m_price_target"), (int, float)) and isinstance(_a.get("12m_price_target"), (int, float)) else ".")), st_lb))
    # CFA review 2026-12: the nine-step build trace (~350 words) restated this table and the lines under it; it stays
    # on the workbook's Guidance tab.
    hdr = [Paragraph(_wh(h), st_lb) for h in ("Year", f"Revenue ({ccy or 'USD'} bn)", "Growth", "EBIT margin", "EPS", f"UFCF ({ccy or 'USD'} bn)", "FCF margin", "Phase")]
    body = [hdr]
    for r in rows:
        if r.get("phase") == "steady" and r.get("year") not in (len(rows),):
            continue                                         # the steady years repeat; print the last one
        body.append([Paragraph(str(r.get("year")), st_l), Paragraph(_bn(r.get("revenue")), st_v), Paragraph(_p(r.get("growth"), True), st_v),
                     Paragraph(_p(r.get("ebit_margin")), st_v), Paragraph(_n(r.get("eps")), st_v), Paragraph(_bn(r.get("ufcf")), st_v),
                     Paragraph(_p(r.get("fcf_margin")), st_v), Paragraph(_strip(str(r.get("phase") or "")), st_l)])
    cw = [width * 0.07, width * 0.16, width * 0.11, width * 0.13, width * 0.12, width * 0.16, width * 0.12, width * 0.13]
    tbl = Table(body, colWidths=cw)
    tbl.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                             ("TOPPADDING", (0, 0), (-1, -1), 1.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.2)]))
    out += [tbl, Spacer(1, 3)]
    dec = fc.get("deconstruction") or {}
    if dec.get("ebit_T_implied") is not None:
        out.append(Paragraph(f"Target year back-solved: revenue {_bn(dec.get('revenue_T'))}bn, implied EBIT {_bn(dec.get('ebit_T_implied'))}bn"
                             + (f", implied tax-and-non-operating take {_p(dec.get('implied_tax_rate'))}" if dec.get("implied_tax_rate") is not None else "")
                             + (f"; guided CAGR {_p(dec.get('guided_cagr'))} vs market {_p(dec.get('market_cagr'))}" if dec.get("guided_cagr") is not None and dec.get("market_cagr") is not None else ""), st_l))
    term = fc.get("terminal") or {}
    if term:
        out.append(Paragraph(f"Terminal: growth {_p(term.get('tgr'))}, ROIC {_p(term.get('roic_terminal'))}, reinvestment {_p(term.get('reinvestment_rate'))}"
                             + (f"; implied exit EV/EBITDA {float(term['implied_exit_ev_ebitda']):.1f}x" if isinstance(term.get("implied_exit_ev_ebitda"), (int, float)) else "")
                             + (f" vs peer median {float(term['peer_ev_ebitda_median']):.1f}x" if isinstance(term.get("peer_ev_ebitda_median"), (int, float)) else ""), st_l))
    _inv = []
    for inv in fc.get("invariants") or []:
        mark = "PASS" if inv.get("ok") is True else ("FAIL" if inv.get("ok") is False else "n/a")
        _inv.append(f"{_strip(str(inv.get('name') or ''))} {mark}"
                    + (f" ({_strip(str(inv.get('detail') or ''))})" if inv.get("ok") is False else ""))
    if _inv:
        out.append(Paragraph("Checks: " + "; ".join(_inv) + ".", st_l))
    for f in fc.get("flags") or []:
        out.append(Paragraph(f"Flag: {_strip(str(f))[:220]}", st_l))
    return out


def _analyst_sotp_block_pdf(dcf_t: dict, styles, width: float, cross_check: bool = False) -> list:
    """The analyst sum-of-the-parts (dcf_range.sotp_breakdown): each segment's
    forward revenue, the method and multiple it was valued on, its value, then
    the bridge -- associates, net cash, holdco discount -- to a per-share figure.
    Web (both render paths) and the Excel model already show it; the PDF did not.

    `cross_check` (owner, 2026-12-02) prints dcf_range.sotp_crosscheck instead: the profit-based segment SOTP,
    labelled as a cross-check that is not in the valuation, with its multiple derivations; it prints its rows even
    when no total is published (an unpriced part says why).
    """
    b = (dcf_t.get("sotp_crosscheck") if cross_check else dcf_t.get("sotp_breakdown")) or {}
    rows = b.get("rows") or []
    if cross_check:
        if not rows:
            return []
    elif not _leg_carries_weight(dcf_t, _SOTP_FAMILY_LEGS):
        rows = []                                  # not in the blend: no SOTP table
    if not cross_check and (not rows or b.get("per_share_reporting") is None):
        return _degraded_sotp_block_pdf(dcf_t, styles, width)
    ccy = b.get("reporting_currency") or ""
    st_l = ParagraphStyle("_asl", fontName="Helvetica", fontSize=6.5, leading=8)
    st_lb = ParagraphStyle("_aslb", parent=st_l, fontName="Helvetica-Bold")
    st_v = ParagraphStyle("_asv", parent=st_l, alignment=2)

    def _bn(v):
        try:
            return f"{float(v) / 1e9:,.2f}bn"
        except (TypeError, ValueError):
            return "—"

    def _x(v):
        try:
            return f"{float(v):.1f}x"
        except (TypeError, ValueError):
            return "—"

    _rev_lab = str(b.get("revenue_label") or "Fwd revenue")
    hdr = [Paragraph(_wh(h), st_lb) for h in ("Segment", f"{_rev_lab} ({ccy or 'USD'})", "Method", "Multiple", f"Value ({ccy or 'USD'})")]
    body = [hdr]
    for r in rows:
        body.append([Paragraph(_strip(str(r.get("name") or "")), st_l), Paragraph(_bn(r.get("revenue_fwd")), st_v),
                     Paragraph(_strip(str(r.get("method") or "")), st_l), Paragraph(_x(r.get("multiple")), st_v),
                     Paragraph(_bn(r.get("value")), st_v)])
    body.append([Paragraph("<b>Sum of segments</b>", st_l), "", "", "", Paragraph(_bn(b.get("segment_value")), st_v)])
    if b.get("associates"):
        body.append([Paragraph("<b>+ Associates / investments</b>", st_l), "", "", "", Paragraph(_bn(b.get("associates")), st_v)])
    for adj in b.get("adjustments") or []:            # growth premium, minority interest, corporate cost ...
        body.append([Paragraph(f"<b>{'+' if (adj.get('amount') or 0) >= 0 else '−'} {_strip(str(adj.get('label') or ''))}</b>", st_l),
                     "", "", "", Paragraph(_bn(abs(adj.get("amount") or 0.0)), st_v)])
    _nc = b.get("net_cash") or 0.0
    body.append([Paragraph(f"<b>{'+ Net cash' if _nc >= 0 else '− Net debt'}</b>", st_l), "", "", "", Paragraph(_bn(abs(_nc)), st_v)])
    body.append([Paragraph("<b>= NAV</b>", st_l), "", "", "", Paragraph(_bn(b.get("nav")), st_v)])
    if b.get("holdco_discount_pct"):
        body.append([Paragraph(f"<b>- Holdco discount ({_pct_s(b.get('holdco_discount_pct'), signed=False)})</b>", st_l),
                     "", "", "", Paragraph(_bn(b.get("holdco_discount")), st_v)])
    body.append([Paragraph("<b>= Equity value</b>", st_l), "", "", "", Paragraph(_bn(b.get("final")), st_v)])
    body.append([Paragraph(f"<b>Per share ({ccy})</b>", st_l), "", "", "",
                 Paragraph(f"<b>{_money(b.get('per_share_reporting'))}</b>", st_v)])
    lab_w = width * 0.30
    col_w = (width - lab_w) / 4.0
    t = Table(body, colWidths=[lab_w, col_w, col_w, col_w, col_w])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.black),
                           ("LINEABOVE", (0, len(rows) + 1), (-1, len(rows) + 1), 0.4, colors.black),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]))
    _method = str(b.get("method") or "SOTP (analyst)")
    _w = b.get("weight")
    _tail = (" · cross-check, not in the valuation" if cross_check
             else (f" · {float(_w):.0%} of the valuation" if isinstance(_w, (int, float)) and _w > 0 else ""))
    out = [Paragraph(f"Sum of the parts — {_strip(_method)}" + _tail
                     + _src_mark(*(("sotp_crosscheck", "captive") if cross_check else ("sotp",))), styles["RptLabel"])]
    if b.get("sentence"):
        out.append(Paragraph(_strip(str(b["sentence"])), styles["RptBody"]))
    out += [t, Spacer(1, 4)]
    for rem in b.get("reminders") or []:
        out.append(Paragraph(_strip(str(rem)), styles["RptBody"]))
    if b.get("basis_note"):
        out.append(Paragraph(_strip(str(b["basis_note"])), styles["RptBody"]))
    if cross_check:
        for r in rows:                              # every multiple with its current-market derivation
            if r.get("rationale"):
                out.append(Paragraph(f"{_strip(str(r.get('name') or ''))}: {_strip(str(r['rationale']))[:300]}",
                                     st_l))
    if (b.get("sources") or {}).get("all") in ("gemini_grounded", "gemini_accepted"):
        out.append(Paragraph("Segments and multiple ranges: owner-accepted, cited inputs (midpoint of each "
                             "range applied). Source: Financial Modeling Prep for the group anchors.",
                             styles["RptBody"]))
    return out


def _valuation_summary(dcf_t: dict, scen: dict, styles, page_w: float) -> list:
    """Intrinsic value → 12m target, per scenario, by the one rule every name uses."""
    pb = dcf_t.get("pt_bridge") or {}
    sc = pb.get("scenarios") or {}
    _rs = dcf_t.get("rating_state") or {}
    if _rs.get("state") == "unrated":
        return [Paragraph(f"No 12-month target: Unrated — {_strip(str(_rs.get('reason') or ''))}. "
                          f"Method values below are indicative only.", styles["RptBody"])]
    if not sc:
        return [Paragraph("Target derivation not recorded for this run.", styles["RptBody"])]
    spot, cap = pb.get("spot"), pb.get("capture")
    # CFA review 2026-12: one line. The capture reason is printed once, under Target methodology on page 2.
    out = [Paragraph(
        f"Target = [price + capture × (IV − price)] × (1 + cost of equity − dividend yield): "
        f"price {_money(spot)}, capture {_cap_pct(cap)}."
        + (f" Carry × {float((pb.get('carry') or {}).get('factor')):.4f} (cost of equity "
           f"{float((pb.get('carry') or {}).get('cost_of_equity')):.2%} less dividend yield "
           f"{float((pb.get('carry') or {}).get('dividend_yield') or 0.0):.2%})."
           if isinstance((pb.get("carry") or {}).get("factor"), (int, float))
           and isinstance((pb.get("carry") or {}).get("cost_of_equity"), (int, float)) else "")
        if isinstance(cap, (int, float)) else _strip(pb.get("rule") or ""), styles["RptBody"]), Spacer(1, 3)]
    hdr = [Paragraph(_wh(x), styles["RptLabel"])
           for x in ("Scenario", "Probability", "Intrinsic value", "Gap to price", "12m target", "vs price")]
    rows = [hdr]
    for s in ("bear", "base", "bull"):
        d = sc.get(s) or {}
        iv, tg = d.get("intrinsic_value"), d.get("target")
        p = (scen.get(s) or {}).get("probability")
        gap = (float(iv) - float(spot)) if isinstance(iv, (int, float)) and isinstance(spot, (int, float)) else None
        vs = ((float(tg) - float(spot)) / float(spot) * 100
              if isinstance(tg, (int, float)) and isinstance(spot, (int, float)) and spot else None)
        rows.append([Paragraph(s.title(), styles["RptBody"]),
                     Paragraph(f"{float(p):.0%}" if isinstance(p, (int, float)) else "—", styles["RptValue"]),
                     Paragraph(_money(iv), styles["RptValue"]),
                     Paragraph(_money(gap) if gap is not None else "—", styles["RptValue"]),
                     Paragraph(_money(tg), styles["RptValue"]),
                     Paragraph(_pct_s(vs) if vs is not None else "—", styles["RptValue"])])
    pw = scen.get("12m_price_target")
    rows.append([Paragraph("<b>Probability-weighted</b>", styles["RptLabel"]), "",
                 Paragraph(f"<b>{_money(scen.get('expected_value'))}</b>", styles["RptLabel"]), "",
                 Paragraph(f"<b>{_money(pw)}</b>", styles["RptLabel"]),
                 Paragraph(f"<b>{_pct_s((float(pw) - float(spot)) / float(spot) * 100)}</b>"
                           if isinstance(pw, (int, float)) and isinstance(spot, (int, float)) and spot
                           else "", styles["RptLabel"])])
    out.append(_block_table(rows, [page_w * w for w in (0.20, 0.14, 0.18, 0.16, 0.16, 0.16)],
                            styles, total_rows=1))
    return out


#: Owner, 2026-11-25: the rating and target are 12-month calls; the writer's "medium" is not a horizon.
_HORIZON = "12 months"


def _disclosures_for(result: dict, ticker: str) -> dict:
    """data.report_disclosures[ticker] when the run published it, else built now (older runs)."""
    d = (result.get("report_disclosures") or {}).get(ticker)
    if isinstance(d, dict) and d and "error" not in d:
        return d
    try:
        from src.utils.report_disclosures import build_report_disclosures
        return build_report_disclosures(result, ticker)
    except Exception:                                      # noqa: BLE001
        return {}


def _methodology_and_street_block(disc: dict, styles) -> list:
    """Page 1, under the scenarios: how the target is set, and why it sits outside the Street range."""
    out: list = []
    tm = (disc.get("target_methodology") or {}).get("text")
    if tm:
        out.append(Paragraph(f"<b>Target methodology.</b> {_strip(tm)}", styles["RptBody"]))
        out.append(Spacer(1, 3))
    for note in disc.get("method_notes") or []:
        out.append(Paragraph(f"<b>Method note.</b> {_strip(note)}", styles["RptBody"]))
        out.append(Spacer(1, 3))
    pi = disc.get("priced_in") or {}
    if pi.get("applies") and pi.get("text"):
        out.append(Paragraph(f"<b>What the price requires.</b> {_strip(pi['text'])}", styles["RptBody"]))
        out.append(Spacer(1, 3))
    vc = disc.get("vs_consensus") or {}
    if vc.get("applies") and vc.get("text"):
        out.append(Paragraph(f"<b>Versus the Street.</b> {_strip(vc['text'])}", styles["RptBody"]))
        out.append(Spacer(1, 3))
    return out


def _target_split_text(scen: dict) -> "str | None":
    """CFA round 2, D1 (owner, 2026-12-05): the weighted target split into its carry and capture parts, plus the
    direction-guard sentence whenever the guard bound. None for a run without the decomposition (older runs)."""
    g = (scen or {}).get("target_decomposition") or {}
    w = g.get("weighted") or {}
    spot = g.get("spot")
    if not all(isinstance(x, (int, float)) for x in (spot, w.get("target"), w.get("carry_part"), w.get("capture_part"))):
        return None
    txt = (f"Target split: price {_money(spot)} + carry {_money(w['carry_part'])} ({_pct_s(w['carry_pct'] * 100)}) "
           f"+ capture {_money(w['capture_part'])} ({_pct_s(w['capture_pct'] * 100)}) = {_money(w['target'])} "
           f"(probability-weighted IV {_money(w.get('intrinsic_value'))}).")
    if g.get("binds") and g.get("sentence"):
        txt += " " + str(g["sentence"])
    return txt


def _target_split_block(scen: dict, styles) -> list:
    t = _target_split_text(scen)
    if not t:
        return []
    return [Paragraph(f"<b>Target split.</b> {_strip(t[len('Target split: '):])}", styles["RptBody"]), Spacer(1, 3)]


def _risks_to_rating_block(decision: dict, styles, width: float) -> list:
    risks = [r for r in (decision.get("risks_to_rating") or []) if r]
    if not risks:
        return []
    out = _section_header("RISKS TO RATING", width)
    for r in risks:
        out.append(Paragraph(_strip(str(r)), styles["RptBullet"], bulletText="•"))
    return out


def _risk_metrics_for_pdf(result: dict, ticker: str) -> dict:
    rm = (result.get("risk_metrics") or {}).get(ticker)
    if rm:
        return rm
    try:
        from src.agents.analysis.risk_metrics import assemble_risk_metrics
        return assemble_risk_metrics(result, ticker, as_of=result.get("run_at") or result.get("end_date"))
    except Exception:                                      # noqa: BLE001
        return {}


def _balance_sheet_risk_block(rm: dict, styles, width: float) -> list:
    """Owner, 2026-11-27: the Balance sheet & risk card -- value plus one plain line per metric,
    "n/a -- reason" when the run did not have it. Same block as the web card (data.risk_metrics)."""
    metrics = (rm or {}).get("metrics") or []
    if not metrics:
        return []
    out = _section_header("BALANCE SHEET & RISK", width)
    rows = []
    for m in metrics:
        val = m.get("display") or f"n/a — {m.get('reason') or 'not in this run'}"
        rows.append([Paragraph(_strip(str(m.get("label") or "")), styles["RptLabel"]),
                     Paragraph(_strip(str(val)), styles["RptValue"]),
                     Paragraph(_strip(str(m.get("explain") or "")), styles["RptSource"])])
    t = Table(rows, colWidths=[width * 0.26, width * 0.30, width * 0.44], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("VALIGN",       (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",   (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 2),
        ("LEFTPADDING",  (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW",    (0, 0), (-1, -1), 0.25, C_LGREY),
    ]))
    out.append(t)
    chk = (rm or {}).get("balance_sheet_check") or {}
    if chk.get("evidence"):
        out.append(Spacer(1, 3))
        out.append(Paragraph(f"<b>Value-trap balance-sheet check: {_strip(str(chk.get('status') or ''))}.</b> "
                             f"{_strip(str(chk['evidence']))}", styles["RptBody"]))
    return out


def _disclosures_section(ticker: str, disc: dict, styles, page_w: float, multi: bool) -> list:
    """Last section: data limitations for this run, then the standing disclosures."""
    out: list = []
    if multi:
        out.append(Paragraph(f"Ticker: {ticker}", styles["RptSubsection"]))
    lim = disc.get("data_limitations") or []
    out.append(Paragraph("Data limitations", styles["RptSubsection"]))
    if lim:
        for x in lim:
            out.append(Paragraph(_strip(str(x)), styles["RptBullet"], bulletText="•"))
    else:
        out.append(Paragraph("No data limitations were recorded for this report.", styles["RptBody"]))
    out.append(Spacer(1, 4))
    out.append(Paragraph("Disclosures", styles["RptSubsection"]))
    bm = disc.get("benchmark") or {}
    rows = [("Horizon", disc.get("horizon") or _HORIZON),
            ("Rating definition", disc.get("rating_definition")),
            ("Benchmark", (f"{bm.get('name')}: expected 12-month return "
                           f"{float(bm['expected_return']):.1%} ({bm.get('basis') or 'market cost of equity'})")
             if bm.get("name") and isinstance(bm.get("expected_return"), (int, float)) else None),
            ("Rating mapping", disc.get("regulatory_mapping")),
            ("AI-generated text", disc.get("ai_disclosure")),
            ("Data sources", "; ".join(disc.get("data_sources") or []) or None),
            ("Data as of", disc.get("as_of")),
            ("Limitations", " ".join(disc.get("limitations") or []) or None)]
    out.append(_block_table([[Paragraph(a, styles["RptLabel"]), Paragraph(_strip(str(b)), styles["RptBody"])]
                             for a, b in rows if b],
                            [page_w * 0.22, page_w * 0.78], styles, header=False))
    out.append(Spacer(1, 6))
    return out


def _decision_section(decision: dict, scen: dict, dcf_t: dict, styles, page_w: float,
                      standing_in_disclosures: bool = False) -> list:
    """Final section: the trade and the rating, as decided."""
    rv = decision.get("research_view") or {}
    er = decision.get("entry_range")
    entry = (f"{_money(er[0])} – {_money(er[1])}"
             if isinstance(er, list) and len(er) == 2 and all(isinstance(x, (int, float)) for x in er) else "—")
    _rs = dcf_t.get("rating_state") or {}
    _unrated = _rs.get("state") == "unrated"
    iv = (scen.get("reconciliation") or {}).get("blended_iv") or rv.get("intrinsic_value")
    w = decision.get("position_size_pct")
    rows = [
        ("Rating", "UNRATED" if _unrated else _strip(rv.get("rating_label") or decision.get("rating_label") or "—")),
        ("Trade action", _strip(decision.get("action", "—")).upper()),
        # Owner, 2026-09-26: an Unrated name publishes no target and no fair value.
        ("12-month target", f"N/A — Unrated: {_strip(str(_rs.get('reason') or ''))}" if _unrated
         else _money(decision.get("price_target") or scen.get("12m_price_target"))),
        ("Fair value (IV)", "N/A (indicative figures in the method table)" if _unrated else _money(iv)),
        ("Price", _money(scen.get("current_price") or rv.get("price"))),
        ("Position weight", f"{float(w):.1%}" if isinstance(w, (int, float)) else "—"),
        ("Entry range", entry),
        ("Stop loss", _money(decision.get("stop_loss"))),
        ("Time horizon", _HORIZON),
    ]
    tsr = rv.get("tsr_12m")
    if isinstance(tsr, (int, float)):
        bm = (rv.get("benchmark") or {})
        rows.append(("12m total return", f"{tsr:+.1%}"
                     + (f" vs {_strip(bm.get('name'))} {float(bm.get('expected_return')):.1%}"
                        if bm.get("name") and isinstance(bm.get("expected_return"), (int, float)) else "")))
    out = [_block_table([[Paragraph(a, styles["RptLabel"]), Paragraph(b, styles["RptValue"])] for a, b in rows],
                        [page_w * 0.26, page_w * 0.74], styles, header=False), Spacer(1, 4)]
    # CFA review 2026-12: the TSR sentence is printed on page 1 and the rating definition and regulatory mapping in
    # Section 5; printing them here as well repeated ~110 words. Only a run without Section 5 text keeps them here.
    for key in (() if standing_in_disclosures else ("callout", "rating_definition", "disclaimer")):
        if rv.get(key):
            out.append(Paragraph(_strip(rv[key]), styles["RptSource"] if key != "callout" else styles["RptBody"]))
    return out



# ── Financial statements page (sell-side two-column layout) ────────────────────

_PER_SHARE_HINTS = ("eps", "per_share", "bvps", "dps")


def _is_per_share(row: dict) -> bool:
    k = str(row.get("key") or "").lower()
    lab = str(row.get("label") or "").lower()
    return any(h in k for h in _PER_SHARE_HINTS) or "per share" in lab or "eps" in lab


def _fs_num(v, per_share: bool) -> str:
    """Millions to one decimal (per-share lines unscaled, two decimals); negatives in parentheses."""
    if not isinstance(v, (int, float)):
        return "\u2013"
    x = float(v) if per_share else float(v) / 1e6
    # No decimal from 100,000 mn: a bank's "(1,471,468.0)" wrapped mid-cell (A-share review 2026-12-15, ICBC/ABC).
    body = f"{abs(x):,.2f}" if per_share else (f"{abs(x):,.0f}" if abs(x) >= 1e5 else f"{abs(x):,.1f}")
    return f"({body})" if x < 0 else body


def _fs_pct(v) -> str:
    """A ratio as a percentage to one decimal; negatives in parentheses."""
    if not isinstance(v, (int, float)):
        return "–"
    x = float(v) * 100
    return f"({abs(x):,.1f})" if x < 0 else f"{x:,.1f}"


def _fs_table(title: str, periods: list, rows: list, styles, width: float,
              pct_rows: bool = False) -> list:
    """One statement block: title rule, period header, rows (bold = subtotal)."""
    lab_w = width * (0.40 if len(periods) <= 5 else 0.26)
    col_w = (width - lab_w) / max(len(periods), 1)
    st_l = ParagraphStyle("_fsl", fontName="Helvetica", fontSize=6.5, leading=8)
    st_lb = ParagraphStyle("_fslb", parent=st_l, fontName="Helvetica-Bold")
    st_v = ParagraphStyle("_fsv", parent=st_l, alignment=2)
    st_vb = ParagraphStyle("_fsvb", parent=st_v, fontName="Helvetica-Bold")
    data = [[Paragraph("", st_l)] + [Paragraph(f"<b>{_strip(str(p)).replace('FY', 'FY')}</b>", st_vb)
                                      for p in periods]]
    bold_rows = []
    for r in rows:
        emph = bool(r.get("emphasis"))
        ind = "&nbsp;&nbsp;" * int(r.get("indent") or 0)
        vals = r.get("values") or {}
        if pct_rows:
            cells = [_fs_pct(vals.get(p)) for p in periods]
        else:
            ps = _is_per_share(r)
            cells = [_fs_num(vals.get(p), ps) for p in periods]
        data.append([Paragraph(ind + _strip(str(r.get("label") or "")), st_lb if emph else st_l)]
                    + [Paragraph(c, st_vb if emph else st_v) for c in cells])
        if emph:
            bold_rows.append(len(data) - 1)
    t = Table(data, colWidths=[lab_w] + [col_w] * len(periods), hAlign="LEFT")
    style = [
        ("TOPPADDING", (0, 0), (-1, -1), 0.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.6),
        ("LEFTPADDING", (0, 0), (-1, -1), 1), ("RIGHTPADDING", (0, 0), (-1, -1), 1),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, C_NAVY),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    t.setStyle(TableStyle(style))
    head = ParagraphStyle("_fsh", fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=C_NAVY)
    return [Paragraph(title, head), HRFlowable(width="100%", thickness=0.75, color=C_NAVY, spaceAfter=2),
            t, Spacer(1, 8)]


def _fs_ratio_rows(stmts: dict, periods: list) -> list:
    """Growth & margins derived from the statement rows themselves."""
    def row(section, key):
        for r in (stmts.get(section) or {}).get("rows") or []:
            if r.get("key") == key:
                return r.get("values") or {}
        return {}

    rev = row("income", "revenue")
    out = []

    def add(label, fn):
        vals = {}
        for i, p in enumerate(periods):
            try:
                v = fn(i, p)
            except (KeyError, TypeError, ValueError, ZeroDivisionError):   # line absent that year
                v = None
            vals[p] = v
        if any(isinstance(v, (int, float)) for v in vals.values()):
            out.append({"label": label, "values": vals})

    def growth(src):
        return lambda i, p: (src[p] / src[periods[i - 1]] - 1) if i > 0 and src.get(periods[i - 1]) else None

    def margin(src):
        return lambda i, p: src[p] / rev[p] if rev.get(p) else None

    ebitda, ni = row("income", "ebitda"), row("income", "net_income")
    gp, op = row("income", "gross_profit"), row("income", "operating_income")
    fcf = row("cashflow", "free_cash_flow")
    eq = row("balance", "shareholders_equity") or row("balance", "total_equity")
    add("Revenue growth", growth(rev))
    add("EBITDA growth", growth(ebitda))
    add("Net income growth", growth(ni))
    add("Gross margin", margin(gp))
    add("EBITDA margin", margin(ebitda))
    add("Operating margin", margin(op))
    add("Net margin", margin(ni))
    add("FCF margin", margin(fcf))
    add("ROE", lambda i, p: ni[p] / eq[p] if eq.get(p) else None)
    return out


def _fs_forecast_values(th: dict) -> dict:
    """The three-statement model's series keyed like the reported rows. The mapping lives in
    src/tools/financial_statements.forecast_values so the PDF, the web page and the mobile
    view print the same figure on the same line."""
    from src.tools.financial_statements import forecast_values
    return forecast_values(th)


def _fs_reconciliation_table(th: dict, styles, width: float) -> list:
    """The five assertions per forecast column, beneath the statements (owner's execution mandate)."""
    rc = th.get("reconciliation") or {}
    labels = th.get("fy_labels") or []
    if not rc.get("assertions") or not labels:
        return []
    st_l = ParagraphStyle("_fsrl", fontName="Helvetica", fontSize=6.5, leading=8)
    st_lb = ParagraphStyle("_fsrlb", parent=st_l, fontName="Helvetica-Bold")
    st_v = ParagraphStyle("_fsrv", parent=st_l, alignment=2)
    st_vb = ParagraphStyle("_fsrvb", parent=st_v, fontName="Helvetica-Bold")
    by_id: dict = {}
    for a in rc["assertions"]:
        by_id.setdefault(a["id"], (a["name"], []))[1].append(a["ok"])
    data = [[Paragraph("", st_l)] + [Paragraph(f"<b>{_strip(str(p))}</b>", st_vb) for p in labels]]
    for aid in sorted(by_id):
        name, oks = by_id[aid]
        data.append([Paragraph(f"{aid}. {_strip(str(name))}", st_l)] + [Paragraph("OK" if ok else "FAIL", st_vb if not ok else st_v) for ok in oks[:len(labels)]])
    data.append([Paragraph("Suite result", st_lb)] + [Paragraph("ALL OK" if rc.get("ok") else "FAIL", st_vb) for _ in labels])
    lab_w = width * 0.46
    t = Table(data, colWidths=[lab_w] + [(width - lab_w) / len(labels)] * len(labels), hAlign="LEFT")
    t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 0.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.6), ("LEFTPADDING", (0, 0), (-1, -1), 1),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 1), ("LINEBELOW", (0, 0), (-1, 0), 0.5, C_NAVY), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    head = ParagraphStyle("_fsrh", fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=C_NAVY)
    out = [Paragraph("Reconciliation suite (forecast years)", head), HRFlowable(width="100%", thickness=0.75, color=C_NAVY, spaceAfter=2), t, Spacer(1, 4)]
    cov = [c for c in (th.get("coverage") or []) if str(c.get("status", "")).lower().startswith(("missing", "default"))]
    if cov:
        out.append(Paragraph("Assumptions not from the agent or the filings: " + "; ".join(f"{_strip(str(c.get('assumption')))} ({_strip(str(c.get('status')))})" for c in cov)[:400], styles["RptSource"]))
    for note in th.get("notes") or []:
        out.append(Paragraph(_strip(str(note))[:300], styles["RptSource"]))
    return out


def _financial_statements_page(fs: dict, styles, page_w: float, dcf_t: "dict | None" = None) -> list:
    """Income statement, balance sheet and cash flow: the last four fiscal years and, when the valuation
    agent's three-statement forecast exists for an operating company, FY+1E..FY+5E in the same tables
    (owner, 2026-10-03), with the reconciliation suite beneath."""
    if not isinstance(fs, dict) or not fs.get("statements"):
        return []
    stmts = fs["statements"]
    periods = list(fs.get("periods") or [])[-4:]
    if not periods:
        return []
    th = (dcf_t or {}).get("three_statements") or {}
    fc_labels = list(th.get("fy_labels") or []) if (th.get("fy_labels") and not th.get("skipped") and th.get("kind") in (None, "operating") and th.get("income")) else []
    if fc_labels:
        import copy as _copy
        stmts = _copy.deepcopy(stmts)
        fv = _fs_forecast_values(th)
        for sec, keyed in fv.items():
            for r in (stmts.get(sec) or {}).get("rows") or []:
                series = keyed.get(r.get("key"))
                if series:
                    vals = r.setdefault("values", {})
                    for lab, x in zip(fc_labels, series):
                        if x is not None:
                            vals[lab] = x
        # Owner, 2026-12-07: the forecast's cost lines are defined by the model, not by the filing's layout -- operating
        # expense is gross profit - EBIT, SG&A is what is left after R&D, D&A a memo line (the filings do not split it
        # between cost of goods and operating expense). The labels say so, and the memo line prints beneath EBIT.
        if "opex" in (th.get("income") or {}):
            _relabel = {"operating_expense": "Operating expenses (gross profit − EBIT)",
                        "research_and_development": "Research & development", "selling_general_admin": "SG&A and other"}
            _inc_rows = (stmts.get("income") or {}).get("rows") or []
            for r in _inc_rows:
                if r.get("key") in _relabel:
                    r["label"] = _relabel[r["key"]]
            if _inc_rows and not any(r.get("key") == "da_memo" for r in _inc_rows):
                _da_hist = next((dict(r.get("values") or {}) for r in ((stmts.get("cashflow") or {}).get("rows") or [])
                                 if r.get("key") == "depreciation_and_amortization"), {})
                _da_vals = {k: v for k, v in _da_hist.items() if k not in fc_labels}
                for lab, x in zip(fc_labels, (fv.get("cashflow") or {}).get("depreciation_and_amortization") or []):
                    if x is not None:
                        _da_vals[lab] = x
                _at = next((j + 1 for j, r in enumerate(_inc_rows) if r.get("key") == "operating_income"), len(_inc_rows))
                _inc_rows.insert(_at, {"key": "da_memo", "label": "D&A (memo)", "values": _da_vals})
        periods = periods + fc_labels
    ccy = _strip(str(fs.get("currency") or "")).upper()
    unit = f"{ccy} mn" if ccy else "mn"
    gutter = 7 * mm
    col = page_w if fc_labels else (page_w - gutter) / 2            # nine columns need the full width
    left, right = [], []
    ratios = _fs_ratio_rows(stmts, periods)
    if ratios:
        left += _fs_table("Growth &amp; Margins (%)", periods, ratios, styles, col, pct_rows=True)
    if stmts.get("income"):
        left += _fs_table(f"Income Statement ({unit})", periods, stmts["income"].get("rows") or [], styles, col)
    if stmts.get("balance"):
        right += _fs_table(f"Balance Sheet ({unit})", periods, stmts["balance"].get("rows") or [], styles, col)
    if stmts.get("cashflow"):
        right += _fs_table(f"Cash Flow ({unit})", periods, stmts["cashflow"].get("rows") or [], styles, col)
    for k, st in stmts.items():                                  # any further section (e.g. bank layouts)
        if k not in ("income", "balance", "cashflow") and isinstance(st, dict) and st.get("rows"):
            (left if len(left) <= len(right) else right).extend(
                _fs_table(f"{_strip(str(st.get('title') or k))} ({unit})", periods, st["rows"], styles, col))
    if fc_labels:
        out = left + right + _fs_reconciliation_table(th, styles, page_w)
        ovr = th.get("override") or (dcf_t or {}).get("estimate_override") or {}
        out.append(Paragraph("Source: company filings via Financial Modeling Prep for the fiscal years as reported; "
                             f"{fc_labels[0]}–{fc_labels[-1]} are the valuation agent's three-statement forecast on its guidance-derived estimates "
                             "(the Model tab of the workbook carries every assumption and its source); per-share lines unscaled."
                             + (f" USER OVERRIDE ({str(ovr.get('created_at') or '')[:10]}): {_strip(', '.join(ovr.get('fields') or []))}." if ovr else ""), styles["RptSource"]))
        return out
    grid = Table([[left, right]], colWidths=[col + gutter, col], hAlign="LEFT")
    grid.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), gutter),
        ("RIGHTPADDING", (1, 0), (1, 0), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    tail = [grid]
    if th.get("skipped"):
        tail.append(Paragraph("Forecast columns withheld: " + _strip(str(th["skipped"]))[:300], styles["RptSource"]))
    elif th.get("kind") in ("bank", "insurer") and th.get("fy_labels"):
        tail.append(Paragraph("Forecast: the earnings-and-capital model's lines print under the valuation summary; a bank's reported layout does not carry them here.", styles["RptSource"]))
    return tail + [Paragraph("Source: company filings via Financial Modeling Prep. Fiscal years as reported; "
                             "per-share lines unscaled.", styles["RptSource"])]


# ── Full-width section header bar ──────────────────────────────────────────────
def _sources_section(regs: dict, styles, page_w: float) -> list:
    """The numbered SOURCES list (P0-2, owner 2026-12-03): every source the report rests on, grouped by type, with
    its link. Numbers match the markers in the text and on the web. [] when no ticker has a source."""
    out: list = []
    multi = len([r for r in regs.values() if r and r.get("items")]) > 1
    st_n = ParagraphStyle("_srcn", fontName="Helvetica-Bold", fontSize=6.5, leading=8)
    st_t = ParagraphStyle("_srct", fontName="Helvetica", fontSize=6.5, leading=8)
    st_g = ParagraphStyle("_srcg", fontName="Helvetica-Bold", fontSize=7, leading=9, spaceBefore=4)
    for t, reg in regs.items():
        items = (reg or {}).get("items") or []
        if not items:
            continue
        if not out:
            out.append(Paragraph("Numbered as marked in this report. A figure without a number is a model estimate "
                                 "or has no recorded source; a link is printed only where the source carries one.",
                                 styles["RptSource"]))
            out.append(Spacer(1, 3))
        if multi:
            out.append(Paragraph(_strip(t), styles["RptSubsection"]))
        group = None
        rows: list = []

        def _flush():
            if rows:
                tbl = Table(list(rows), colWidths=[page_w * 0.06, page_w * 0.94], hAlign="LEFT")
                tbl.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                         ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                                         ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                                         ("LINEBELOW", (0, 0), (-1, -1), 0.2, C_LGREY)]))
                out.append(tbl)
                rows.clear()
        for it in items:
            if it.get("type_label") != group:
                _flush()
                group = it.get("type_label")
                out.append(Paragraph(_strip(group or ""), st_g))
            meta = " · ".join(_strip(x) for x in (it.get("publisher"), it.get("date"), it.get("where")) if x)
            body = f"<b>{_strip(it.get('title'))}</b>" + (f" — {meta}" if meta else "")
            if it.get("verified") is False:
                body += " · <i>not verified</i>"
            if it.get("tier") == "low":
                body += " · <i>low-tier</i>"               # social / video / user-generated / unrecognised host
            if it.get("snippet"):
                body += f"<br/><i>“{_strip(str(it['snippet'])[:220])}”</i>"
            if it.get("url") and re.search(r"(\.\.\.|…)/?$", str(it["url"])):
                # Owner, 2026-12-07 (backfill; MU 2d0672e2, 8031.T 6e59b8b5): the research notes stored a URL cut short
                # ("/press-release/2026/..."), which no link can open; printed as text, never as a live link.
                body += f"<br/>{_strip(str(it['url']))[:150]} <i>(address cut short in the research notes)</i>"
            elif it.get("url"):
                # 2026-12-07 (600276.SS): the href is percent-encoded (a CJK path is not a valid attribute value for
                # ReportLab's parser, and not a valid URL); the visible text keeps the characters as the source wrote them.
                _raw = str(it["url"])
                _href = _strip(_urlquote(_raw, safe=":/?#[]@!$&'()*+,;=%~"))
                u = _strip(_raw.replace('"', "%22"))
                body += f'<br/><link href="{_href}" color="#1a4f8b">{u[:150]}</link>'
            rows.append([Paragraph(f"[{it.get('n')}]", st_n), Paragraph(body, st_t)])
        _flush()
        n_x = len((reg or {}).get("excluded") or [])
        if n_x:
            out.append(Paragraph(f"{n_x} source{'s' if n_x != 1 else ''} about a different company "
                                 f"{'were' if n_x != 1 else 'was'} excluded from this list.", styles["RptSource"]))
    return out


def _section_header(text: str, page_w: float) -> list:
    """GS-style section header: bold navy text + 0.75pt navy rule. Returns a list."""
    _sty = ParagraphStyle(
        name="_sh_inner",
        fontName="Helvetica-Bold", fontSize=9.5, leading=12,
        textColor=C_NAVY, spaceBefore=8, spaceAfter=2,
    )
    return [
        Paragraph(text, _sty),
        HRFlowable(width="100%", thickness=0.75, color=C_NAVY, spaceAfter=4),
    ]


# ── Per-ticker splitter ─────────────────────────────────────────────────────────
def generate_pdf_reports_per_ticker(result: dict) -> list[str]:
    """Generate one PDF per ticker from a multi-ticker pipeline result.

    For a single-ticker result this is equivalent to ``generate_pdf_report(result)``
    returning ``[path]``.

    For a multi-ticker result the pipeline's shared context (macro_regime, sector,
    industry_brief, deep_research, etc.) is replicated into every per-ticker
    sub-result, while per-ticker dicts (decisions, dcf_range, scenario_analysis,
    power_law_analysis, value_trap_analysis, analyst_signals,
    short_interest, earnings_quality, insider_activity, news_sentiment,
    analyst_revisions) are sliced so each sub-result contains only that ticker.

    Each sub-result then has ``len(decisions) == 1`` and ``generate_pdf_report``
    automatically selects the full single-ticker cover-page layout.

    Returns:
        List of absolute paths to the generated PDFs (one per ticker, in order).
    """
    decisions = result.get("decisions") or {}
    tickers   = list(decisions.keys())

    if len(tickers) <= 1:
        # Nothing to split — call existing function directly
        return [generate_pdf_report(result)]

    # Keys whose values are {ticker: ...} dicts that must be sliced per run
    _PER_TICKER_KEYS = (
        "decisions",
        "dcf_range",
        "scenario_analysis",
        "power_law_analysis",
        "value_trap_analysis",
        "short_interest",
        "earnings_quality",
        "insider_activity",
        "news_sentiment",
        "analyst_revisions",
    )

    # analyst_signals has shape {agent_key: {ticker: signal}} — needs separate handling
    analyst_signals_full = result.get("analyst_signals") or {}

    paths: list[str] = []
    for ticker in tickers:
        # Start with all non-per-ticker shared fields (macro, sector, brief, etc.)
        sub: dict = {
            k: v for k, v in result.items()
            if k not in _PER_TICKER_KEYS and k != "analyst_signals"
        }

        # Slice per-ticker dicts → only keep entries for this ticker
        for key in _PER_TICKER_KEYS:
            full = result.get(key) or {}
            sub[key] = {ticker: full[ticker]} if ticker in full else {}

        # Slice analyst_signals: {agent_key: {ticker: signal}} → keep only this ticker
        sub["analyst_signals"] = {
            agent_key: {ticker: sig_map[ticker]}
            for agent_key, sig_map in analyst_signals_full.items()
            if isinstance(sig_map, dict) and ticker in sig_map
        }

        paths.append(generate_pdf_report(sub))

    return paths


# ── Main entry point ───────────────────────────────────────────────────────────
def generate_pdf_report(result: dict, output_path: str | None = None,
                        open_after: bool = True) -> str:
    """
    Generate an untruncated PDF investment report from the advanced pipeline
    result dict.

    Args:
        result:      The dict returned by run_advanced_pipeline().
        output_path: Optional file path.  Defaults to
                     report_<TICKERS>_<YYYYMMDD_HHMM>.pdf in the cwd.
        open_after:  Open the file in the desktop viewer (CLI use). The web
                     export passes False: a server must never launch a viewer.

    Returns:
        Absolute path of the saved PDF.

    Side-effects:
        Prints a truncation-validation summary to stdout after saving.
    """
    styles = _build_styles()

    # ── Resolve output path ──────────────────────────────────────────────────
    if output_path is None:
        os.makedirs(_REPORTS_FOLDER, exist_ok=True)
        tickers    = list(result.get("decisions", {}).keys())
        ticker_str = "_".join(tickers) if tickers else "report"
        date_str   = datetime.now().strftime("%Y%m%d_%H%M")
        output_path = os.path.join(_REPORTS_FOLDER, f"report_{ticker_str}_{date_str}.pdf")
    output_path = os.path.abspath(output_path)

    # ── Page geometry ────────────────────────────────────────────────────────
    margin  = 16 * mm
    page_w = A4[0] - 2 * margin
    col1   = page_w * 0.26
    col2   = page_w * 0.74
    _top, _bot = 20 * mm, 18 * mm                  # room for running header/footer
    _body_h = A4[1] - _top - _bot
    # Page 1: title band, then the decision (wide, left) beside a narrow column
    # of market context (price chart, key financials, signals) on the right.
    _title_h = 20 * mm
    _gutter  = 5 * mm
    left_w   = page_w * 0.63
    side_w   = page_w - left_w - _gutter
    _np = dict(leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    _cover = PageTemplate(id="cover", frames=[
        Frame(margin, _bot + _body_h - _title_h, page_w, _title_h, id="title", **_np),
        Frame(margin + left_w + _gutter, _bot, side_w, _body_h - _title_h - 2 * mm, id="side", **_np),
        Frame(margin, _bot, left_w, _body_h - _title_h - 2 * mm, id="main", **_np),
    ])
    _body = PageTemplate(id="body", frames=[Frame(margin, _bot, page_w, _body_h, id="body", **_np)])
    doc = BaseDocTemplate(
        output_path, pagesize=A4,
        leftMargin=margin, rightMargin=margin, topMargin=_top, bottomMargin=_bot,
    )

    # ── Text collector for truncation validation ─────────────────────────────
    _all_text: list[str] = []

    def _collect(text: str) -> str:
        """Strip ANSI, record for validation, return clean string."""
        t = _strip(text)
        if t:
            _all_text.append(t)
        return t

    story: list = []

    # ── Unpack top-level result keys ─────────────────────────────────────────
    decisions       = result.get("decisions", {})
    macro           = result.get("macro_regime") or {}
    sector          = result.get("sector", "—")
    _ib_raw         = result.get("industry_brief", "") or ""
    # If the LLM failed to populate brief_text the specialist writes an error
    # sentinel.  In that case prefer deep_research (live result), then fall back
    # to deep_research_text stored in the SQLite archive for this run.
    if not _ib_raw or _ib_raw.startswith(_BRIEF_ERROR_PREFIX):
        _ib_raw = (
            result.get("deep_research", "")
            or _fetch_db_brief(list(decisions.keys()))
            or _ib_raw   # keep error sentinel only as last resort
        )
    industry_brief  = _ib_raw
    analyst_signals = result.get("analyst_signals", {})
    scenario        = result.get("scenario_analysis") or {}
    power_law       = result.get("power_law_analysis") or {}
    value_trap      = result.get("value_trap_analysis") or {}
    raw_financials   = result.get("raw_financials") or {}
    short_interest   = result.get("short_interest") or {}
    earnings_qual    = result.get("earnings_quality") or {}
    insider_activity = result.get("insider_activity") or {}
    news_sentiment   = result.get("news_sentiment") or {}
    analyst_revisions = result.get("analyst_revisions") or {}
    tickers          = list(decisions.keys())
    # P0-2 (owner, 2026-12-03): one numbered source registry per ticker, the web's numbering (attached on read, else
    # built now from this payload). The brief's markers and the SOURCES list at the end print these numbers.
    from src.utils.source_registry import sources_for as _sources_for, replace_brief_markers as _renumber_brief
    _src_regs = {t: _sources_for(result, t) for t in tickers}
    _src_primary = _src_regs.get(tickers[0]) if tickers else None
    run_date        = datetime.now().strftime("%d %B %Y  %H:%M")
    _single = len(tickers) == 1
    doc.addPageTemplates([_cover, _body] if _single else [_body])
    _set_price_currency(
        ((result.get("dcf_range") or {}).get(tickers[0]) or {}).get("reported_currency")
        if tickers else None)

    # ═══════════════════════════════════════════════════════════════════════════
    # SECTION 1 — INVESTMENT DECISION + SCENARIO ANALYSIS (page 1)
    # Decision first and widest; market context in a narrow right-hand column.
    # ═══════════════════════════════════════════════════════════════════════════
    _ph_pipeline = result.get("price_history", {})

    def _side_column(t: str, width: float) -> list:
        col: list = []
        _ph_raw = _ph_pipeline.get(t, [])
        _ph = [(p["date"], p["close"]) for p in _ph_raw] if _ph_raw else _fetch_price_history(t)
        _dt = decisions.get(t, {})
        # No single-target line on the chart of a range-published run (owner D3; A-share review 2026-12-15).
        _spark_pt = None if _range_publication(_dt) else _dt.get("price_target")
        if _ph:
            col += [Paragraph("12-month price", styles["RptLabel"]), Spacer(1, 2),
                    _PriceSparkline(_ph, _spark_pt, width), Spacer(1, 6)]
        try:
            from src.data.report_families import report_family_for as _rf
            _family = _rf(((result.get("dcf_range") or {}).get(t) or {}).get("profile"))
        except Exception:                                  # noqa: BLE001
            _family = None
        _dr_t = ((result.get("dcf_range") or {}).get(t) or {})
        _kf = _key_financials_table(raw_financials, styles, width, years=3, family=_family,
                                    currency=_dr_t.get("statement_currency") or _dr_t.get("source_currency"))
        if _kf:
            col += [Paragraph("Key financials", styles["RptLabel"]), Spacer(1, 2), _kf, Spacer(1, 6)]
        col += _intel_compact(short_interest.get(t) or {}, earnings_qual.get(t) or {},
                              insider_activity.get(t) or {}, news_sentiment.get(t) or {},
                              analyst_revisions.get(t) or {}, styles, width)
        return col

    _dash = "\u2014"
    _bar = "|"
    for _i, _t in enumerate(tickers):
        _dec   = decisions.get(_t, {})
        _scn   = scenario.get(_t, {})
        _dcf_t = (result.get("dcf_range") or {}).get(_t, {})
        _collect(_dec.get("rationale", _dec.get("reasoning", "")))
        _price = _scn.get("current_price")
        _tgt   = _dec.get("price_target") or _scn.get("12m_price_target")
        if ((_dcf_t.get("rating_state") or {}).get("state")) == "unrated":
            _tgt = None                                    # the decision box withholds it too
        _up    = ((_tgt - _price) / _price * 100
                  if isinstance(_tgt, (int, float)) and isinstance(_price, (int, float)) and _price else None)
        _up_s  = _pct_s(_up) if _up is not None else _dash
        _hz    = _HORIZON
        # A-share review 2026-12-15: a range-published run printed "12m target: RMB 96.01 | Upside -19.5%" above a
        # decision box saying no single target is published. The title follows the same publication test.
        _rng   = _range_publication(_dec)
        _tline = (f"12m target range: <b>{_money(_rng['low'])} – {_money(_rng['high'])}</b>  {_bar}  "
                  f"Price: <b>{_money(_price)}</b>  {_bar}  Horizon: <b>{_hz}</b>") if _rng else (
                  f"12m target: <b>{_money(_tgt)}</b>  {_bar}  Price: <b>{_money(_price)}</b>  {_bar}  "
                  f"Upside: <b>{_up_s}</b>  {_bar}  Horizon: <b>{_hz}</b>")
        _title = [
            Paragraph(f"{_company_label(_t, raw_financials)} ({_t})", styles["RptTitle"]),
            Paragraph(_tline, styles["RptPriceLine"]),
        ]
        _w = left_w if _single else page_w
        _disc_t = _disclosures_for(result, _t)
        _main = (_section_header("INVESTMENT DECISION", _w)
                 + _decision_block(_dec, _scn, _dcf_t, styles, _w)
                 + [Spacer(1, 6)]
                 + _section_header("SCENARIO ANALYSIS", _w)
                 + _scenario_block(_scn, _dcf_t, styles, _w, _dec)
                 + _methodology_and_street_block(_disc_t, styles)
                 + _target_split_block(_scn, styles)
                 + _risks_to_rating_block(_dec, styles, _w)
                 + _balance_sheet_risk_block(_risk_metrics_for_pdf(result, _t), styles, _w))
        if _single:
            story += _title + [FrameBreak()] + _side_column(_t, side_w) + [FrameBreak()]
            story += [NextPageTemplate("body")] + _main
        else:
            if _i > 0:
                story.append(PageBreak())
            story += _title + _main + [Spacer(1, 6)] + _side_column(_t, page_w)

    # ═══════════════════════════════════════════════════════════════════════════
    # SECTION 2 — INDUSTRY INTELLIGENCE BRIEF
    # ═══════════════════════════════════════════════════════════════════════════
    story.append(CondPageBreak(90 * mm))
    story.extend(_section_header("SECTION 2 — INDUSTRY INTELLIGENCE BRIEF", page_w))

    # Determine source tier for attribution (deep_research = live web; else LLM knowledge)
    _ib_src_raw = result.get("industry_brief", "") or ""
    _used_deep  = (not _ib_src_raw or _ib_src_raw.startswith(_BRIEF_ERROR_PREFIX))
    _ib_source  = (
        "Live web search + Financial Modeling Prep"
        if _used_deep else
        "Equitable Research industry analysis · Financial Modeling Prep · "
        "Sector KPI framework (internal)"
    )

    if industry_brief and _src_primary and industry_brief == (result.get("industry_brief") or ""):
        industry_brief = _renumber_brief(_unresolved_brief_markers(industry_brief, _src_primary), _src_primary)
    elif industry_brief:
        # the fallback text (deep research) numbers its notes its own way, not this report's SOURCES list
        industry_brief = _unresolved_brief_markers(industry_brief, None)
    if industry_brief:
        _render_md_block(industry_brief, story, styles, page_w, collector=_collect)
    else:
        story.append(Paragraph("Industry Intelligence Brief not available.", styles["RptBody"]))

    # ── Footnote block — collected here, printed on the report's LAST page (owner, 2026-10-03) ──
    _refs: list = []
    _fn_list: list[dict] = result.get("industry_footnotes", []) or []
    if not _fn_list:
        # Fall back to citation_registry verified entries
        _fn_list = [
            e for e in (result.get("citation_registry", []) or [])
            if e.get("verified") and e.get("source_name")
        ][:20]

    if _fn_list:
        _refs.append(Paragraph("Numbered as cited in the Industry Intelligence Brief.", styles["RptSource"]))
        _refs.append(Spacer(1, 2))

        fn_rows = []
        for _seq, fn in enumerate(sorted(_fn_list, key=lambda x: x.get("ref_id") or 9999), start=1):
            rid       = fn.get("ref_id") or _seq   # fallback to sequential position
            src_name  = _strip(fn.get("source_name", ""))
            src_type  = _strip(fn.get("source_type", ""))
            date      = _strip(fn.get("date", ""))
            speaker   = _strip(fn.get("speaker", ""))
            claim     = _strip(fn.get("claim", ""))[:80]
            quote_raw = _strip(fn.get("quote", ""))[:120]

            # Build label: [n]
            label = f"[{rid}]"

            # Build attribution line
            attribution_parts = [src_name]
            if date:
                attribution_parts.append(date)
            if speaker:
                attribution_parts.append(speaker)
            attribution = " · ".join(p for p in attribution_parts if p)
            if src_type and src_type not in ("knowledge_base", "web_search"):
                attribution = f"({src_type}) {attribution}"
            # Owner D1 (2026-12-01): only a figure matched to the company's filing is marked as such.
            if fn.get("verification") == "matched_filing":
                attribution = f"{attribution} · figure matches the filing"

            # Build body: claim + optional quote
            body_parts = [claim] if claim else []
            if quote_raw:
                body_parts.append(f'"{quote_raw}"')
            body = " — ".join(body_parts) if body_parts else attribution

            fn_rows.append([
                Paragraph(label, styles["RptLabel"]),
                Paragraph(f"{attribution}", styles["RptSource"]),
                Paragraph(body, styles["RptBody"]),
            ])

        if fn_rows:
            _fn_col_w = [page_w * 0.05, page_w * 0.38, page_w * 0.57]
            fn_tbl = Table(fn_rows, colWidths=_fn_col_w, hAlign="LEFT")
            fn_tbl.setStyle(TableStyle([
                ("FONTSIZE",      (0, 0), (-1, -1), 6.5),
                ("LEADING",       (0, 0), (-1, -1), 8),
                ("VALIGN",        (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING",    (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("LEFTPADDING",   (0, 0), (-1, -1), 2),
                ("RIGHTPADDING",  (0, 0), (-1, -1), 2),
                ("ROWBACKGROUNDS",(0, 0), (-1, -1), [colors.white, C_PALE]),
                ("LINEBELOW",     (0, 0), (-1, -1), 0.2, C_LGREY),
            ]))
            _refs.append(fn_tbl)
            _refs.append(Spacer(1, 4))

    # Source attribution — enterprise requirement
    story.append(HRFlowable(width="100%", thickness=0.4, color=C_LGREY, spaceAfter=2))
    story.append(Paragraph(
        f"Source: {_ib_source}",
        styles["RptSource"],
    ))
    story.append(Spacer(1, 8))

    # ═══════════════════════════════════════════════════════════════════════════
    # SECTION 3 — VALUATION AND RISK
    # ═══════════════════════════════════════════════════════════════════════════
    story.append(PageBreak())
    story.extend(_section_header("SECTION 3 — VALUATION AND RISK", page_w))

    for i, (ticker, decision) in enumerate(decisions.items()):
        _SRC_REG.set(_src_regs.get(ticker))
        if i > 0:
            story.append(PageBreak())
        if len(decisions) > 1:
            story.append(Paragraph(f"Ticker: {ticker}", styles["RptSubsection"]))
            story.append(_hr())
        scen = scenario.get(ticker, {})
        pl   = power_law.get(ticker, {})
        trap = value_trap.get(ticker, {})
        dcf_ticker = (result.get("dcf_range") or {}).get(ticker, {})

        # ── Valuation Analysis ──
        story.append(Paragraph("Valuation Analysis", styles["RptSubsection"]))
        story.extend(_section_2f(
            ticker   = ticker,
            dcf_data = dcf_ticker,
            decision = decision,
            scenario = scen,
            styles   = styles,
            page_w   = page_w,
        ))
        _fwd_rows = _forward_financial_model(dcf_ticker, styles, page_w)
        if _fwd_rows:
            story.append(Paragraph(
                "Forward Financial Estimates \u2014 DCF Base Case (Year 1\u20135)", styles["RptLabel"]))
            story.append(Spacer(1, 2))
            story.extend(_fwd_rows)
            story.append(Spacer(1, 4))
        _peer_rows = _peer_comparison_table(
            (result.get("peer_comparison") or {}).get(ticker, {}), ticker, styles, page_w)
        if _peer_rows:
            story.append(Paragraph("Industry Peer Comparison", styles["RptLabel"]))
            story.append(Spacer(1, 2))
            story.extend(_peer_rows)

        # ── Financial statements: their own page after the valuation model ──
        _fs_raw = result.get("financial_statements") or {}
        _fs_t = _fs_raw.get(ticker) if isinstance(_fs_raw, dict) and ticker in _fs_raw else _fs_raw
        _fs_page = _financial_statements_page(_fs_t, styles, page_w, dcf_ticker)
        if _fs_page:
            story.append(PageBreak())
            story.extend(_section_header("FINANCIAL STATEMENTS", page_w))
            story.extend(_fs_page)
            story.append(PageBreak())

        # ── Valuation Summary: intrinsic value to 12-month target ──
        story.append(Paragraph("Valuation Summary", styles["RptSubsection"]))
        story.extend(_valuation_summary(dcf_ticker, scen, styles, page_w))
        story.extend(_analyst_sotp_block_pdf(dcf_ticker, styles, page_w))
        story.extend(_analyst_sotp_block_pdf(dcf_ticker, styles, page_w, cross_check=True))   # owner, 2026-12-02
        story.extend(_guidance_estimates_block_pdf(dcf_ticker, styles, page_w))   # owner, 2026-10-03
        story.extend(_guidance_track_block_pdf(((result.get("guidance_track") or {}).get(ticker)), styles, page_w))   # P1-4
        story.append(Spacer(1, 8))

        # ── Risk Assessment (value-trap checks + risk flags) ──
        story.append(Paragraph("Risk Assessment", styles["RptSubsection"]))

        # Risk flags only: position sizing is the decision's (Section 4), not
        # the risk manager's earlier pre-decision size, which contradicted it.
        risk      = analyst_signals.get("advanced_risk_manager", {}).get(ticker, {})
        risk_rows = []
        # CFA review 2026-12: _kv_table escapes its cells, so these rows carry unescaped text (was printing "&gt;").
        for flag in (risk.get("level1_flags", []) + risk.get("sector_flags", [])) if risk else []:
            risk_rows.append(["Risk Flag", html.unescape(_collect(flag))])

        trap_verdict = str(trap.get("overall_verdict", "—") or "—")
        risk_rows.append(["Value Trap Verdict", trap_verdict])
        for check_key in _TRAP_CHECKS:
            check_data = trap.get(check_key, {})
            if isinstance(check_data, dict):
                status   = str(check_data.get("status", "—") or "—")
                evidence = html.unescape(_collect(check_data.get("evidence", "")))
                if status.upper() == "GREEN":
                    # CFA review 2026-12: a passed check needs its finding, not the working -- first sentence only.
                    evidence = re.split(r"(?<=[.])\s+(?=[A-Z])", evidence.strip(), maxsplit=1)[0]
                label    = check_key.replace("_", " ").title()
                risk_rows.append([label, f"{status} — {evidence}"])

        if risk_rows:
            story.append(_kv_table(risk_rows, col1, col2, styles))
        else:
            story.append(Paragraph("Risk data not available for this ticker.", styles["RptBody"]))
        story.append(Spacer(1, 8))

        # ── Power Law Analysis ──
        story.append(Paragraph("Power Law Analysis", styles["RptSubsection"]))

        pl_score  = pl.get("total_score", "—")
        pl_interp = _collect(pl.get("interpretation", ""))

        # Key conclusion shown ABOVE the table
        if pl_interp:
            story.append(Paragraph(pl_interp, styles["RptBody"]))
            story.append(Spacer(1, 4))

        # Dimension table: Dimension | Score | Justification
        _dim_labels = {
            "scale_economies": "Scale economies",
            "network_effects": "Network effects",
            "winner_take_most": "Winner-take-most",
            "switching_costs": "Switching costs",
            "data_ip_moat": "Data / IP moat",
        }
        pl_dim_rows = [[
            Paragraph(_wh("Dimension"),     styles["RptLabel"]),
            Paragraph(_wh("Score"),         styles["RptLabel"]),
            Paragraph(_wh("Justification"), styles["RptLabel"]),
        ]]
        _dim_vals = [pl.get(k) for k in _dim_labels if isinstance(pl.get(k), (int, float))]
        _dim_scale = 10 if any(v > 2 for v in _dim_vals) else 2
        for dim_key, dim_label in _dim_labels.items():
            score_val = pl.get(dim_key, "?")
            # Use agent-provided interpretation if available in the pl dict, else fallback
            justif = _strip(str(pl.get(f"{dim_key}_note", "") or "\u2014"))
            pl_dim_rows.append([
                Paragraph(dim_label,             styles["RptBody"]),
                Paragraph(f"{score_val} / {_dim_scale}", styles["RptValue"]),
                Paragraph(justif,                styles["RptBody"]),
            ])
        pl_dim_rows.append([
            Paragraph("<b>Total Score</b>",      styles["RptLabel"]),
            Paragraph(f"<b>{pl_score} / 10</b>", styles["RptLabel"]),
            Paragraph("",                        styles["RptBody"]),
        ])

        pl_tbl = Table(
            pl_dim_rows,
            colWidths=[page_w * 0.22, page_w * 0.10, page_w * 0.68],
            hAlign="LEFT",
        )
        pl_tbl.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, 0), C_PALE),
            ("TEXTCOLOR",     (0, 0), (-1, 0), C_NAVY),
            ("FONTSIZE",      (0, 0), (-1, -1), 7.5),
            ("VALIGN",        (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING",    (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING",   (0, 0), (-1, -1), 4),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
            ("ROWBACKGROUNDS",(0, 1), (-1, -2), [colors.white, C_PALE]),
            ("BACKGROUND",    (0, -1), (-1, -1), C_PALE),
            ("LINEBELOW",     (0, 0), (-1, -1), 0.25, C_LGREY),
            ("ALIGN",         (1, 0), (1, -1), "CENTER"),
        ]))
        story.append(pl_tbl)
        story.append(Spacer(1, 6))


    # ═══════════════════════════════════════════════════════════════════════════
    # SECTION 4 — DECISION
    # ═══════════════════════════════════════════════════════════════════════════
    story.extend(_section_header("SECTION 4 \u2014 DECISION", page_w))
    for ticker, decision in decisions.items():
        if len(decisions) > 1:
            story.append(Paragraph(f"Ticker: {ticker}", styles["RptSubsection"]))
        _d5 = _disclosures_for(result, ticker)
        story.extend(_decision_section(decision, scenario.get(ticker, {}),
                                       (result.get("dcf_range") or {}).get(ticker, {}),
                                       styles, page_w,
                                       standing_in_disclosures=bool(_d5.get("rating_definition")
                                                                    and _d5.get("regulatory_mapping"))))
        story.append(Spacer(1, 6))

    # Owner, 2026-11-25 (CFA audit): data limitations and the standing disclosures.
    story.extend(_section_header("SECTION 5 \u2014 DATA LIMITATIONS AND DISCLOSURES", page_w))
    for ticker in decisions:
        story.extend(_disclosures_section(ticker, _disclosures_for(result, ticker), styles, page_w,
                                          len(decisions) > 1))

    # ── Build PDF with running headers + page numbers (item E) ───────────────
    # Header text is captured in closure; _NumberedCanvas draws on every page.
    _hdr_left  = f"{', '.join(tickers)} — {_strip(sector)}"
    _hdr_right = f"Equitable Research  |  {run_date}"
    _W, _H     = A4
    _footer_txt = "For research purposes only. Not investment advice."

    class _NumberedCanvas(_rl_canvas.Canvas):
        """Two-pass canvas: draws running header + Page N of M on every page."""
        def __init__(self, *args, **kwargs):
            _rl_canvas.Canvas.__init__(self, *args, **kwargs)
            self._saved_page_states: list = []

        def showPage(self):                             # called at each page break
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):                                  # called once at the end
            total = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_hf(total)
                _rl_canvas.Canvas.showPage(self)
            _rl_canvas.Canvas.save(self)

        def _draw_hf(self, total: int) -> None:
            pn = self._pageNumber
            self.saveState()

            # ── Header ──────────────────────────────────────────────────────
            hy = _H - 9 * mm
            self.setFont("Helvetica", 6.5)
            self.setFillColor(colors.HexColor("#0a2342"))
            self.drawString(margin, hy, _hdr_left)
            self.drawRightString(_W - margin, hy, _hdr_right)
            # thin rule under header
            self.setStrokeColor(colors.HexColor("#c8d8e8"))
            self.setLineWidth(0.4)
            self.line(margin, hy - 1.5 * mm, _W - margin, hy - 1.5 * mm)

            # ── Footer ──────────────────────────────────────────────────────
            fy = 6 * mm
            self.setFont("Helvetica", 6.5)
            self.setFillColor(colors.HexColor("#888888"))
            # Line 1 (top): disclaimer + page number
            self.drawString(margin, fy + 8, _footer_txt)
            self.drawRightString(_W - margin, fy + 8, f"Page {pn} of {total}")
            # The per-page "Sources: ..." attribution line was removed (owner, 2026-12-05); sources are listed on the
            # References page.

            self.restoreState()

    # ── References: their own last page (owner, 2026-10-03) ──────────────────
    _SRC_REG.set(None)
    _src_story = _sources_section(_src_regs, styles, page_w)
    _notes_story = _model_notes_appendix(result, list(decisions) or list(result.get("dcf_range") or {}), styles, page_w)
    if _src_story:
        # The brief was renumbered to the registry, so its old [n] references table would disagree: SOURCES replaces it.
        story.append(PageBreak())
        story.extend(_section_header("SOURCES", page_w))
        story.extend(_src_story)
    elif _refs:
        story.append(PageBreak())
        story.extend(_section_header("REFERENCES", page_w))
        story.extend(_refs)
    if _notes_story:
        story.append(PageBreak())
        story.extend(_notes_story)

    doc.build(story, canvasmaker=_NumberedCanvas)

    # ── Truncation validation ─────────────────────────────────────────────────
    _validate_no_truncation(_all_text, output_path)

    # ── Auto-open ─────────────────────────────────────────────────────────────
    if open_after:
        _open_pdf(output_path)

    return output_path


def _open_pdf(path: str) -> None:
    """Open the PDF in the system default viewer (non-blocking, fully detached)."""
    try:
        abs_path = os.path.abspath(path)
        if sys.platform == "win32":
            # DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP fully isolates the
            # viewer — any viewer-side DLL crash (0xc06d007e) is suppressed
            # and does not surface as a Windows error dialog.
            subprocess.Popen(
                ["cmd", "/c", "start", "/b", "", abs_path],
                creationflags=(
                    subprocess.DETACHED_PROCESS
                    | subprocess.CREATE_NEW_PROCESS_GROUP
                ),
                close_fds=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif sys.platform == "darwin":
            subprocess.Popen(["open", abs_path])
        else:
            subprocess.Popen(["xdg-open", abs_path])
    except Exception as exc:
        print(f"  Note: could not auto-open PDF ({exc})")


# ── Validation ─────────────────────────────────────────────────────────────────
def _validate_no_truncation(texts: list[str], pdf_path: str) -> None:
    """
    Scan every collected text string for truncation indicators:
      • Trailing '...'         — canonical ellipsis cut-off
      • Ends mid-word          — last char alpha + no terminal punctuation
                                 in the trailing 10 chars (heuristic)

    Prints a PASS / WARNING summary to stdout.
    """
    def _safe(s: str) -> str:
        return s.encode("ascii", errors="replace").decode("ascii")

    issues: list[str] = []
    for i, text in enumerate(texts):
        t = text.rstrip()
        if not t:
            continue
        # 1. Trailing ellipsis
        if t.endswith("..."):
            issues.append(f"  [field {i}] trailing '...' tail: {_safe(t[-80:])!r}")
        # 2. Probable broken sentence: text is long (>150 chars, clearly a paragraph
        #    not a short label/bullet), ends with an alpha char, and has no terminal
        #    punctuation in the last 15 characters.  Short phrases like risk bullets
        #    ("Mean reversion in multiples") are intentionally period-free.
        elif len(t) > 150 and t[-1].isalpha():
            tail = t[-15:]
            if not any(c in tail for c in ".!?):\"'"):
                issues.append(f"  [field {i}] possible break-off tail: {_safe(t[-80:])!r}")

    border = "-" * 62
    print(f"\n{border}")
    print(f"  PDF Truncation Validation")
    print(f"  Report : {pdf_path}")
    print(f"  Fields : {len(texts)} text segments checked")
    if issues:
        print(f"  STATUS : WARNING - {len(issues)} potential truncation(s):")
        for iss in issues:
            print(iss)
    else:
        print("  STATUS : PASS - no '...' or broken sentences detected")
    print(f"{border}\n")
