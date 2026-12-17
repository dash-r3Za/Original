# system_state.py (v1.1.0 – Phase G2: Central State Semantics)
"""
Central State Model for FIS.

این ماژول تنها مرجع رسمی برای وضعیت‌های سیستم است.

شش Registry مستقل (نباید با هم قاطی شوند):
    EvidenceStatus, FindingStatus, AssessmentState,
    SufficiencyState, CalibrationState, CompletenessStatus

اصل بنیادی:
    NOT_APPLICABLE != NOT_ASSESSED
    NOT_ASSESSED   != FAIL
    BLOCKED        != FAIL
    INSUFFICIENT   != FAIL
"""

from enum import Enum
from typing import FrozenSet

MODULE_VERSION = "v1.1.0"
SCHEMA_VERSION = "state/v1"


class EvidenceStatus(str, Enum):
    PROVEN           = "PROVEN"
    PARTIALLY_PROVEN = "PARTIALLY_PROVEN"
    PLAUSIBLE        = "PLAUSIBLE"
    UNPROVEN         = "UNPROVEN"
    NOT_EXECUTED     = "NOT_EXECUTED"
    NOT_APPLICABLE   = "NOT_APPLICABLE"
    UNKNOWN          = "UNKNOWN"
    BLOCKED          = "BLOCKED"


class FindingStatus(str, Enum):
    DEFECT_CONFIRMED           = "DEFECT_CONFIRMED"
    SOURCE_CONFLICT_UNRESOLVED = "SOURCE_CONFLICT_UNRESOLVED"
    DOCUMENTED_BEHAVIOR        = "DOCUMENTED_BEHAVIOR"
    OBSERVABILITY_GAP          = "OBSERVABILITY_GAP"
    CONTRACT_AMBIGUITY         = "CONTRACT_AMBIGUITY"
    CANDIDATE                  = "CANDIDATE"
    NOT_A_FINDING              = "NOT_A_FINDING"


class AssessmentState(str, Enum):
    PASS           = "PASS"
    FAIL           = "FAIL"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    NOT_ASSESSED   = "NOT_ASSESSED"
    BLOCKED        = "BLOCKED"


class SufficiencyState(str, Enum):
    INSUFFICIENT = "INSUFFICIENT"
    PROVISIONAL  = "PROVISIONAL"
    SUFFICIENT   = "SUFFICIENT"


class CalibrationState(str, Enum):
    INSUFFICIENT             = "INSUFFICIENT"
    PROVISIONAL              = "PROVISIONAL"
    CANDIDATE_FOR_VALIDATION = "CANDIDATE_FOR_VALIDATION"
    VALIDATED                = "VALIDATED"


class CompletenessStatus(str, Enum):
    COMPLETE = "COMPLETE"
    PARTIAL  = "PARTIAL"
    BLOCKED  = "BLOCKED"


class ContractStatus(str, Enum):
    """app2: contract status per ContractSpec in contract_registry.py."""
    ACTIVE      = "ACTIVE"
    DEPRECATED  = "DEPRECATED"
    DRAFT       = "DRAFT"
    UNRESOLVED  = "UNRESOLVED"
    REMOVED     = "REMOVED"


EVIDENCE_STATUS_VALUES    = frozenset(e.value for e in EvidenceStatus)
FINDING_STATUS_VALUES     = frozenset(e.value for e in FindingStatus)
ASSESSMENT_STATE_VALUES   = frozenset(e.value for e in AssessmentState)
SUFFICIENCY_STATE_VALUES  = frozenset(e.value for e in SufficiencyState)
CALIBRATION_STATE_VALUES  = frozenset(e.value for e in CalibrationState)
COMPLETENESS_STATUS_VALUES = frozenset(e.value for e in CompletenessStatus)
CONTRACT_STATUS_VALUES    = frozenset(e.value for e in ContractStatus)


SEMANTIC_RULES = {
    "NOT_APPLICABLE": "The concept does not apply to this case.",
    "NOT_ASSESSED":   "The concept applies, but was not evaluated.",
    "BLOCKED":        "Evaluation was attempted but blocked by a hard dependency.",
    "FAIL":           "Evaluation completed and the result is negative.",
    "UNKNOWN":        "Evaluation state cannot be determined.",
    "INSUFFICIENT":   "Data volume is below decision-grade threshold.",
    "PROVISIONAL":    "Data volume supports non-decision-grade analysis only.",
    "SUFFICIENT":     "Data volume meets decision-grade threshold.",
    "UNRESOLVED":     "Contract exists but the semantic is not yet fixed by a formal decision.",
}


def is_valid_evidence_status(value):
    return value in EVIDENCE_STATUS_VALUES


def is_valid_finding_status(value):
    return value in FINDING_STATUS_VALUES


def is_valid_assessment_state(value):
    return value in ASSESSMENT_STATE_VALUES


def is_valid_sufficiency_state(value):
    return value in SUFFICIENCY_STATE_VALUES


def explain(state):
    return SEMANTIC_RULES.get(state, "")


def equivalent_to_failure(state):
    """Return True ONLY for AssessmentState.FAIL.
    Never conflate BLOCKED / NOT_ASSESSED / UNKNOWN with FAIL."""
    return state == AssessmentState.FAIL.value


__all__ = [
    "MODULE_VERSION", "SCHEMA_VERSION",
    "EvidenceStatus", "FindingStatus", "AssessmentState",
    "SufficiencyState", "CalibrationState", "CompletenessStatus",
    "ContractStatus",
    "EVIDENCE_STATUS_VALUES", "FINDING_STATUS_VALUES",
    "ASSESSMENT_STATE_VALUES", "SUFFICIENCY_STATE_VALUES",
    "CALIBRATION_STATE_VALUES", "COMPLETENESS_STATUS_VALUES",
    "CONTRACT_STATUS_VALUES",
    "SEMANTIC_RULES",
    "is_valid_evidence_status", "is_valid_finding_status",
    "is_valid_assessment_state", "is_valid_sufficiency_state",
    "explain", "equivalent_to_failure",
]
