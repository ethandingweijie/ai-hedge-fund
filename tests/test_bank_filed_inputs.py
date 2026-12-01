"""A bank's filed total income, loan book and tax rate (owner, 2026-12-02: HSBC, option B)."""
from __future__ import annotations

import pytest

from src.agents.analysis import bank_model as bm
from src.filings import bank_income as bi


def _row(val, end="2025-12-31", start="2025-01-01", form="20-F", accn="0001089113-26-000010", filed="2026-02-26"):
    r = {"val": val, "end": end, "form": form, "fp": "FY", "accn": accn, "filed": filed}
    if start:
        r["start"] = start
    return r


DOC = {"facts": {"ifrs-full": {
    "RevenueAndOperatingIncome": {"units": {"USD": [_row(65.854e9, "2024-12-31", "2024-01-01"), _row(68.274e9)]}},
    "LoansAndAdvancesToCustomers": {"units": {"USD": [_row(988.4e9, start=None), _row(930.66e9, "2024-12-31", None)]}},
    "Assets": {"units": {"USD": [_row(3233.03e9, start=None)]}},
    "IncomeTaxExpenseContinuingOperations": {"units": {"USD": [_row(6.78e9)]}},
    "ProfitLossBeforeTax": {"units": {"USD": [_row(29.91e9)]}},
}}}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.delenv("BANK_FILED_TOTAL_INCOME", raising=False)


def test_total_income_for_the_same_fiscal_year_only():
    hit = bi.filed_total_income("00005.HK", "2025-12-31", fetch_json=lambda u: DOC, cik="1089113")
    assert hit["value"] == 68.274e9 and hit["unit"] == "USD" and hit["concept"] == "ifrs-full:RevenueAndOperatingIncome"
    assert bi.filed_total_income("00005.HK", "2024-12-31", fetch_json=lambda u: DOC, cik="1089113")["value"] == 65.854e9
    assert bi.filed_total_income("00005.HK", "2026-12-31", fetch_json=lambda u: DOC, cik="1089113") is None


def test_loan_share_and_tax_rate_come_from_the_same_filing():
    f = bi.filed_bank_inputs("00005.HK", "2025-12-31", fetch_json=lambda u: DOC, cik="1089113")
    assert round(f["loan_share_of_assets"]["value"], 4) == round(988.4 / 3233.03, 4)
    assert round(f["tax_rate"]["value"], 4) == round(6.78 / 29.91, 4)
    assert "20-F" in f["tax_rate"]["source"] and "customer loans" in f["loan_share_of_assets"]["source"]
    assert bi.filed_bank_inputs("00005.HK", "2023-12-31", fetch_json=lambda u: DOC, cik="1089113") == {}


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("BANK_FILED_TOTAL_INCOME", "off")
    assert bi.filed_total_income("00005.HK", "2025-12-31", fetch_json=lambda u: DOC, cik="1") is None
    assert bi.filed_bank_inputs("00005.HK", "2025-12-31", fetch_json=lambda u: DOC, cik="1") == {}


def test_hsbc_listing_routes_to_its_sec_filer(monkeypatch):
    seen = {}
    monkeypatch.setattr("src.filings.sec_facts.resolve_cik", lambda t: seen.setdefault("t", t) and "1089113")
    assert bi.filed_total_income("5.HK", "2025-12-31", fetch_json=lambda u: DOC)["value"] == 68.274e9
    assert seen["t"] == "HSBC"


def _opening():
    return {"equity": 190e9, "tangible_equity": 170e9, "total_assets": 3233e9, "net_income": 22.9e9, "total_income": 68.27e9,
            "shares": 17.2e9, "pretax": 27.6e9, "tax": -6.93e9, "fy_label": "2025", "ticker": "00005.HK"}


def test_bank_model_takes_the_filing_first_and_the_default_without_it():
    filed = bi.filed_bank_inputs("00005.HK", "2025-12-31", fetch_json=lambda u: DOC, cik="1089113")
    a = bm.bank_assumptions(_opening(), {}, {}, filed=filed)
    assert round(a["loan_share_of_assets"]["value"], 3) == 0.306 and a["loan_share_of_assets"]["source"].startswith("filing")
    assert round(a["tax_rate"]["value"], 3) == 0.227 and a["tax_rate"]["source"].startswith("filing")
    b = bm.bank_assumptions(_opening(), {}, {})
    assert b["loan_share_of_assets"]["value"] == 0.55 and "PROPOSED" in b["loan_share_of_assets"]["source"]
    assert round(b["tax_rate"]["value"], 3) == round(6.93 / 27.6, 3) and b["tax_rate"]["source"].startswith("line items")


def test_an_implausible_filed_loan_share_falls_back_to_the_default():
    a = bm.bank_assumptions(_opening(), {}, {}, filed={"loan_share_of_assets": {"value": 0.99, "source": "filing"}})
    assert a["loan_share_of_assets"]["value"] == 0.55


def test_golden_replay_pins_the_switch_off():
    from src.memory import golden_capture
    assert golden_capture.PINNED_ENV["BANK_FILED_TOTAL_INCOME"] == "off"
