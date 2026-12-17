"""
universe_snapshot.py — Universe Snapshot Writer (standalone)

Authority: FIS_OWNER_DECISION_RECORD_2026-11-16
Design spec: UNIVERSE_SNAPSHOT_DESIGN v1.1.0 (R1.4B2.5)
Created: app_p_2026_11_16_p27b

Purpose:
    Persist an immutable universe snapshot per analysis run.
    Enables rank/percentile reproducibility across periods.

Guarantees:
    - Immutable: existing snapshot file is never overwritten
    - Traceable: SHA16 and SHA256 of payload recorded
    - Deterministic: snapshot_id computed from canonical payload
    - Complete: all excluded symbols with validated reasons

Constraints:
    - Snapshot serialization and integrity use Python standard library
    - Runtime integration reads version/weight metadata from FIS modules
    - Sorted members and per-member hashes support deterministic identity

Integration (R1.4B2.5):
    - Called from orchestrator.analyze_portfolio_with_peer()
    - Shared universe_run_id is created before batch analysis
    - Per-member input_hash, calculation_id and output_hash are persisted
    - Trend AI / Summary cross-workflow identity remains a separate integration item
"""

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

MODULE_VERSION = "v1.1.0-R1.4B2.5-SHARED-RUN-ID-HASHES"
SCHEMA_VERSION = "universe_snapshot/v1"
SPEC_VERSION = "UNIVERSE_SNAPSHOT_DESIGN v1.1.0"
INTEGRITY_VERSION = "snapshot-integrity/v1"

VALID_EXCLUSION_REASONS = frozenset({
    "insufficient_data",
    "not_in_industry",
    "delisted",
    "suspended",
    "owner_excluded",
    "peer_engine_rejected",
})


_MONTHLY_PERIOD_RE = re.compile(r"^M(?:[1-9][0-9]{0,2})?$")


def _symbol_identity(value):
    """Canonical identity for duplicate detection; preserve display symbol."""
    if not isinstance(value, str):
        return None
    value = unicodedata.normalize("NFKC", value).strip()
    return value.casefold() if value else None


def _is_valid_financial_period(value):
    """Accept generic M as a standalone period identity, or ordinal M1..M999.

    Bare M is valid for one explicitly identified analysis period; it is not
    an ordinal and must never be mixed with M1..M999 in one time series.
    """
    return isinstance(value, str) and _MONTHLY_PERIOD_RE.fullmatch(value) is not None


@contextmanager
def _interprocess_lock(lock_path):
    """Cross-process exclusive lock using only the Python standard library."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            if handle.read(1) == b"":
                handle.seek(0)
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _canonical_integrity_bytes(payload):
    """Canonical bytes for integrity verification; excludes only integrity itself."""
    body = dict(payload)
    body.pop("integrity", None)
    return json.dumps(body, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _fsync_directory(directory):
    """Best-effort directory fsync after atomic rename (POSIX)."""
    if os.name == "nt":
        return
    fd = None
    try:
        fd = os.open(str(directory), os.O_RDONLY)
        os.fsync(fd)
    except OSError:
        pass
    finally:
        if fd is not None:
            os.close(fd)


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _sha16_bytes(data):
    return hashlib.sha256(data).hexdigest()[:16]


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


class UniverseSnapshotError(Exception):
    """Raised when snapshot cannot be created or read."""


class UniverseSnapshotWriter:
    """Immutable universe snapshot writer."""

    def __init__(self, base_dir=None):
        self.base_dir = Path(base_dir) if base_dir else Path(".")

    def _compute_snapshot_id(self, payload):
        """Deterministic ID from canonical payload (excludes produced_at)."""
        canonical = {
            "universe_id": payload["universe_id"],
            "snapshot_as_of": payload["snapshot_as_of"],
            "financial_period": payload["financial_period"],
            "universe_members": sorted(
                [{
                    "symbol": m["symbol"],
                    "input_hash": m.get("input_hash"),
                    "calculation_id": m.get("calculation_id"),
                    "output_hash": m.get("output_hash"),
                    "config_hash": m.get("config_hash"),
                    "trace_id": m.get("trace_id"),
                    "system_build_id": m.get("system_build_id"),
                } for m in payload["universe_members"]],
                key=lambda item: item["symbol"],
            ),
            "excluded_symbols": sorted(
                [x["symbol"] for x in payload["excluded_symbols"]]
            ),
        }
        json_bytes = json.dumps(
            canonical, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return "usnap_" + _sha16_bytes(json_bytes)

    def _validate_member(self, m):
        if not isinstance(m, dict):
            raise UniverseSnapshotError("member must be dict")
        if "symbol" not in m or not isinstance(m["symbol"], str):
            raise UniverseSnapshotError("member missing string 'symbol'")
        if not _symbol_identity(m["symbol"]):
            raise UniverseSnapshotError("member 'symbol' is empty")
        if m["symbol"] != m["symbol"].strip():
            raise UniverseSnapshotError("member 'symbol' has surrounding whitespace")

    def _validate_exclusion(self, x):
        if not isinstance(x, dict):
            raise UniverseSnapshotError("exclusion must be dict")
        if "symbol" not in x or not isinstance(x["symbol"], str):
            raise UniverseSnapshotError("exclusion missing string 'symbol'")
        if not _symbol_identity(x["symbol"]):
            raise UniverseSnapshotError("exclusion 'symbol' is empty")
        if x["symbol"] != x["symbol"].strip():
            raise UniverseSnapshotError("exclusion 'symbol' has surrounding whitespace")
        if "reason" not in x:
            raise UniverseSnapshotError("exclusion missing 'reason'")
        if x["reason"] not in VALID_EXCLUSION_REASONS:
            raise UniverseSnapshotError(
                "invalid exclusion reason: " + repr(x["reason"])
            )

    def write(
        self,
        universe_id,
        snapshot_as_of,
        financial_period,
        members,
        excluded,
        industry,
        data_version,
        weight_version,
        selection_engine_version,
        run_id,
    ):
        """Write immutable snapshot. Returns dict with success/error."""
        if not universe_id:
            return self._err("universe_id required")
        if not snapshot_as_of:
            return self._err("snapshot_as_of required")
        if not _is_valid_financial_period(financial_period):
            return self._err(
                "financial_period must be M (standalone) or an exact ordinal M1..M999"
            )
        if not isinstance(members, list):
            return self._err("members must be list")
        if not isinstance(excluded, list):
            return self._err("excluded must be list")
        if not run_id:
            return self._err("run_id required")

        for m in members:
            try:
                self._validate_member(m)
            except UniverseSnapshotError as e:
                return self._err(str(e))
        for x in excluded:
            try:
                self._validate_exclusion(x)
            except UniverseSnapshotError as e:
                return self._err(str(e))

        member_ids = [_symbol_identity(m["symbol"]) for m in members]
        excluded_ids = [_symbol_identity(x["symbol"]) for x in excluded]
        if len(member_ids) != len(set(member_ids)):
            return self._err("duplicate member symbol identity")
        if len(excluded_ids) != len(set(excluded_ids)):
            return self._err("duplicate excluded symbol identity")
        overlap = set(member_ids) & set(excluded_ids)
        if overlap:
            return self._err("symbol cannot be both member and excluded: " + ", ".join(sorted(overlap)))

        payload = {
            "schema_version": SCHEMA_VERSION,
            "spec_version": SPEC_VERSION,
            "universe_id": universe_id,
            "snapshot_as_of": snapshot_as_of,
            "financial_period": financial_period,
            "universe_members": sorted(
                members, key=lambda m: m["symbol"]
            ),
            "excluded_symbols": sorted(
                excluded, key=lambda x: x["symbol"]
            ),
            "industry": industry,
            "data_version": data_version,
            "weight_version": weight_version,
            "selection_engine_version": selection_engine_version,
            "run_id": run_id,
            "produced_by": "universe_snapshot.py " + MODULE_VERSION,
            "produced_at": _now_iso(),
        }

        snapshot_id = self._compute_snapshot_id(payload)
        payload["snapshot_id"] = snapshot_id

        safe_as_of = (
            snapshot_as_of.replace(":", "").replace("-", "")[:15]
        )
        filename = (
            "universe_snapshot_"
            + snapshot_id
            + "_"
            + safe_as_of
            + ".json"
        )
        filepath = self.base_dir / filename

        self.base_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.base_dir / ".universe_snapshot.lock"
        tmp_path = None
        try:
            with _interprocess_lock(lock_path):
                # Re-check under the inter-process lock: immutable IDs must never race.
                if filepath.exists():
                    return self._err(
                        "snapshot already exists (immutability)",
                        snapshot_id=snapshot_id,
                    )

                integrity_digest = hashlib.sha256(
                    _canonical_integrity_bytes(payload)
                ).hexdigest()
                payload["integrity"] = {
                    "schema": INTEGRITY_VERSION,
                    "algorithm": "sha256",
                    "digest": integrity_digest,
                }
                json_bytes = json.dumps(
                    payload, indent=2, ensure_ascii=False
                ).encode("utf-8")

                # Unique same-directory temp file + flush/fsync + atomic replace.
                fd, tmp_name = tempfile.mkstemp(
                    prefix="." + filename + ".", suffix=".tmp",
                    dir=str(self.base_dir)
                )
                tmp_path = Path(tmp_name)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(json_bytes)
                    stream.flush()
                    os.fsync(stream.fileno())
                if filepath.exists():
                    return self._err(
                        "snapshot appeared before atomic commit",
                        snapshot_id=snapshot_id,
                    )
                os.replace(str(tmp_path), str(filepath))
                tmp_path = None
                _fsync_directory(self.base_dir)
        except Exception as e:
            return self._err("write failed: " + str(e))
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

        return {
            "success": True,
            "snapshot_id": snapshot_id,
            "universe_id": universe_id,
            "financial_period": financial_period,
            "run_id": run_id,
            "member_count": len(members),
            "path": str(filepath),
            "filename": filename,
            "sha16": _sha16_bytes(json_bytes),
            "sha256": _sha256_bytes(json_bytes),
            "size": len(json_bytes),
            "error": None,
        }

    @staticmethod
    def _err(msg, snapshot_id=None):
        return {
            "success": False,
            "snapshot_id": snapshot_id,
            "path": None,
            "error": msg,
        }


def read_snapshot(path):
    """Read a snapshot file. Raises UniverseSnapshotError on invalid."""
    p = Path(path)
    if not p.exists():
        raise UniverseSnapshotError("snapshot not found: " + str(p))
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise UniverseSnapshotError("corrupt snapshot: " + str(e))
    if not isinstance(data, dict):
        raise UniverseSnapshotError("snapshot root must be an object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise UniverseSnapshotError(
            "schema mismatch: expected "
            + SCHEMA_VERSION
            + ", got "
            + str(data.get("schema_version"))
        )
    integrity = data.get("integrity")
    if integrity is not None:
        if (not isinstance(integrity, dict)
                or integrity.get("schema") != INTEGRITY_VERSION
                or integrity.get("algorithm") != "sha256"
                or not isinstance(integrity.get("digest"), str)):
            raise UniverseSnapshotError("invalid snapshot integrity metadata")
        actual = hashlib.sha256(_canonical_integrity_bytes(data)).hexdigest()
        if actual != integrity["digest"]:
            raise UniverseSnapshotError("snapshot integrity check failed")
    # Structural checks prevent malformed snapshots from being treated as valid.
    if not _is_valid_financial_period(data.get("financial_period")):
        raise UniverseSnapshotError("invalid financial_period in snapshot")
    if not isinstance(data.get("universe_members"), list) or not isinstance(data.get("excluded_symbols"), list):
        raise UniverseSnapshotError("snapshot member collections must be lists")
    if data.get("spec_version") == SPEC_VERSION:
        expected_snapshot_id = UniverseSnapshotWriter()._compute_snapshot_id(data)
        if data.get("snapshot_id") != expected_snapshot_id:
            raise UniverseSnapshotError("snapshot_id does not match canonical member provenance")
    return data


def attach_universe_snapshot_provenance(results, snapshot_result):
    """Attach immutable-universe provenance to result, peer and selection blocks.

    This is an additive projection only: it never changes scores, ranks,
    recommendations, or the source records used to calculate them. A failed
    snapshot is represented explicitly and never receives a fabricated ID.
    """
    if not isinstance(results, list):
        return 0
    snap = snapshot_result if isinstance(snapshot_result, dict) else {}
    success = bool(snap.get("success") and snap.get("snapshot_id")
                   and snap.get("universe_id"))
    common = {
        "status": "persisted" if success else "blocked",
        "snapshot_id": snap.get("snapshot_id") if success else None,
        "universe_id": snap.get("universe_id") if success else None,
        "financial_period": snap.get("financial_period") if success else None,
        "run_id": snap.get("run_id") if success else None,
        "universe_run_id": snap.get("run_id") if success else None,
        "member_count": snap.get("member_count") if success else None,
        "path": snap.get("path") if success else None,
        "error": None if success else (snap.get("error") or "snapshot_not_created"),
        "ranking_provenance_status": (
            "SNAPSHOT_BACKED" if success else "UNVERIFIED_INPUT_BATCH"
        ),
    }
    attached = 0
    for row in results:
        if not isinstance(row, dict):
            continue
        row["universe_snapshot"] = dict(common)
        if success:
            row["universe_run_id"] = common["universe_run_id"]
        for block_name in ("peer_diagnostic", "selection"):
            block = row.get(block_name)
            if isinstance(block, dict):
                block["universe_run_id"] = row.get("universe_run_id") or common["universe_run_id"]
                block["universe_snapshot_id"] = common["snapshot_id"]
                block["universe_id"] = common["universe_id"]
                block["ranking_provenance_status"] = common[
                    "ranking_provenance_status"
                ]
        attached += 1
    return attached


__all__ = [
    "UniverseSnapshotWriter",
    "attach_universe_snapshot_provenance",
    "UniverseSnapshotError",
    "read_snapshot",
    "MODULE_VERSION",
    "SCHEMA_VERSION",
    "SPEC_VERSION",
    "INTEGRITY_VERSION",
    "VALID_EXCLUSION_REASONS",
]


def _compute_weight_version():
    """Compute deterministic sha16 of module weights (B3-a fix).

    Reads from core_base.DEFAULT_CONFIG.weights.base_weights, sorted by key.
    Returns 'wv_<sha16>' or 'wv_unavailable' on failure.

    This replaces the placeholder 'v0_PLACEHOLDER_PENDING_WEIGHT_RECONCILIATION'
    from P27d. Every snapshot written after P28a will carry a real
    weight_version that can be audited.
    """
    try:
        from core_base import DEFAULT_CONFIG
        cfg = DEFAULT_CONFIG
        if hasattr(cfg, "to_dict"):
            cfg = cfg.to_dict()
        elif hasattr(cfg, "__dict__") and not isinstance(cfg, dict):
            cfg = vars(cfg)

        weights = None
        if isinstance(cfg, dict):
            w = cfg.get("weights")
            if isinstance(w, dict):
                weights = w.get("base_weights") or w.get("base_weights_shadow")
        if not isinstance(weights, dict):
            return "wv_unavailable"

        canonical = json.dumps(weights, sort_keys=True,
                               separators=(",", ":")).encode("utf-8")
        return "wv_" + hashlib.sha256(canonical).hexdigest()[:16]
    except Exception:
        return "wv_unavailable"


def _extract_financial_period(valid_results):
    """Return one unambiguous, contract-valid M or M1..M999 period.

    Every accepted result must carry an explicit period identity. A report
    timestamp is never used as a substitute. Missing, malformed, or mixed
    periods fail closed via explicit sentinel values consumed by the caller.
    """
    if not isinstance(valid_results, list) or not valid_results:
        return "M?_UNRESOLVED"

    observed = []
    for result in valid_results:
        if not isinstance(result, dict):
            return "M?_UNRESOLVED"
        metadata = result.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}

        candidates = []
        input_data = result.get("input_data")
        input_data = input_data if isinstance(input_data, dict) else {}
        period_identity = input_data.get("period_identity")
        period_identity = period_identity if isinstance(period_identity, dict) else {}
        # Canonical output artifacts retain the user's period under
        # input_data.period_key. Read it as an explicit source identity;
        # never infer a period from analysis_date/report timestamps.
        for source in (metadata, result, input_data, period_identity):
            for key in ("period_key", "period_label"):
                value = source.get(key)
                if value is not None and value != "":
                    if not _is_valid_financial_period(value):
                        return "M?_UNRESOLVED"
                    candidates.append(value)

        if not candidates or len(set(candidates)) != 1:
            return "M?_UNRESOLVED"
        observed.append(candidates[0])

    if len(set(observed)) != 1:
        return "M?_MIXED"
    return observed[0]


def write_from_orchestrator_results(valid_results, all_results=None):
    """Extract and write universe snapshot from orchestrator results.

    Uses explicit, contract-valid period identity from each result.
    Missing or mixed financial periods fail closed; report timestamps are
    never substituted. weight_version is computed from core_base weights
    via _compute_weight_version() (S5-FIND-04b RESOLVED in P28a).
    """
    from datetime import datetime as _dt, timezone as _tz

    if not isinstance(valid_results, list) or not valid_results:
        return {"success": False, "error": "empty_or_invalid_valid_results"}

    symbols = []
    symbol_identities = []
    industries = set()
    for index, r in enumerate(valid_results):
        if not isinstance(r, dict):
            return {"success": False, "error": "invalid_result_record", "index": index}
        md = r.get("metadata")
        md = md if isinstance(md, dict) else {}
        sym = md.get("symbol") or r.get("symbol")
        identity = _symbol_identity(sym)
        if identity is None:
            return {"success": False, "error": "missing_or_invalid_symbol", "index": index}
        if not isinstance(sym, str) or sym != unicodedata.normalize("NFKC", sym).strip():
            return {"success": False, "error": "noncanonical_symbol_whitespace_or_type", "index": index}
        symbols.append(sym)
        symbol_identities.append(identity)
        # Match PeerEngine's canonical grouping source; metadata.industry is
        # descriptive and must not silently override industry_resolution.
        ind_res = r.get("industry_resolution")
        ind_key = None
        if isinstance(ind_res, dict) and ind_res.get("source") in (
            "industry", "industry_shrinkage", "industry_shrinkage_fallback"
        ):
            _candidate = ind_res.get("industry_key")
            if isinstance(_candidate, str) and _candidate.strip():
                ind_key = _candidate.strip()
        if ind_key:
            industries.add(ind_key)

    if len(symbol_identities) != len(set(symbol_identities)):
        duplicates = sorted(
            identity for identity in set(symbol_identities)
            if symbol_identities.count(identity) > 1
        )
        return {"success": False, "error": "duplicate_symbol_identity", "duplicate_symbols": duplicates}

    sorted_syms = sorted(symbols)
    financial_period = _extract_financial_period(valid_results)
    if not _is_valid_financial_period(financial_period):
        return {
            "success": False,
            "error": "financial_period_unresolved_or_mixed",
            "financial_period": financial_period,
        }
    canonical = ",".join(sorted_syms).encode("utf-8")
    universe_id = "usnap_" + hashlib.sha256(canonical).hexdigest()[:16]

    config_hashes = []
    run_ids = []
    missing_run_symbols = []
    member_provenance = {}
    missing_provenance_symbols = []
    for r in valid_results:
        md = r.get("metadata")
        md = md if isinstance(md, dict) else {}
        runtime_evidence = r.get("runtime_evidence")
        runtime_evidence = runtime_evidence if isinstance(runtime_evidence, dict) else {}
        runtime_manifest = r.get("runtime_manifest")
        runtime_manifest = runtime_manifest if isinstance(runtime_manifest, dict) else {}
        proof_chain = r.get("proof_chain")
        proof_chain = proof_chain if isinstance(proof_chain, dict) else {}
        proof_output = proof_chain.get("output")
        proof_output = proof_output if isinstance(proof_output, dict) else {}

        h = (md.get("config_hash") or r.get("config_hash")
             or runtime_manifest.get("config_hash") or runtime_evidence.get("config_hash"))
        if h:
            config_hashes.append(str(h))

        sym = md.get("symbol") or r.get("symbol") or "<unknown>"
        provenance = {
            "input_hash": md.get("input_hash") or runtime_manifest.get("input_hash") or runtime_evidence.get("input_hash"),
            "calculation_id": md.get("calculation_id") or runtime_manifest.get("calculation_id") or runtime_evidence.get("calculation_id"),
            "output_hash": proof_output.get("output_hash"),
            "config_hash": h,
            "trace_id": md.get("trace_id") or runtime_manifest.get("trace_id") or runtime_evidence.get("trace_id"),
            "system_build_id": runtime_manifest.get("system_build_id"),
        }
        if any(not isinstance(value, str) or not value.strip() for value in provenance.values()):
            missing_provenance_symbols.append(str(sym))
        else:
            member_provenance[str(sym)] = provenance

        # Only the explicit batch-level identity is authoritative. A per-stock
        # trace_id/calculation_id/session_id is not a Universe Run ID.
        candidates = [r.get("universe_run_id"), md.get("universe_run_id")]
        candidates.append(runtime_evidence.get("universe_run_id"))
        candidates.append(runtime_manifest.get("universe_run_id"))
        candidates = {str(x).strip() for x in candidates if isinstance(x, str) and x.strip()}
        if len(candidates) > 1:
            return {"success": False, "error": "conflicting_universe_run_identity",
                    "symbol": sym, "universe_run_ids": sorted(candidates)}
        if not candidates:
            missing_run_symbols.append(str(sym))
        else:
            run_ids.append(next(iter(candidates)))

    if len(set(config_hashes)) > 1:
        return {"success": False, "error": "config_hash_mismatch", "config_hashes": sorted(set(config_hashes))}
    if missing_run_symbols:
        return {"success": False, "error": "universe_run_identity_missing",
                "missing_symbols": sorted(missing_run_symbols)}
    if missing_provenance_symbols:
        return {"success": False, "error": "member_calculation_provenance_missing",
                "missing_symbols": sorted(missing_provenance_symbols),
                "required_fields": ["input_hash", "calculation_id", "output_hash", "config_hash", "trace_id", "system_build_id"]}
    if len(set(run_ids)) > 1:
        return {"success": False, "error": "mixed_universe_run_identity",
                "universe_run_ids": sorted(set(run_ids))}

    data_version = config_hashes[0] if config_hashes else "config_hash_unavailable"
    run_id = run_ids[0]

    try:
        from score_selection_engine import MODULE_VERSION as _SEV
        sev = _SEV
    except Exception:
        sev = "unknown"

    members = []
    for sym in sorted_syms:
        ind = None
        ind_source = "missing"
        for r in valid_results:
            md = r.get("metadata")
            md = md if isinstance(md, dict) else {}
            if (md.get("symbol") or r.get("symbol")) == sym:
                ind_res = r.get("industry_resolution")
                if isinstance(ind_res, dict) and ind_res.get("source") in (
                    "industry", "industry_shrinkage", "industry_shrinkage_fallback"
                ):
                    _candidate = ind_res.get("industry_key")
                    if isinstance(_candidate, str) and _candidate.strip():
                        ind = _candidate.strip()
                        ind_source = str(ind_res.get("source"))
                break
        members.append({
            "symbol": sym,
            "industry": str(ind) if ind else "unknown",
            "industry_source": ind_source,
            **member_provenance[sym],
        })

    excluded = []
    if all_results:
        for r in all_results:
            if not isinstance(r, dict):
                continue
            md = r.get("metadata")
            md = md if isinstance(md, dict) else {}
            sym = md.get("symbol") or r.get("symbol")
            if not sym or sym in sorted_syms:
                continue
            status = r.get("status", "unknown")
            reason = ("insufficient_data" if status == "error"
                      else "peer_engine_rejected")
            excluded.append({
                "symbol": sym,
                "reason": reason,
                "excluded_at": _dt.now(_tz.utc).isoformat(),
            })

    writer = UniverseSnapshotWriter(base_dir=".")
    return writer.write(
        universe_id=universe_id,
        snapshot_as_of=_dt.now(_tz.utc).isoformat(),
        financial_period=financial_period,
        members=members,
        excluded=excluded,
        industry=",".join(sorted(industries)) if industries else "unknown",
        data_version=data_version,
        weight_version=_compute_weight_version(),
        selection_engine_version=sev,
        run_id=run_id,
    )
