"""
src/research_ideas/sw46/roic.py
================================
Fully adjusted ROIC, Cassandra Unchained / Scion definition (2026-12-03):

  numerator   = OE - interest_income - capital_lease_payments - other_expense
  denominator = total_capital - LT_operating_leases - net_cash + other_capital

  total_capital = total_debt + shareholders_equity
  other_expense = forensic amortisation + forensic depreciation
                  + normalised tax + cyclical adjustment + others
  net_cash      = cash & equivalents + ST investments + LT marketable securities
                  (subtracted: only what is FREELY DEPLOYABLE for shareholders)
  other_capital = purchase obligations / non-cancellable commitments
                  + customer float + restricted cash + loans held for settlement
                  + crypto investments (added: productive capital)

Key rule: subtract from capital only what is freely deployable for
shareholders; restricted, regulated and operationally-tied cash belongs in the
capital base. Implemented per capital profile (universe JSON):

  standard  subtract cash + ST investments + LT marketable securities
  float     same, plus the customer float / loans held for settlement are
            added to other capital (payments, payroll, marketplaces)
  bank      cash is regulated / operating (reserves, client funds): nothing
            is subtracted; capital = shareholders' equity (deposits and
            wholesale funding are the operating liabilities of a bank, not
            capital). Our assumption — the published material does not say
            how banks are treated.
  insurer   cash and investments sit in regulated subsidiaries (statutory
            capital): nothing is subtracted.

ROIC is the base for long-term growth in IV15 (growth is capped at ROIC).
"""
from __future__ import annotations

from typing import Optional

from src.research_ideas.sw46.data_fetch import TickerBundle, YearlyStatement
from src.research_ideas.sw46.schemas import ROICResult, TragicAlgebraResult
from src.research_ideas.sw46.universe import (
    get_ticker_metadata,
    load_other_expense_inputs,
    load_purchase_obligations,
)


_FLOAT_ONLY_ITEMS = ("customer_float", "loans_held_for_settlement")
_ALWAYS_ITEMS = ("purchase_obligations", "restricted_cash", "crypto_assets")


def _latest_with_value(years: list[YearlyStatement], attr: str) -> Optional[float]:
    for y in reversed(years):
        v = getattr(y, attr, None)
        if v is not None:
            return v
    return None


def other_expense_items(bundle: TickerBundle, tax_rate: float) -> dict[str, float]:
    """After-tax 'other expense' adjustments (positive = reduces earnings).

    normalised_tax  : pre-tax income x normalised rate - reported tax (latest FY,
                      only when pre-tax income is positive)
    forensic_depreciation : sourced construction-in-progress / life, after tax
    Forensic amortisation and the cyclical adjustment are not modelled
    (no sourced inputs) — they appear as 0.0 so the gap is visible."""
    items: dict[str, float] = {
        "normalised_tax": 0.0,
        "forensic_depreciation": 0.0,
        "forensic_amortisation": 0.0,
        "cyclical_adjustment": 0.0,
    }
    if bundle.years:
        latest = bundle.years[-1]
        pbt, tax = latest.pretax_income, latest.income_tax_expense
        if pbt is not None and tax is not None and pbt > 0:
            items["normalised_tax"] = pbt * tax_rate - tax
    src = load_other_expense_inputs().get(bundle.ticker) or {}
    cip, life = src.get("construction_in_progress"), src.get("life_years")
    if cip and life:
        items["forensic_depreciation"] = float(cip) / float(life) * (1.0 - tax_rate) * (bundle.fx_rate_applied or 1.0)
    return items


def compute_roic(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
) -> ROICResult:
    if not bundle.years:
        return ROICResult()

    md = get_ticker_metadata(bundle.ticker)
    profile = md.get("capital_profile", "standard")
    tax_rate = float(md.get("tax_rate_normalized", 0.21))
    latest = bundle.years[-1]

    interest_income = latest.interest_income
    capital_lease_payments = latest.capital_lease_payments
    oe_items = other_expense_items(bundle, tax_rate)
    other_expense = sum(oe_items.values())

    owner_earnings = ta.latest_owner_earnings
    if owner_earnings is None:
        owner_earnings = ta.avg_owner_earnings

    numerator: Optional[float] = None
    if owner_earnings is not None:
        numerator = owner_earnings
        if interest_income is not None and profile not in ("bank", "insurer"):
            # Interest on the cash we subtract from capital is stripped; for
            # banks/insurers interest income IS the operating revenue.
            numerator -= interest_income
        if capital_lease_payments is not None:
            numerator -= capital_lease_payments
        numerator -= other_expense

    total_debt = latest.total_debt or 0.0
    equity = latest.shareholders_equity or 0.0
    lt_op_leases = latest.long_term_operating_leases or 0.0

    cap_items = dict(bundle.capital_items or {})
    concepts = dict(bundle.capital_items_concepts or {})

    net_cash_items: dict[str, float] = {}
    if profile in ("bank", "insurer"):
        total_capital = equity if profile == "bank" else total_debt + equity
        if profile == "bank":
            lt_op_leases = 0.0
        cash_rule = (
            "bank: cash is regulated/operating, nothing subtracted; capital = equity"
            if profile == "bank" else
            "insurer: cash sits in regulated subsidiaries, nothing subtracted"
        )
    else:
        total_capital = total_debt + equity
        lt_mkt = cap_items.get("lt_marketable_securities")
        lt_src = concepts.get("lt_marketable_securities")
        if lt_mkt is None:
            # FMP longTermInvestments is broader (can hold strategic stakes);
            # used only when no marketable-securities tag is filed.
            lt_mkt = latest.long_term_investments or 0.0
            lt_src = "fmp:longTermInvestments (proxy)"
        net_cash_items = {
            "cash_and_equivalents": latest.cash_and_equivalents or 0.0,
            "short_term_investments": latest.short_term_investments or 0.0,
            "lt_marketable_securities": lt_mkt or 0.0,
        }
        concepts["lt_marketable_securities"] = lt_src
        cash_rule = "freely deployable: cash + ST investments + LT marketable securities"
    net_cash = sum(net_cash_items.values())

    other_items: dict[str, float] = {}
    sources: dict[str, Optional[str]] = {}
    for item in _ALWAYS_ITEMS + (_FLOAT_ONLY_ITEMS if profile == "float" else ()):
        val = cap_items.get(item)
        src = concepts.get(item)
        if item == "purchase_obligations" and val is None:
            manual = load_purchase_obligations().get(bundle.ticker)
            if manual:
                val, src = manual * (bundle.fx_rate_applied or 1.0), "manual:sw46_purchase_obligations.json"
        other_items[item] = float(val or 0.0)
        sources[item] = src
    if profile == "bank":
        # Restricted/segregated cash of a bank is already inside its
        # equity-funded balance sheet; adding it would double count.
        other_items = {k: 0.0 for k in other_items}
    other_capital = sum(other_items.values())
    sources["lt_marketable_securities"] = concepts.get("lt_marketable_securities")

    denominator: Optional[float] = total_capital - lt_op_leases - net_cash + other_capital

    roic: Optional[float] = None
    if numerator is not None and denominator and denominator > 0:
        roic = numerator / denominator

    return ROICResult(
        owner_earnings=owner_earnings,
        interest_income=interest_income,
        capital_lease_payments=capital_lease_payments,
        other_expense_adjustments=other_expense,
        other_expense_items=oe_items,
        numerator=numerator,
        total_capital=total_capital,
        lt_operating_leases=lt_op_leases,
        net_cash=net_cash,
        net_cash_items=net_cash_items,
        capital_profile=profile,
        cash_rule=cash_rule,
        purchase_obligations=other_items.get("purchase_obligations", 0.0),
        other_capital=other_capital,
        other_capital_items=other_items,
        other_capital_sources=sources,
        denominator=denominator,
        roic=roic,
    )
