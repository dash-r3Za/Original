# narrative_consistency.py (v1.0.0 — F.4a)
"""
Narrative Consistency Validator — F.4a.

Detects internal inconsistencies between numeric decision dimensions
(score, risk, recommendation) and produces an anomaly list.

This module does NOT mutate any decision. It only reports anomalies.
Wiring into the pipeline happens in app60 (F.4b).

Rules (F.4a — initial 2 rules):
    R1: score >= 70 but recommendation in (sell, reduce)
    R2: risk_level == critical but recommendation in (strong_buy, buy)

Each anomaly dict contains: rule, detail, severity, fields.
"""
import logging
from typing import Any, Dict, List

MODULE_VERSION = "v1.0.0"

logger = logging.getLogger(__name__)


_RULE_SCORE_HIGH_SELL = {
    "rule": "score_high_recommendation_sell",
    "detail": "score is high (>=70) but recommendation is sell/reduce",
    "severity": "moderate",
}

_RULE_CRITICAL_RISK_BULLISH = {
    "rule": "critical_risk_bullish_recommendation",
    "detail": "risk_level is critical but recommendation is strong_buy/buy",
    "severity": "major",
}


# MERGED (MERGE_B, 2026-10-27): canonical at utils._safe_float
from utils import _safe_float  # noqa: F401,F811


class NarrativeConsistencyValidator:
    """F.4a: detect internal inconsistencies in a result dict."""

    SCORE_HIGH_THRESHOLD = 70.0

    def __init__(self, threshold_manager=None):
        self.tm = threshold_manager  # reserved for future thresholds

    def validate(self, result_dict: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(result_dict, dict):
            return {"status": "invalid_input", "anomalies": [], "count": 0}

        fd = result_dict.get("final_decision") or {}
        ds = result_dict.get("decision_state") or {}
        rp = result_dict.get("risk_payload") or {}

        score = _safe_float(
            fd.get("final_score_canonical")
            or fd.get("final_score")
            or ds.get("final_score")
        )

        rec = (
            fd.get("canonical_recommendation")
            or ds.get("canonical_recommendation")
            or fd.get("display_recommendation")
            or ds.get("display_recommendation")
        )
        if isinstance(rec, str):
            rec = rec.strip().lower()
        else:
            rec = None

        risk_level = None
        if isinstance(rp, dict):
            fund = rp.get("fundamental") or {}
            if isinstance(fund, dict):
                risk_level = fund.get("level")
        if risk_level is None:
            risk_level = ds.get("risk_level")
        if isinstance(risk_level, str):
            risk_level = risk_level.strip().lower()

        anomalies: List[Dict[str, Any]] = []

        # R1
        if score is not None and score >= self.SCORE_HIGH_THRESHOLD \
                and rec in ("sell", "reduce"):
            entry = dict(_RULE_SCORE_HIGH_SELL)
            entry["fields"] = {
                "score": score,
                "recommendation": rec,
                "threshold": self.SCORE_HIGH_THRESHOLD,
            }
            anomalies.append(entry)

        # R2
        if risk_level == "critical" and rec in ("strong_buy", "buy"):
            entry = dict(_RULE_CRITICAL_RISK_BULLISH)
            entry["fields"] = {
                "risk_level": risk_level,
                "recommendation": rec,
            }
            anomalies.append(entry)

        return {
            "status": "anomalies_found" if anomalies else "ok",
            "anomalies": anomalies,
            "count": len(anomalies),
            "validator_version": MODULE_VERSION,
        }


__all__ = ["NarrativeConsistencyValidator", "MODULE_VERSION"]
