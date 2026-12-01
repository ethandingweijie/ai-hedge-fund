"""Prod 2026-12-01 (Kioxia run): qwen3.8-flash answers the macro regime FLAT, without the "regime" wrapper. All 3
attempts failed to parse and the classifier fell back to the default regime (risk-on / neutral) while the model had
said risk-off / tightening. MacroRegimeOutput now nests the flat shape."""
import json

from langchain_core.output_parsers import PydanticOutputParser

from src.data.models import MacroRegimeOutput

FLAT = {"risk_appetite": "risk-off", "rate_direction": "tightening", "dollar_trend": "neutral",
        "volatility_regime": "medium", "recession_risk": "low",
        "agent_weights": {"macro_analyst": 1.5, "sentiment_tracker": 1.8}, "position_size_cap": 0.8,
        "regime_notes": "Tight policy."}


def test_flat_qwen_answer_validates_with_the_models_own_regime():
    out = MacroRegimeOutput.model_validate(FLAT)
    assert out.regime.risk_appetite == "risk-off" and out.regime.rate_direction == "tightening"
    assert out.agent_weights["macro_analyst"] == 1.5 and out.position_size_cap == 0.8
    assert out.regime.regime_notes == "Tight policy."


def test_the_json_mode_parser_accepts_the_flat_answer():
    out = PydanticOutputParser(pydantic_object=MacroRegimeOutput).parse(json.dumps(FLAT))
    assert out.regime.risk_appetite == "risk-off"


def test_the_nested_shape_is_unchanged():
    nested = {"regime": {k: FLAT[k] for k in ("risk_appetite", "rate_direction", "dollar_trend",
                                              "volatility_regime", "recession_risk")} | {"regime_notes": "n"},
              "agent_weights": {}, "position_size_cap": 1.0, "regime_notes": "n"}
    assert MacroRegimeOutput.model_validate(nested).regime.rate_direction == "tightening"
