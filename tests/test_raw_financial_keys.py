"""2026-12-02 (Kioxia 285A.T): verbose period labels from the router's LLM echo must not block the FMP merge."""
from src.agents.analysis import three_statement as ts
from src.agents.industry.data_router import normalise_raw_financial_keys


def test_verbose_labels_collapse_to_fy_keys_and_keep_non_period_entries():
    raw = {"FY2026 (Est. Period ending 2026-03-31)": {"revenue": 2.3e12, "total_assets": 3.69e12},
           "FY2025 (Period ending 2025-03-31)": {"revenue": 1.7e12}, "currency": "JPY"}
    out = normalise_raw_financial_keys(raw)
    assert set(out) == {"FY2026", "FY2025", "currency"} and out["currency"] == "JPY"
    assert out["FY2026"]["total_assets"] == 3.69e12


def test_canonical_keys_are_returned_unchanged():
    raw = {"FY2026": {"revenue": 1.0}, "currency": "USD"}
    assert normalise_raw_financial_keys(raw) is raw


def test_after_normalising_the_overlay_merge_gives_the_opening_its_equity():
    raw = normalise_raw_financial_keys({"FY2026 (Est. Period ending 2026-03-31)": {
        "revenue": 2337628e6, "net_income": 554490e6, "total_assets": 3690071e6, "total_liabilities": 2290992e6}})
    overlay = {"FY2026": {"shareholders_equity": 1399079e6, "cash_and_equivalents": 470707e6}}   # data router's merge
    for fy, row in raw.items():
        for f, v in (overlay.get(fy) or {}).items():
            row.setdefault(f, v)
    op = ts.opening_from_raw(raw)
    assert op["equity"] == 1399079e6 and abs(op["balance_gap_as_filed"]) < 1.0
