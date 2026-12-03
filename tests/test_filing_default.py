"""The filing is the default (owner, 2026-12-04).

With RECONCILE_OVERRIDE on (the default):
  * revenue / net income / equity above tolerance and up to 25% take the filed figure (LKNCY: 2.72%);
  * a larger gap keeps the provider's figure as `concept_suspect` -- the filed line is most likely another
    measure (FUTU: 116%) -- and is not a reader-facing limitation;
  * an unexplained share gap up to 15% takes the filed cover-page count; a whole-number split ratio keeps the
    provider's count (SNDK: 8.00x, a split after the cover date); any other gap past 15% still withholds;
  * an explained share gap passes;
  * an overridden figure is not a data limitation.
"""
from __future__ import annotations

import pytest

FILED_SHARES = 142_300_000
ROW = {"period": "2025-12-31", "revenue": 47_945.2e6, "net_income": 3_502.3e6, "shareholders_equity": 17_150.3e6}


@pytest.fixture(autouse=True)
def _default_env(monkeypatch):
    monkeypatch.delenv("RECONCILE_OVERRIDE", raising=False)


def _filed(revenue=49_288.1e6, net_income=3_600.4e6, equity=15_624.7e6, shares=FILED_SHARES, classes=1):
    return {"source": "sec_companyfacts", "doc_id": "acc", "form": "10-K", "currency": "USD", "filed": "2026-02-01",
            "url": "u", "facts": {
                "revenue": [{"value": revenue, "period_end": "2025-12-31", "months": 12}],
                "net_income": [{"value": net_income, "period_end": "2025-12-31", "months": 12}],
                "equity": [{"value": equity, "period_end": "2025-12-31", "months": None}]},
            "shares": {"outstanding": shares, "as_of": "2026-01-20", "classes": classes}}


def test_default_is_on():
    from src.filings.reconcile import override_enabled
    assert override_enabled() is True


def test_small_money_gaps_take_the_filed_figure():
    from src.filings.reconcile import reconcile
    r = reconcile(ROW, _filed(), ticker="LKNCY", reported_currency="USD", shares=FILED_SHARES,
                  shares_source="quote_current_basic")
    assert r["overrides"] == {"revenue": 49_288.1e6, "net_income": 3_600.4e6, "equity": 15_624.7e6}
    assert {k: r["fields"][k]["status"] for k in ("revenue", "net_income", "equity")} == {
        "revenue": "override", "net_income": "override", "equity": "override"}
    assert r["withhold"] is None


def test_a_gap_too_wide_to_be_the_same_measure_keeps_the_provider_figure():
    from src.filings.reconcile import reconcile
    row = {**ROW, "revenue": 22_808.0e6}
    r = reconcile(row, _filed(revenue=10_572.7e6), ticker="FUTU", reported_currency="USD", shares=FILED_SHARES,
                  shares_source="quote_current_basic")
    assert "revenue" not in r["overrides"]
    assert r["fields"]["revenue"]["status"] == "concept_suspect"
    assert "different item" in r["fields"]["revenue"]["note"]


def test_a_small_unexplained_share_gap_takes_the_filed_count():
    from src.filings.reconcile import reconcile
    r = reconcile(ROW, _filed(), ticker="X", reported_currency="USD", shares=FILED_SHARES * 1.08,
                  shares_source="line_items")
    assert r["withhold"] is None and r["overrides"]["shares"] == FILED_SHARES
    assert r["fields"]["shares"]["status"] == "override"


def test_a_split_ratio_keeps_the_provider_count():
    """SNDK: 1,138.3m vs 142.3m filed is 8.00x -- a split after the cover date. The quote and the street are on
    the provider's basis; the filed count put IV at $1,496 against a $289 consensus."""
    from src.filings.reconcile import reconcile, split_ratio
    assert split_ratio(1_138.3e6, FILED_SHARES) == "8:1" and split_ratio(FILED_SHARES, 1_138.3e6) == "1:8"
    assert split_ratio(1.3, 1.0) is None
    r = reconcile(ROW, _filed(), ticker="SNDK", reported_currency="USD", shares=1_138.3e6,
                  shares_source="line_items")
    assert r["withhold"] is None and "shares" not in r["overrides"]
    assert r["fields"]["shares"]["status"] == "explained" and "8:1" in r["fields"]["shares"]["note"]


def test_an_unexplained_large_share_gap_still_withholds():
    from src.filings.reconcile import reconcile
    r = reconcile(ROW, _filed(), ticker="X", reported_currency="USD", shares=FILED_SHARES * 1.37,
                  shares_source="line_items")
    assert r["withhold"] is not None and "shares" not in r["overrides"]


def test_an_explained_share_gap_passes():
    from src.filings.reconcile import reconcile
    r = reconcile(ROW, _filed(), ticker="X", reported_currency="USD", shares=FILED_SHARES * 1.2,
                  shares_source="common_plus_preferred")
    assert r["fields"]["shares"]["status"] == "explained" and "shares" not in r["overrides"]


def test_off_restores_d3(monkeypatch):
    from src.filings.reconcile import reconcile
    monkeypatch.setenv("RECONCILE_OVERRIDE", "off")
    r = reconcile(ROW, _filed(), ticker="X", reported_currency="USD", shares=FILED_SHARES * 1.37,
                  shares_source="line_items")
    assert r["withhold"] is not None and r["overrides"] == {}


def test_corrected_and_suspect_figures_are_not_reader_limitations():
    from src.data.input_reconciliation import check_filed_figures
    from src.filings.reconcile import reconcile
    row = {**ROW, "revenue": 22_808.0e6}
    r = reconcile(row, _filed(revenue=10_572.7e6), ticker="FUTU", reported_currency="USD",
                  shares=FILED_SHARES * 1.08, shares_source="line_items")
    by = {c["field"]: c["status"] for c in check_filed_figures(r)}
    assert by["revenue"] == "not_run"          # concept_suspect: the check's own mapping problem
    assert by["net_income"] == "warn" and by["shares"] == "warn"   # corrected, disclosed in the sources
    assert "fail" not in by.values()
