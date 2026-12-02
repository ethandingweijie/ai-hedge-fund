"""Owner, 2026-12-02 (Mitsui 8031.T run): "sector data could not be extracted" was shown for an extractor that had no
framework to ask and for guidance that the filed forecast had in fact supplied."""
from src.agents.industry.sector_prompts import needs_extractor
from src.data.sector_kpi_framework import SECTOR_KPI_FRAMEWORK
from src.utils.report_disclosures import data_limitations

TH = "Trading House (Sogo Shosha)"


def test_trading_house_has_a_kpi_framework_and_runs_it():
    assert TH in SECTOR_KPI_FRAMEWORK and any(k["mandatory"] for k in SECTOR_KPI_FRAMEWORK[TH]["kpis"])
    assert needs_extractor("framework_metrics", "Industrials", TH)
    assert not needs_extractor("framework_metrics", "Industrials", "No Such Profile")


def test_insurance_metrics_only_for_insurers():
    assert not needs_extractor("insurance_metrics", "Industrials", TH)
    assert needs_extractor("insurance_metrics", "Financials", "Insurance (P&C)")
    assert needs_extractor("insurance_metrics", "Insurance", "")


def _data(profile, applied):
    return {"dcf_range": {"8031.T": {"profile": profile, "guidance_estimates": {"applied": applied}}},
            "extractor_failures": {"8031.T": [
                {"extractor": "framework_metrics", "stage": "empty"},
                {"extractor": "guidance_estimates", "stage": "empty"}]}}


def test_no_false_sector_data_limitation_when_filed_guidance_applied_or_no_framework():
    lim = " ".join(data_limitations(_data("No Such Profile", True), "8031.T"))
    assert "guidance estimates" not in lim and "framework metrics" not in lim


def test_a_real_failure_is_still_disclosed():
    lim = " ".join(data_limitations(_data(TH, False), "8031.T"))
    assert "Sector data (guidance estimates)" in lim and "Sector data (framework metrics)" in lim
