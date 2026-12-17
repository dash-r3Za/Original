# proof_chain.py (v1.0.0 – Phase G5: Proof Chain / Artifact Integrity)
"""
Proof Chain for FIS.

هر artifact مهم باید بتواند پاسخ دهد: WHO / WHICH VERSION / FROM WHICH INPUT /
UNDER WHICH CONTRACT / WITH WHICH SCHEMA / COMPLETE?

⚠️ محدوده مسئولیت:
    runtime_evidence_collector.py  →  observation recording
    proof_chain.py                 →  artifact integrity & lineage

Rules (borrowed from Bourse 4):
    Rule 1: NO CONSUMER WITHOUT PRODUCER
    Rule 2: NO SILENT SKIP
"""

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from system_state import CompletenessStatus

logger = logging.getLogger(__name__)

MODULE_VERSION = "v1.1.0-B2.9-CALCULATION-HASH"  # B2.9: carry canonical calculation hash into proof artifacts
SCHEMA_VERSION = "proof_chain/v1"


@dataclass
class Artifact:
    artifact_id: str
    producer: str
    producer_version: str
    contract_id: Optional[str]
    schema_version: str
    input_hash: Optional[str]
    output_hash: Optional[str]
    timestamp_utc: str
    completeness_status: str = CompletenessStatus.COMPLETE.value
    incompleteness_reason: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None
    calculation_hash: Optional[str] = None

    def to_dict(self):
        return asdict(self)


def _stable_hash(payload):
    try:
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                             default=str).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]
    except Exception as _h_err:
        # F-94 (app31): warn on failure so callers can distinguish
        # "hash computation failed" from "hash intentionally unavailable".
        # Do NOT log payload content — it may contain sensitive fields.
        logger.warning(
            "proof_chain: _stable_hash failed (%s); returning 'unavailable'",
            type(_h_err).__name__,
        )
        return "unavailable"


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def build_artifact(producer, producer_version, payload, *,
                   contract_id=None, schema_version=SCHEMA_VERSION,
                   input_payload=None,
                   completeness_status=CompletenessStatus.COMPLETE.value,
                   incompleteness_reason=None, calculation_hash=None):
    return Artifact(
        artifact_id=str(uuid.uuid4()),
        producer=producer,
        producer_version=producer_version,
        contract_id=contract_id,
        schema_version=schema_version,
        input_hash=_stable_hash(input_payload) if input_payload is not None else None,
        output_hash=_stable_hash(payload),
        timestamp_utc=_now_iso(),
        completeness_status=completeness_status,
        incompleteness_reason=incompleteness_reason,
        payload=payload if isinstance(payload, dict) else {"value": payload},
        calculation_hash=calculation_hash,
    )


def validate_consumer_producer(artifact, expected_producer=None):
    issues = []
    if not artifact.producer:
        issues.append("MISSING_PRODUCER")
    if expected_producer and artifact.producer != expected_producer:
        issues.append("PRODUCER_MISMATCH: expected=" + expected_producer +
                      ", actual=" + artifact.producer)
    if not artifact.producer_version:
        issues.append("MISSING_PRODUCER_VERSION")
    if not artifact.schema_version:
        issues.append("MISSING_SCHEMA_VERSION")
    return issues


def build_skipped_stage(stage_name, reason, producer):
    return build_artifact(
        producer=producer,
        producer_version=MODULE_VERSION,
        payload={"stage": stage_name, "executed": False},
        completeness_status=CompletenessStatus.BLOCKED.value,
        incompleteness_reason=reason,
    )


@dataclass
class ProofChain:
    chain_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    artifacts: List[Artifact] = field(default_factory=list)
    created_at_utc: str = field(default_factory=_now_iso)

    def add(self, artifact):
        self.artifacts.append(artifact)

    def verify(self):
        issues = []
        for a in self.artifacts:
            issues.extend(validate_consumer_producer(a))
            # P1-02 FIX: recompute payload hash and compare with
            # recorded output_hash. Prior code only checked
            # metadata presence; a mutated payload was still
            # reported as ok.
            if a.payload is not None and a.output_hash is not None:
                _recomputed = _stable_hash(a.payload)
                if _recomputed != a.output_hash:
                    issues.append(
                        "OUTPUT_HASH_MISMATCH: artifact_id="
                        + a.artifact_id
                        + "; producer=" + str(a.producer)
                        + "; recorded=" + str(a.output_hash)
                        + "; recomputed=" + _recomputed
                    )
        return {
            "chain_id": self.chain_id,
            "artifact_count": len(self.artifacts),
            "issues": issues,
            "ok": len(issues) == 0,
        }

    def to_dict(self):
        return {
            "chain_id": self.chain_id,
            "created_at_utc": self.created_at_utc,
            "artifact_count": len(self.artifacts),
            "artifacts": [a.to_dict() for a in self.artifacts],
            "verification": self.verify(),
        }


CANONICAL_ARTIFACTS = ["runtime_evidence", "score", "risk", "decision", "output"]


def _validate_canonical_artifacts(chain_dict):
    """F-92/F-93 (app31): verify chain keys match CANONICAL_ARTIFACTS.

    Set comparison, not order — chain construction order is not a contract.
    On mismatch, logs a warning with missing and extra keys; does NOT
    raise (BC-safe per design decision 2:B).
    """
    if not isinstance(chain_dict, dict):
        logger.warning(
            "proof_chain: _validate_canonical_artifacts received non-dict (%s); "
            "invariant check skipped",
            type(chain_dict).__name__,
        )
        return
    _declared = set(CANONICAL_ARTIFACTS)
    _actual = set(chain_dict.keys())
    if _declared == _actual:
        return
    _missing = sorted(_declared - _actual)
    _extra = sorted(_actual - _declared)
    logger.warning(
        "proof_chain: canonical artifacts invariant mismatch. "
        "missing=%s, extra=%s. "
        "Update CANONICAL_ARTIFACTS or wrap_canonical_artifacts to keep them in sync.",
        _missing, _extra,
    )


def _get_producer_version(module_name):
    """P2-20: safely retrieve MODULE_VERSION from a producer module.

    Never raises; returns "unknown" on any error.
    """
    try:
        import importlib as _il
        _m = _il.import_module(module_name)
        return str(getattr(_m, "MODULE_VERSION", "unknown"))
    except Exception:
        return "unknown"


def _compute_completeness_status(payload):
    """P1-02 FIX: derive completeness from payload content.

    Prior code forced COMPLETE on every canonical artifact,
    even when payload was empty or all values were None.
    Returns (status, reason).
    """
    _partial = getattr(
        CompletenessStatus, 'PARTIAL',
        CompletenessStatus.BLOCKED,
    ).value
    _complete = CompletenessStatus.COMPLETE.value
    _blocked = CompletenessStatus.BLOCKED.value
    if not isinstance(payload, dict):
        return (_blocked, "payload_not_dict")
    if not payload:
        return (_partial, "empty_payload")
    _real = 0
    for _v in payload.values():
        if _v is None:
            continue
        if isinstance(_v, (dict, list, str)) and not _v:
            continue
        _real += 1
    if _real == 0:
        return (_partial, "all_values_empty")
    return (_complete, None)


def wrap_canonical_artifacts(result_dict):
    if not isinstance(result_dict, dict):
        return {}
    chain = {}
    meta = result_dict.get("metadata") or {}
    runtime_manifest = result_dict.get("runtime_manifest")
    if not isinstance(runtime_manifest, dict):
        runtime_manifest = meta.get("runtime_manifest") if isinstance(meta.get("runtime_manifest"), dict) else {}
    calculation_hash = runtime_manifest.get("calculation_hash")

    # P1-02 FIX: derive completeness_status from payload content
    # instead of forcing COMPLETE on every artifact.
    _score_payload = {
        "final_score_canonical": result_dict.get("final_score_canonical"),
        "score_pipeline": result_dict.get("score_pipeline", {}),
    }
    _score_status, _score_reason = _compute_completeness_status(_score_payload)
    _g01_score_input = {
        "module_scores": result_dict.get("module_scores"),
        "module_weights": result_dict.get("dynamic_weights") or result_dict.get("module_weights"),
        "evidence_score": result_dict.get("evidence_score"),
    }
    chain["score"] = build_artifact(
        producer="score_engine",
        producer_version=_get_producer_version("score_engine"),
        payload=_score_payload,
        contract_id="OUTPUT",
        input_payload=_g01_score_input,
        completeness_status=_score_status,
        incompleteness_reason=_score_reason,
        calculation_hash=calculation_hash,
    )

    _risk_payload = result_dict.get("risk_payload", {})
    _risk_status, _risk_reason = _compute_completeness_status(_risk_payload)
    _g01_risk_input = {
        "derived_metrics": result_dict.get("derived_metrics"),
        "input_data_present": isinstance(result_dict.get("input_data"), dict),
    }
    chain["risk"] = build_artifact(
        producer="engines_part2.RiskEngine",
        producer_version=_get_producer_version("engines_part2"),
        payload=_risk_payload,
        contract_id="OUTPUT",
        input_payload=_g01_risk_input,
        completeness_status=_risk_status,
        incompleteness_reason=_risk_reason,
        calculation_hash=calculation_hash,
    )

    _decision_payload = result_dict.get("final_decision", {})
    _decision_status, _decision_reason = _compute_completeness_status(_decision_payload)
    _g01_decision_input = {
        "final_score_canonical": result_dict.get("final_score_canonical"),
        "risk_level": ((result_dict.get("risk_payload") or {}).get("fundamental") or {}).get("level"),
        "confidence_score": (result_dict.get("decision_confidence") or {}).get("score"),
        "gate": (result_dict.get("decision_confidence") or {}).get("gate"),
    }
    chain["decision"] = build_artifact(
        producer="decision_engine",
        producer_version=_get_producer_version("decision_engine"),
        payload=_decision_payload,
        contract_id="DECISION",
        input_payload=_g01_decision_input,
        completeness_status=_decision_status,
        incompleteness_reason=_decision_reason,
        calculation_hash=calculation_hash,
    )

    _re_payload = result_dict.get("runtime_evidence", {})
    _re_status, _re_reason = _compute_completeness_status(_re_payload)
    _g01_re_input = {
        "threshold_count": len(_re_payload.get("threshold_observations") or []) if isinstance(_re_payload, dict) else 0,
        "effect_count": len(_re_payload.get("effect_observations") or []) if isinstance(_re_payload, dict) else 0,
    }
    chain["runtime_evidence"] = build_artifact(
        producer="runtime_evidence_collector",
        producer_version=_get_producer_version("runtime_evidence_collector"),
        payload=_re_payload,
        contract_id="PROOF_CHAIN",
        input_payload=_g01_re_input,
        completeness_status=_re_status,
        incompleteness_reason=_re_reason,
        calculation_hash=calculation_hash,
    )

    _output_payload = {
        "symbol": meta.get("symbol"),
        "final_score_canonical": result_dict.get("final_score_canonical"),
    }
    _output_status, _output_reason = _compute_completeness_status(_output_payload)
    _g01_output_input = {
        "symbol": meta.get("symbol"),
        "final_score_canonical": result_dict.get("final_score_canonical"),
        "recommendation": (result_dict.get("final_decision") or {}).get("canonical_recommendation"),
        "stars_count": (result_dict.get("final_decision") or {}).get("stars_count"),
    }
    chain["output"] = build_artifact(
        producer="orchestrator",
        producer_version=_get_producer_version("orchestrator"),
        payload=_output_payload,
        contract_id="OUTPUT",
        input_payload=_g01_output_input,
        completeness_status=_output_status,
        incompleteness_reason=_output_reason,
        calculation_hash=calculation_hash,
    )
    # F-92/F-93 (app31): enforce canonical artifacts invariant
    _validate_canonical_artifacts(chain)
    return chain


__all__ = [
    "MODULE_VERSION", "SCHEMA_VERSION",
    "Artifact", "ProofChain",
    "build_artifact", "build_skipped_stage",
    "validate_consumer_producer",
    "wrap_canonical_artifacts",
    "CANONICAL_ARTIFACTS",
    "_get_producer_version",  # P2-20b
    "_validate_canonical_artifacts",  # app31: F-92/F-93
]


# app31: self-test — import-safe (only runs via `python proof_chain.py`).
# Tests: (1) _stable_hash determinism, (2) canonical artifacts invariant
# after wrap, (3) failure path returns "unavailable" (works both before
# and after F-94 warning; return value unchanged, only warning added).
if __name__ == "__main__":
    print("proof_chain self-test — MODULE_VERSION=" + MODULE_VERSION)

    _h1 = _stable_hash({"a": 1, "b": [2, 3]})
    _h2 = _stable_hash({"a": 1, "b": [2, 3]})
    assert _h1 == _h2, "determinism failed: " + str(_h1) + " vs " + str(_h2)
    print("  [1/3] determinism: OK (" + _h1 + ")")

    _dummy = {
        "metadata": {"symbol": "SELFTEST"},
        "final_score_canonical": 50.0,
        "score_pipeline": {"final_score_canonical": 50.0},
        "risk_payload": {},
        "final_decision": {},
        "runtime_evidence": {},
    }
    _chain = wrap_canonical_artifacts(_dummy)
    assert set(_chain.keys()) == set(CANONICAL_ARTIFACTS), (
        "canonical artifacts mismatch: expected="
        + str(sorted(CANONICAL_ARTIFACTS))
        + ", actual=" + str(sorted(_chain.keys()))
    )
    print("  [2/3] canonical artifacts invariant: OK ("
          + str(len(_chain)) + " keys)")

    _circ = {}
    _circ["self"] = _circ
    _h_circ = _stable_hash(_circ)
    assert _h_circ == "unavailable", (
        "failure path expected 'unavailable', got: " + repr(_h_circ)
    )
    print("  [3/3] failure path returns 'unavailable': OK")

    print("proof_chain self-test: PASS")
