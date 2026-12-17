# system_preflight.py (v1.10.2-R1.4B2.5 – active release manifest precedence)
"""
System Preflight & Release Gate for FIS.

قبل از هر تحلیل یا در زمان انتشار، بررسی می‌کند که آیا سیستم آماده است.

هیچ منطق تحلیلی ندارد. هیچ‌گاه state سیستم را تغییر نمی‌دهد.
"""

import importlib
import json
import logging
import os
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from system_state import AssessmentState

logger = logging.getLogger(__name__)

MODULE_VERSION = "v1.12.0-R1.4B2.14-FINAL-SHADOW-MANIFEST"  # R1.4B2.4: active release manifest precedence
SCHEMA_VERSION = "preflight/v1"

# F-01 / ADR-003: strict policy — no module with
# IS_STUB_LEGACY=True may appear in MODULE_REGISTRY_NAMES,
# regardless of its MODULE_ROLES entry. Exceptions only via
# this set, after owner approval and documentation in ADR-003.
_LEGACY_STUB_ALLOWED_IN_REGISTRY = frozenset()


@dataclass
class PreflightResult:
    status: str = AssessmentState.NOT_ASSESSED.value
    checks: List[Dict[str, Any]] = field(default_factory=list)
    failed_checks: List[str] = field(default_factory=list)
    blocked_checks: List[str] = field(default_factory=list)
    not_assessed_checks: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)

    def add_check(self, name, state, detail="", error=None):
        entry = {"name": name, "state": state, "detail": detail}
        if error:
            entry["error"] = error
        self.checks.append(entry)
        if state == AssessmentState.FAIL.value:
            self.failed_checks.append(name)
        elif state == AssessmentState.BLOCKED.value:
            self.blocked_checks.append(name)
        elif state == AssessmentState.NOT_ASSESSED.value:
            self.not_assessed_checks.append(name)

    def finalize(self):
        if self.failed_checks:
            self.status = AssessmentState.FAIL.value
        elif self.blocked_checks:
            self.status = AssessmentState.BLOCKED.value
        elif self.not_assessed_checks:
            self.status = AssessmentState.NOT_ASSESSED.value
        else:
            self.status = AssessmentState.PASS.value


def _check_module_importable(name):
    try:
        importlib.import_module(name)
        return {"state": AssessmentState.PASS.value, "detail": "imported " + name}
    except ImportError as e:
        return {"state": AssessmentState.FAIL.value,
                "detail": "ImportError: " + str(e), "error": str(e)}
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "Unexpected: " + type(e).__name__ + ": " + str(e),
                "error": str(e)}


def _check_file_exists(path):
    if os.path.isfile(path):
        return {"state": AssessmentState.PASS.value, "detail": path + " present"}
    return {"state": AssessmentState.FAIL.value, "detail": path + " missing"}


def _check_json_loadable(path):
    if not os.path.isfile(path):
        return {"state": AssessmentState.BLOCKED.value, "detail": path + " not found"}
    try:
        with open(path, "r", encoding="utf-8") as f:
            json.load(f)
        return {"state": AssessmentState.PASS.value, "detail": path + " loadable"}
    except Exception as e:
        return {"state": AssessmentState.FAIL.value,
                "detail": "Invalid JSON: " + str(e), "error": str(e)}


def _legacy_check_threshold_sanity():
    """app11 / ISSUE-07: sanity-check recommendation thresholds.

    P2-10: WARNING — this function operates on the DEPRECATED
    recommendation.thresholds table (see ISSUE-14). The active
    decision path uses classification.star_boundaries, which is
    validated separately by _check_star_boundary_sanity().
    This function is retained for backward compatibility only.

    Verifies:
        - sell < hold_cautious <= hold < buy <= strong_buy ordering
        - all values in [0, 100]
        - buy <= 100 (theoretical max before clamp)

    Returns dict with 'state' (PASS / WARN / FAIL) and 'detail'.
    """
    # P2-10: emit deprecation warning at runtime
    import logging as _lg
    _lg.getLogger(__name__).warning(
        "P2-10: _check_threshold_sanity operates on DEPRECATED "
        "recommendation.thresholds. Active path is "
        "classification.star_boundaries.")

    try:
        from core_base import ConfigManager
        cfg = ConfigManager.get_instance()
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "config not loadable: " + type(e).__name__ + ": " + str(e)}

    try:
        t = cfg.get("recommendation", "thresholds", default={}) or {}
        sell = t.get("sell")
        hold_cautious = t.get("hold_cautious")
        hold = t.get("hold")
        buy = t.get("buy")
        strong_buy = t.get("strong_buy")
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "thresholds not readable: " + str(e)}

    _keys = {"sell": sell, "hold_cautious": hold_cautious,
             "hold": hold, "buy": buy, "strong_buy": strong_buy}
    _bad_type = [k for k, v in _keys.items()
                 if not isinstance(v, (int, float)) or isinstance(v, bool)]
    if _bad_type:
        return {"state": AssessmentState.FAIL.value,
                "detail": "non-numeric thresholds: " + ",".join(_bad_type)}

    if not (0 <= sell <= 100 and 0 <= hold_cautious <= 100
            and 0 <= hold <= 100 and 0 <= buy <= 100
            and 0 <= strong_buy <= 100):
        return {"state": AssessmentState.FAIL.value,
                "detail": "thresholds outside [0,100]: " + str(_keys)}

    if not (sell < hold_cautious <= hold < buy <= strong_buy):
        return {"state": AssessmentState.FAIL.value,
                "detail": "ordering broken (must be sell < hold_cautious "
                          "<= hold < buy <= strong_buy): " + str(_keys)}

    warnings = []
    if buy > 90:
        warnings.append("buy={} > 90 (near sigmoid ceiling)".format(buy))
    if strong_buy > 95:
        warnings.append("strong_buy={} > 95 (unreachable in practice)".format(strong_buy))

    detail = "sell={} hold_cautious={} hold={} buy={} strong_buy={}".format(
        sell, hold_cautious, hold, buy, strong_buy)
    if warnings:
        return {"state": AssessmentState.PASS.value,
                "detail": detail + " | " + " ; ".join(warnings)}

    return {"state": AssessmentState.PASS.value, "detail": detail}


def _check_docstring_drift():
    """P2-22: detect docstring version drift across modules.

    Scans the first ~30 lines of each module for a version pattern
    (vX.Y or vX.Y-RZ.W) that differs from the module's actual
    MODULE_VERSION. Non-blocking — reports as INFO/WARN.
    """
    import re as _re
    import importlib as _il
    import os as _os

    try:
        from orchestrator import MODULE_REGISTRY_NAMES
    except Exception as _e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "cannot import MODULE_REGISTRY_NAMES: "
                          + type(_e).__name__,
                "drift": []}

    _ver_pat = _re.compile(r"v(\d+\.\d+(?:\.\d+)*(?:-R\d+(?:\.\d+)*)?)")
    drift = []
    scanned = 0

    for name in MODULE_REGISTRY_NAMES:
        src_path = name + ".py"
        if not _os.path.isfile(src_path):
            continue
        try:
            mod = _il.import_module(name)
            actual = getattr(mod, "MODULE_VERSION", None)
        except Exception:
            continue
        if not actual or not isinstance(actual, str):
            continue

        try:
            with open(src_path, "r", encoding="utf-8") as _f:
                head = _f.read(3000)
        except Exception:
            continue

        scanned += 1
        # F-100 (app38): scan all docstring lines, not just line 1.
        # Prior code only inspected head.split("\n")[:1], missing
        # version drift declared in lines 2-30 of the docstring.
        head_lines = head.split("\n")[:30]
        seen = set()
        for ln in head_lines:
            # skip the canonical MODULE_VERSION line
            if "MODULE_VERSION" in ln and "=" in ln:
                continue
            for m in _ver_pat.finditer(ln):
                v = m.group(1)
                if v not in seen:
                    seen.add(v)
        # Check if any seen version != actual
        actual_norm = actual.lstrip("vV")
        mismatched = [v for v in seen if v != actual_norm]
        if mismatched:
            drift.append({
                "module": name,
                "actual": actual,
                "docstring_versions": sorted(seen),
                "mismatches": sorted(mismatched),
            })

    if not drift:
        return {"state": AssessmentState.PASS.value,
                "detail": "no docstring drift across %d modules" % scanned,
                "drift": []}
    return {
        "state": AssessmentState.PASS.value,
        "detail": ("%d module(s) show docstring version drift "
                   "(non-blocking)" % len(drift)),
        "drift": drift,
        "scanned": scanned,
    }


def _check_star_boundary_sanity():
    """app37: sanity-check classification.star_boundaries.

    This is the ACTIVE decision path (verified by app21 and app32).
    recommendation.thresholds is deprecated (ISSUE-14, app36).

    Verifies:
        - all five keys present (one..five)
        - all values in [0, 100]
        - strict ordering: one < two < three < four < five
    """
    try:
        from core_base import ConfigManager
        cfg = ConfigManager.get_instance()
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "config not loadable: " + type(e).__name__ + ": " + str(e)}

    try:
        sb = cfg.get("classification", "star_boundaries", default={}) or {}
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "star_boundaries not readable: " + str(e)}

    required = ("one", "two", "three", "four", "five")
    missing = [k for k in required if k not in sb]
    if missing:
        return {"state": AssessmentState.FAIL.value,
                "detail": "star_boundaries missing keys: " + ",".join(missing)}

    try:
        vals = {k: float(sb[k]) for k in required}
    except (TypeError, ValueError):
        return {"state": AssessmentState.FAIL.value,
                "detail": "star_boundaries non-numeric: " + str(sb)}

    for k, v in vals.items():
        if not (0 <= v <= 100):
            return {"state": AssessmentState.FAIL.value,
                    "detail": "star_boundaries.{} = {} out of [0,100]".format(k, v)}

    if not (vals["one"] < vals["two"] < vals["three"]
            < vals["four"] < vals["five"]):
        return {"state": AssessmentState.FAIL.value,
                "detail": ("ordering broken (must be "
                           "one<two<three<four<five): " + str(vals))}

    return {"state": AssessmentState.PASS.value,
            "detail": "one={} two={} three={} four={} five={}".format(
                vals["one"], vals["two"], vals["three"],
                vals["four"], vals["five"])}


def _check_manifest_content_against_actual():
    """Verify active release module versions without misreading frozen snapshots.

    ADR-005 explicitly makes system_manifest.json a historical snapshot.
    The current release authority is FIS_RELEASE_MANIFEST.json. If that
    release manifest is absent, a historical system_manifest cannot be used
    as a substitute for a current version contract.
    """
    try:
        from orchestrator import build_module_versions
        actual = build_module_versions(strict=False)
    except Exception as _e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "cannot import build_module_versions: "
                          + type(_e).__name__}

    if not isinstance(actual, dict) or not actual:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "build_module_versions returned empty/None"}

    missing = [name for name, version in actual.items()
               if not isinstance(version, str)
               or version in ("unknown", None, "")]
    errored = [{"module": name, "reason": version}
               for name, version in actual.items()
               if isinstance(version, str)
               and version.startswith("import_error:")]
    if errored:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "%d module(s) unimportable" % len(errored),
                "import_errors": errored[:10],
                "verified_count": len(actual) - len(errored) - len(missing)}
    if missing:
        return {"state": AssessmentState.FAIL.value,
                "detail": "%d module(s) lack MODULE_VERSION" % len(missing),
                "missing_versions": missing[:20],
                "verified_count": len(actual) - len(missing)}

    # R1.4B2.14 Final Shadow manifest supersedes earlier package integrity manifests. Historical manifests
    # remain untouched and available for reproducibility.
    release_path = next((name for name in (
        "FIS_R1_4B2_14_FINAL_SHADOW_MANIFEST.json",
        "FIS_R1_4B2_11_FINAL_SHADOW_MANIFEST.json",
        "FIS_R1_4B2_10_SHADOW_CANDIDATE_MANIFEST.json",
        "FIS_R1_4B2_8_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_6_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_5_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_4_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_3_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_FINAL_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH25_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH24_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH23_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH22_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH21_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH20_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH19_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH18_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH17_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH16_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH15_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH14_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH13_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH12_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_RELEASE_MANIFEST.json") if os.path.isfile(name)),
        "FIS_RELEASE_MANIFEST.json")
    if os.path.isfile(release_path):
        try:
            with open(release_path, "r", encoding="utf-8") as f:
                release = json.load(f)
        except Exception as e:
            return {"state": AssessmentState.BLOCKED.value,
                    "detail": "release manifest unreadable: %s: %s" %
                              (type(e).__name__, e)}
        if not isinstance(release, dict) or release.get("schema") != "FIS_RELEASE_MANIFEST/v1":
            return {"state": AssessmentState.BLOCKED.value,
                    "detail": "release manifest schema invalid"}
        expected = release.get("module_versions")
        if not isinstance(expected, dict) or not expected:
            return {"state": AssessmentState.BLOCKED.value,
                    "detail": "release manifest module_versions missing/empty"}
        drift = []
        for name in sorted(set(expected) | set(actual)):
            declared = expected.get(name)
            observed = actual.get(name)
            if declared != observed:
                drift.append({"module": name, "declared": declared,
                              "actual": observed})
        if drift:
            return {"state": AssessmentState.FAIL.value,
                    "detail": "%d module(s) differ from active release manifest" % len(drift),
                    "drift": drift[:20], "verified_count": len(actual),
                    "authority": release_path}
        return {"state": AssessmentState.PASS.value,
                "detail": ("all %d runtime module versions match %s; "
                           "historical system_manifest ignored per ADR-005") %
                          (len(actual), release_path),
                "drift": [], "verified_count": len(actual),
                "declared_vs_actual_checked": True,
                "authority": release_path,
                "historical_reference": "system_manifest.json"}

    # Legacy fallback is permitted only if system_manifest is not marked historical.
    manifest_path = "system_manifest.json"
    if not os.path.isfile(manifest_path):
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "current release manifest missing and system_manifest.json absent"}
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            system_manifest = json.load(f)
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "system_manifest unreadable: %s: %s" %
                          (type(e).__name__, e)}
    historical = system_manifest.get("historical_snapshot_note") or {}
    if historical.get("status") == "HISTORICAL_REFERENCE_ONLY":
        return {"state": AssessmentState.BLOCKED.value,
                "detail": ("FIS_RELEASE_MANIFEST.json missing; system_manifest.json "
                           "is historical per ADR-005 and cannot authorize current versions")}
    declared = system_manifest.get("canonical_modules") or {}
    drift = []
    for key, version in declared.items():
        name = str(key).replace(".py", "").strip()
        if name and name in actual and version != actual[name]:
            drift.append({"module": name, "declared": version,
                          "actual": actual[name]})
    if drift:
        return {"state": AssessmentState.FAIL.value,
                "detail": "%d module(s) declared/actual version drift" % len(drift),
                "drift": drift[:20], "verified_count": len(actual)}
    return {"state": AssessmentState.PASS.value,
            "detail": "all %d modules match non-historical system_manifest" % len(actual),
            "drift": [], "verified_count": len(actual)}


def _check_canonical_input_hashes():
    """Verify the active release snapshot while preserving historical manifests.

    CANONICAL_INPUT_MANIFEST.json is a historical data/source snapshot governed
    by ADR-007/F-186 and is not a current build hash authority. The active
    release file inventory is recorded separately in FIS_RELEASE_MANIFEST.json.
    """
    import hashlib

    # Prefer the newest active Shadow inventory; historical manifests are
    # retained unchanged for audit and reproducibility.
    release_path = next((name for name in (
        "FIS_R1_4B2_14_FINAL_SHADOW_MANIFEST.json",
        "FIS_R1_4B2_11_FINAL_SHADOW_MANIFEST.json",
        "FIS_R1_4B2_10_SHADOW_CANDIDATE_MANIFEST.json",
        "FIS_R1_4B2_8_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_6_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_5_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_4_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_3_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_FINAL_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH25_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH24_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH23_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH22_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH21_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH20_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH19_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH18_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH17_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH16_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH15_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH14_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH13_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH12_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_RELEASE_MANIFEST.json") if os.path.isfile(name)),
        "FIS_RELEASE_MANIFEST.json")
    if os.path.isfile(release_path):
        try:
            with open(release_path, "r", encoding="utf-8") as f:
                release = json.load(f)
        except Exception as e:
            return {"state": AssessmentState.BLOCKED.value,
                    "detail": "release manifest unreadable: %s: %s" %
                              (type(e).__name__, e)}
        if not isinstance(release, dict) or release.get("schema") != "FIS_RELEASE_MANIFEST/v1":
            return {"state": AssessmentState.BLOCKED.value,
                    "detail": "release manifest schema invalid"}
        inventory = release.get("source_file_hashes")
        if not isinstance(inventory, dict) or not inventory:
            return {"state": AssessmentState.BLOCKED.value,
                    "detail": "release manifest source_file_hashes missing/empty"}
        mismatched, missing = [], []
        matched = 0
        # Record the policy exclusions even when the active manifest already
        # omits them; this makes the preflight output explicit and auditable.
        runtime_generated = {"FIS_COMPARISON_GATE_DEBUG.json", "FIS_PATCH18_TEST_REPORT.txt", "FIS_PATCH19_TEST_REPORT.txt", "FIS_PATCH20_TEST_REPORT.txt", "FIS_PATCH21_TEST_REPORT.txt", "FIS_PATCH22_TEST_REPORT.txt", "FIS_PATCH23_TEST_REPORT.txt", "FIS_PATCH24_TEST_REPORT.txt", "FIS_PATCH25_TEST_REPORT.txt"}
        runtime_excluded = sorted(runtime_generated)
        # This file is emitted/overwritten by the GUI after each comparison.
        # It is a runtime diagnostic output, never a canonical release input.
        # Exclude it even when validating a retained historical manifest so
        # older manifests cannot fail merely because the GUI was used.
        for name, expected in sorted(inventory.items()):
            if name in runtime_generated:
                continue
            if not isinstance(expected, str) or len(expected) != 64:
                mismatched.append({"file": name, "expected_sha256": expected,
                                   "actual_sha256": None, "reason": "invalid_expected_hash"})
                continue
            if not os.path.isfile(name):
                missing.append(name)
                continue
            h = hashlib.sha256()
            try:
                with open(name, "rb") as f:
                    for chunk in iter(lambda: f.read(65536), b""):
                        h.update(chunk)
            except Exception:
                missing.append(name)
                continue
            observed = h.hexdigest()
            if observed == expected:
                matched += 1
            else:
                mismatched.append({"file": name, "expected_sha256": expected,
                                   "actual_sha256": observed})
        if mismatched or missing:
            return {"state": AssessmentState.FAIL.value,
                    "detail": "%d immutable release file(s) mismatched; %d missing; %d runtime-generated excluded" %
                              (len(mismatched), len(missing), len(runtime_excluded)),
                    "mismatched": mismatched, "missing": missing,
                    "matched_count": matched, "authority": release_path,
                    "runtime_excluded": runtime_excluded}
        return {"state": AssessmentState.PASS.value,
                "detail": ("all %d immutable release files match %s; "
                           "%d runtime-generated file(s) excluded; "
                           "historical CANONICAL_INPUT_MANIFEST preserved, not rebaselined") %
                          (matched, release_path, len(runtime_excluded)),
                "matched_count": matched, "authority": release_path,
                "runtime_excluded": runtime_excluded,
                "legacy_manifest": "HISTORICAL_REFERENCE_ONLY"}

    # Without a release snapshot, do not mistake the known historical manifest for current state.
    legacy_path = "CANONICAL_INPUT_MANIFEST.json"
    if not os.path.isfile(legacy_path):
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "active release manifest and legacy canonical manifest both missing"}
    return {"state": AssessmentState.BLOCKED.value,
            "detail": ("FIS_RELEASE_MANIFEST.json missing; CANONICAL_INPUT_MANIFEST.json "
                       "is historical per ADR-007/F-186 and cannot authorize current build hashes")}



def _check_manifest_completeness():
    """PATCH25: verify the newest active release manifest covers every runtime module.

    Historical system_manifest.json remains immutable reference material and
    must not be used as the authority for a newer active build.
    """
    import json as _json
    import os as _os

    release_path = next((name for name in (
        "FIS_R1_4B2_14_FINAL_SHADOW_MANIFEST.json",
        "FIS_R1_4B2_11_FINAL_SHADOW_MANIFEST.json",
        "FIS_R1_4B2_10_SHADOW_CANDIDATE_MANIFEST.json",
        "FIS_R1_4B2_8_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_6_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_5_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_4_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_R1_4B2_3_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_FINAL_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH25_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH24_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH23_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH22_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH21_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH20_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH19_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH18_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH17_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH16_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH15_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH14_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH13_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_PATCH12_ACTIVE_RELEASE_MANIFEST.json",
        "FIS_RELEASE_MANIFEST.json") if _os.path.isfile(name)), None)

    if release_path:
        try:
            with open(release_path, "r", encoding="utf-8") as _f:
                manifest = _json.load(_f)
        except Exception as _e:
            return {"state": AssessmentState.FAIL.value,
                    "detail": "active release manifest unreadable: " + type(_e).__name__}
        declared_raw = manifest.get("module_versions") if isinstance(manifest, dict) else None
        authority = release_path
    else:
        manifest_path = "system_manifest.json"
        if not _os.path.isfile(manifest_path):
            return {"state": AssessmentState.BLOCKED.value,
                    "detail": "no active release manifest or system_manifest.json"}
        try:
            with open(manifest_path, "r", encoding="utf-8") as _f:
                manifest = _json.load(_f)
        except Exception as _e:
            return {"state": AssessmentState.FAIL.value,
                    "detail": "manifest unreadable: " + type(_e).__name__}
        declared_raw = manifest.get("canonical_modules") if isinstance(manifest, dict) else None
        authority = manifest_path

    if not isinstance(declared_raw, dict):
        return {"state": AssessmentState.FAIL.value,
                "detail": "active manifest module inventory is missing/invalid"}

    declared = {str(k).replace(".py", "").strip() for k in declared_raw}
    try:
        from orchestrator import MODULE_REGISTRY_NAMES
        expected = set(MODULE_REGISTRY_NAMES)
    except Exception as _e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "cannot import MODULE_REGISTRY_NAMES: " + type(_e).__name__}

    missing = sorted(expected - declared)
    if missing:
        return {
            "state": AssessmentState.FAIL.value,
            "detail": ("active manifest %s missing %d module(s) out of %d"
                       % (authority, len(missing), len(expected))),
            "missing": missing[:20],
            "authority": authority,
        }
    return {
        "state": AssessmentState.PASS.value,
        "detail": ("active manifest %s covers all %d expected modules"
                   % (authority, len(expected))),
        "authority": authority,
    }


def _check_legacy_stub_not_in_registry():
    """F-01 / ADR-003 (strict policy): no legacy stub may appear in
    MODULE_REGISTRY_NAMES, regardless of its MODULE_ROLES entry.

    Modules in _LEGACY_STUB_ALLOWED_IN_REGISTRY are explicit
    architectural exceptions (owner-approved, documented in ADR-003).

    States:
        PASS    - no legacy stub in registry (or all are allowed)
        FAIL    - at least one legacy stub not in the exception set
        BLOCKED - registry import failed or a module import failed
    """
    import importlib as _il
    try:
        from orchestrator import MODULE_REGISTRY_NAMES, MODULE_ROLES
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": ("cannot import registry: "
                           + type(e).__name__ + ": " + str(e))}

    violations = []
    for name in MODULE_REGISTRY_NAMES:
        if name in _LEGACY_STUB_ALLOWED_IN_REGISTRY:
            continue
        try:
            mod = _il.import_module(name)
        except Exception as e:
            # C-04: import failure is BLOCKED, not silently skipped
            return {
                "state": AssessmentState.BLOCKED.value,
                "detail": ("cannot import module '{0}': {1}: {2}"
                           .format(name, type(e).__name__, e)),
            }
        if getattr(mod, "IS_STUB_LEGACY", False):
            violations.append({
                "module": name,
                "is_stub_legacy": True,
                "declared_role": MODULE_ROLES.get(name, "unclassified"),
            })

    if violations:
        return {
            "state": AssessmentState.FAIL.value,
            "detail": ("%d legacy stub(s) in MODULE_REGISTRY_NAMES"
                       % len(violations)),
            "violations": violations,
        }
    return {
        "state": AssessmentState.PASS.value,
        "detail": "no legacy stub in registry",
    }


def _check_industry_profiles_sanity():
    """app7: verify all 17 industry profiles pass validate_profile.

    Defense-in-depth against regression to negative weights
    (see F-WEIGHT-01, app2/app3). Ensures -0.5 style bug cannot
    reappear without failing preflight.
    """
    try:
        import industry_profile as _ip
    except Exception as _e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "industry_profile not importable: "
                          + type(_e).__name__ + ": " + str(_e)}

    if not hasattr(_ip, "DEFAULT_INDUSTRY_PROFILES"):
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "DEFAULT_INDUSTRY_PROFILES missing"}

    profiles = _ip.DEFAULT_INDUSTRY_PROFILES
    if not isinstance(profiles, dict) or not profiles:
        return {"state": AssessmentState.FAIL.value,
                "detail": "DEFAULT_INDUSTRY_PROFILES empty or not dict"}

    _bad = []
    for key, prof in profiles.items():
        try:
            errs = _ip.validate_profile(prof)
        except Exception as _e:
            _bad.append({"industry": key,
                         "error": "{}: {}".format(type(_e).__name__, _e)})
            continue
        if errs:
            _bad.append({"industry": key, "errors": errs})

    if _bad:
        return {"state": AssessmentState.FAIL.value,
                "detail": "%d/%d profiles invalid" % (len(_bad), len(profiles)),
                "invalid_profiles": _bad[:10]}

    return {"state": AssessmentState.PASS.value,
            "detail": "all %d profiles valid (weights sum=1.0, no negatives)"
                      % len(profiles)}


def _check_contract_status_summary():
    """app16: report contract status at preflight level.

    Verifies:
        - contract_registry importable
        - no UNRESOLVED contract has blocks_decision=True (would halt analysis)

    Returns dict with 'state' and 'detail'.
    """
    try:
        from contract_registry import CONTRACT_REGISTRY
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "contract_registry not importable: "
                          + type(e).__name__ + ": " + str(e)}

    active = [c for c in CONTRACT_REGISTRY.values() if c.status == "ACTIVE"]
    unresolved = [c for c in CONTRACT_REGISTRY.values() if c.status == "UNRESOLVED"]
    blocking = [c for c in unresolved
                if getattr(c, "blocks_decision", False)]

    detail = "active={} unresolved={} blocking={}".format(
        len(active), len(unresolved), len(blocking))

    if blocking:
        return {"state": AssessmentState.FAIL.value,
                "detail": detail + " | blocking: "
                          + ",".join(c.contract_id for c in blocking)}

    return {"state": AssessmentState.PASS.value, "detail": detail}


def _check_convention_registry():
    """app216 / CR-01+CR-04: runtime check of convention_registry.

    This is the FIRST real runtime consumer of convention_registry.
    It calls strict_enforce_all(), which:
        - runs every enforcer against sample values
        - runs the consumers-consistency scanner in STRICT mode
        - raises ConventionViolation on ANY drift

    States:
        PASS    - all conventions enforced; all consumers resolve
        FAIL    - ConventionViolation (semantic or consumer drift)
        BLOCKED - convention_registry not importable / crashed
    """
    try:
        from convention_registry import (
            strict_enforce_all,
            verification_summary,
            ConventionViolation,
        )
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "convention_registry not importable: "
                          + type(e).__name__ + ": " + str(e)}

    try:
        strict_enforce_all()
    except ConventionViolation as e:
        return {"state": AssessmentState.FAIL.value,
                "detail": "convention drift detected: " + str(e)[:200]}
    except Exception as e:
        return {"state": AssessmentState.BLOCKED.value,
                "detail": "strict_enforce_all crashed: "
                          + type(e).__name__ + ": " + str(e)}

    try:
        s = verification_summary()
    except Exception as e:
        return {"state": AssessmentState.PASS.value,
                "detail": "strict_enforce_all passed; "
                          "verification_summary failed: "
                          + type(e).__name__}

    drift_count = len(s.get("consumer_drift_conventions", []) or [])
    detail = ("total={}, with_enforcer={}, without_enforcer={}, "
              "consumers_resolved={}, drift_count={}").format(
        s.get("total_conventions"),
        s.get("with_enforcer"),
        s.get("without_enforcer"),
        s.get("consumers_all_resolved"),
        drift_count,
    )
    return {"state": AssessmentState.PASS.value, "detail": detail}


def run_preflight(required_modules=None, required_files=None):
    out = PreflightResult()

    if required_modules is None:
        required_modules = ["contract_registry", "system_state",
                            "data_sufficiency", "proof_chain",
                            "output_contract", "internal_validator"]
    if required_files is None:
        required_files = ["AUTHORITY_MATRIX.json",
                          "PRODUCT_OBJECTIVE_CONTRACT.json",
                          "system_manifest.json"]

    for m in required_modules:
        res = _check_module_importable(m)
        out.add_check("module:" + m, res["state"], res["detail"], res.get("error"))

    for f in required_files:
        res = _check_file_exists(f)
        out.add_check("file:" + f, res["state"], res["detail"])

    for jf in ["AUTHORITY_MATRIX.json", "PRODUCT_OBJECTIVE_CONTRACT.json",
               "system_manifest.json"]:
        if os.path.isfile(jf):
            res = _check_json_loadable(jf)
            out.add_check("json:" + jf, res["state"], res["detail"], res.get("error"))

    try:
        from contract_registry import validate_registry_integrity
        issues = validate_registry_integrity()
        if issues:
            out.add_check("contract_registry_integrity",
                          AssessmentState.FAIL.value,
                          str(len(issues)) + " issue(s)")
            out.notes.extend(issues)
        else:
            out.add_check("contract_registry_integrity",
                          AssessmentState.PASS.value,
                          "registry structurally valid")
    except Exception as e:
        out.add_check("contract_registry_integrity",
                      AssessmentState.BLOCKED.value,
                      "Could not check: " + str(e), str(e))

    # P2-10: threshold_sanity check removed.
    # Rationale: _check_threshold_sanity operated on the DEPRECATED
    # recommendation.thresholds table. The canonical check
    # (_check_star_boundary_sanity) covers the same concern on the
    # active classification.star_boundaries table.
    # Legacy function preserved as _legacy_check_threshold_sanity
    # for backward compatibility (imported nowhere in-tree).

    try:
        res = _check_contract_status_summary()
        out.add_check("contract_status_summary", res["state"],
                      res["detail"], res.get("error"))
    except Exception as e:
        out.add_check("contract_status_summary",
                      AssessmentState.BLOCKED.value,
                      "contract_status_summary crashed: " + str(e), str(e))

    # app216 / CR-01+CR-04: first runtime consumer of convention_registry
    try:
        res = _check_convention_registry()
        out.add_check("convention_registry", res["state"],
                      res["detail"], res.get("error"))
    except Exception as e:
        out.add_check("convention_registry",
                      AssessmentState.BLOCKED.value,
                      "convention_registry check crashed: " + str(e), str(e))

    try:
        res = _check_star_boundary_sanity()
        out.add_check("star_boundary_sanity", res["state"],
                      res["detail"], res.get("error"))
    except Exception as e:
        out.add_check("star_boundary_sanity",
                      AssessmentState.BLOCKED.value,
                      "star_boundary_sanity crashed: " + str(e), str(e))

    # P2-22: docstring drift detection (governance, non-blocking)
    try:
        res = _check_docstring_drift()
        out.add_check("docstring_drift", res["state"],
                      res["detail"], res.get("error"))
        for _d in res.get("drift", [])[:10]:
            out.notes.append(
                "docstring drift: {} actual={} mismatches={}".format(
                    _d.get("module"), _d.get("actual"),
                    _d.get("mismatches")))
    except Exception as e:
        out.add_check("docstring_drift",
                      AssessmentState.BLOCKED.value,
                      "docstring_drift crashed: " + str(e),
                      str(e))


    # app15 / DEFECT-CONFIRMED-09: manifest content verification
    try:
        res = _check_manifest_content_against_actual()
        out.add_check("manifest_content_consistency", res["state"],
                      res["detail"], res.get("error"))
        for d in res.get("drift", [])[:10]:
            out.notes.append(
                "manifest drift: {} declared={} actual={}".format(
                    d.get("file", d.get("module", "?")),
                    d.get("declared", "?"),
                    d.get("actual", "?")))
        for ie in res.get("import_errors", [])[:5]:
            out.notes.append(
                "manifest import error: {} — {}".format(
                    ie.get("module", "?"), ie.get("reason", "?")))
    except Exception as e:
        out.add_check("manifest_content_consistency",
                      AssessmentState.BLOCKED.value,
                      "manifest_content_consistency crashed: " + str(e),
                      str(e))

    # AUD-001: canonical input hashes (sha256 verification)
    try:
        res = _check_canonical_input_hashes()
        out.add_check("canonical_input_hashes", res["state"],
                      res["detail"], res.get("error"))
        for _hm in res.get("mismatched", [])[:30]:
            out.notes.append(
                "canonical input hash mismatch: {} (expected={} actual={})".format(
                    _hm.get("file"),
                    _hm.get("expected_sha256", "?")[:12],
                    _hm.get("actual_sha256", "?")[:12]))
        for _missing in res.get("missing", [])[:100]:
            out.notes.append("canonical input file missing: " + str(_missing))
        for _excluded in res.get("runtime_excluded", []):
            out.notes.append("runtime-generated file excluded from immutable hash gate: " + str(_excluded))
    except Exception as e:
        out.add_check("canonical_input_hashes",
                      AssessmentState.BLOCKED.value,
                      "canonical_input_hashes crashed: " + str(e),
                      str(e))

    # P1-05: manifest completeness (all MODULE_REGISTRY_NAMES must be declared)
    try:
        res = _check_manifest_completeness()
        out.add_check("manifest_completeness", res["state"],
                      res["detail"], res.get("error"))
        for _mn in res.get("missing", [])[:10]:
            out.notes.append("manifest missing module: " + _mn)
    except Exception as e:
        out.add_check("manifest_completeness",
                      AssessmentState.BLOCKED.value,
                      "manifest_completeness crashed: " + str(e),
                      str(e))

    # F-01 / ADR-003: legacy stubs must not appear in MODULE_REGISTRY_NAMES
    try:
        res = _check_legacy_stub_not_in_registry()
        out.add_check("legacy_stub_not_in_registry", res["state"],
                      res["detail"], res.get("error"))
        for _v in res.get("violations", [])[:10]:
            out.notes.append(
                "legacy stub in registry: {} (role={})".format(
                    _v.get("module"), _v.get("declared_role")))
    except Exception as e:
        out.add_check("legacy_stub_not_in_registry",
                      AssessmentState.BLOCKED.value,
                      "legacy_stub_not_in_registry crashed: " + str(e),
                      str(e))

    # app7: industry profile sanity (F-WEIGHT-01 defense-in-depth)
    try:
        res = _check_industry_profiles_sanity()
        out.add_check("industry_profiles_sanity", res["state"],
                      res["detail"], res.get("error"))
        for _ip_bad in res.get("invalid_profiles", [])[:5]:
            out.notes.append(
                "industry profile invalid: {} — {}".format(
                    _ip_bad.get("industry"),
                    _ip_bad.get("errors", _ip_bad.get("error"))))
    except Exception as e:
        out.add_check("industry_profiles_sanity",
                      AssessmentState.BLOCKED.value,
                      "industry_profiles_sanity crashed: " + str(e),
                      str(e))

    out.finalize()
    return out


def assert_preflight_or_raise():
    result = run_preflight()
    if result.status != AssessmentState.PASS.value:
        raise RuntimeError(
            "SYSTEM_PREFLIGHT_FAILED (status=" + result.status + "): " +
            "failed=" + str(result.failed_checks) +
            ", blocked=" + str(result.blocked_checks) +
            ", not_assessed=" + str(result.not_assessed_checks)
        )


__all__ = [
    "MODULE_VERSION", "SCHEMA_VERSION",
    "PreflightResult", "run_preflight", "assert_preflight_or_raise",
]
