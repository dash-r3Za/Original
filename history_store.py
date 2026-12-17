# history_store.py (v1.0.0 – Phase 1 Step 1: Snapshot Contract)
"""
HistoryStore for FIS Product Layer — Phase 1 Step 1.

Defines the Snapshot dataclass, validation, and config-identity helper.
See PRODUCT_ARCHITECTURE_v1.md §3, §3.2, §3.7.
"""

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Any

logger = logging.getLogger(__name__)

# app11b_b (import os): module-level os is required by
# _get_db_identity (app11b). The local `import os as _os` inside
# HistoryStore.__init__ remains unchanged.

# app138: patch history
#   v1.0.0  baseline (Phase 1 Snapshot contract)
#   v1.1.0  + app128 (count_snapshots), app129 (list_symbols),
#           app134 (get_period_keys), app135 (get_snapshots_by_symbol)
#   v1.2.0  + SQLite thread-local connection cache fix
#             (module-level _CONN_CACHE → threading.local())
MODULE_VERSION = "v1.5.0-PATCH24"  # Patch15: strict finite score, module, weight and period validation
SNAPSHOT_SCHEMA_VERSION = "snapshot/v1"
STORE_SCHEMA_VERSION = "store/v1"

VALID_PERIOD_TYPES = {"financial_period", "market_snapshot"}
VALID_AUDIT_STATUSES = {"PASS", "WARN", "FAIL", "UNVERIFIED"}
VALID_INDUSTRY_SOURCES = {"user_input", "default", "inferred", "missing"}
VALID_MODULES = ("profitability", "growth", "valuation",
                 "financial_health", "momentum")

# v1.2.0 (2026-10-07): SQLite threading fix.
#
# Root cause: module-level _CONN_CACHE stored connections created in
# one thread, then reused in another. The FIS GUI runs the pipeline
# in a worker thread (gui_analysis._run_portfolio), so the second
# batch (or second period within a trend) hits:
#     sqlite3.ProgrammingError: SQLite objects created in a thread
#     can only be used in that same thread.
#
# Fix: thread-local connection cache. Each thread gets its own
# connection per db_path, preserving the app16 optimization
# (1 connect per thread per db_path) while making cross-thread
# access impossible.
#
# Design:
#   * threading.local() holds {db_path: sqlite3.Connection} per thread.
#   * sqlite3.connect(factory=_CachedConnection) — a Connection
#     subclass whose close() is a no-op. Existing
#     `try/finally: conn.close()` blocks remain harmless.
#   * PRAGMAs run once per thread per db_path.
_CONN_CACHE_LOCK = None
_CONN_CACHE = None

try:
    import threading as _threading_app16
    _CONN_CACHE_LOCK = _threading_app16.Lock()
    _CONN_CACHE = _threading_app16.local()
except Exception:
    _CONN_CACHE_LOCK = None
    _CONN_CACHE = None


class _CachedConnection(sqlite3.Connection):
    """v1.2.0: sqlite3.Connection subclass with a no-op close().

    Safe because the connection is cached per-thread and lives for
    the thread's lifetime. Explicit teardown via
    close_all_cached_connections() (current thread only).
    """
    def close(self):
        pass


def _make_conn(key):
    """Create a new sqlite3.Connection with canonical PRAGMAs."""
    conn = sqlite3.connect(key, timeout=10.0, factory=_CachedConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _get_cached_conn(db_path):
    """v1.2.0: thread-local connection cache.

    Returns a sqlite3.Connection owned by the calling thread.
    """
    if _CONN_CACHE is None:
        return _make_conn(str(db_path))
    key = str(db_path)
    if not hasattr(_CONN_CACHE, "connections"):
        _CONN_CACHE.connections = {}
    cache = _CONN_CACHE.connections
    if key in cache:
        return cache[key]
    if _CONN_CACHE_LOCK is not None:
        with _CONN_CACHE_LOCK:
            if key in cache:
                return cache[key]
            conn = _make_conn(key)
            cache[key] = conn
            return conn
    conn = _make_conn(key)
    cache[key] = conn
    return conn


def close_all_cached_connections():
    """v1.2.0: close all cached connections for the CURRENT thread.

    Connections owned by other threads are not closed here; they
    are garbage-collected when their thread exits.
    """
    if _CONN_CACHE is None:
        return
    if not hasattr(_CONN_CACHE, "connections"):
        return
    for key, conn in list(_CONN_CACHE.connections.items()):
        try:
            sqlite3.Connection.close(conn)
        except Exception:
            pass
        _CONN_CACHE.connections.pop(key, None)




def _period_key_to_sequence(period_key, period_type="financial_period"):
    """Phase 1 A-02 + F-176 (2026-11-01): integer sequence for a period_key.

    M<n>  -> int(n)                 (M1 = 1; M100 = 100; M999 = 999)
    M0n   -> int(n)                 (M01..M09 legacy padded -> 1..9)
    M00   -> 0                      (sentinel; unassigned)
    Wnn/Onn                         (REMOVED in F-176; no longer accepted)
    YYYYQn / YYYYHn / YYYY-MM-DD    (legacy migration, unchanged)
    else  -> 0
    Never raises.
    """
    if not isinstance(period_key, str) or not period_key:
        return 0
    pk = period_key.strip()
    if pk == "M00":
        return 0
    m = re.match(r"^M([1-9]\d{0,2})$", pk)
    if m:
        return int(m.group(1))
    m = re.match(r"^M0([1-9])$", pk)
    if m:
        return int(m.group(1))
    m = re.match(r"^(\d{4})Q([1-4])$", pk)
    if m:
        return int(m.group(1)) * 4 + int(m.group(2))
    m = re.match(r"^(\d{4})H([1-2])$", pk)
    if m:
        return int(m.group(1)) * 2 + int(m.group(2))
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", pk)
    if m:
        try:
            # app322 (2026-10-16): return epoch ms UTC to match the
            # timestamp-legacy scale (~1.79e12). Previously returned
            # date.toordinal() (~7.4e5), a 7-order-of-magnitude
            # inconsistency that made ORDER BY non-deterministic
            # when mixing date and timestamp rows.
            from datetime import datetime as _dt322, timezone as _tz322
            d = _dt322(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                       tzinfo=_tz322.utc)
            return int(d.timestamp()) * 1000
        except Exception:
            return 0
    # app350: legacy timestamp format "YYYY-MM-DD_HHMMSS_micro"
    # e.g. "2026-10-03_182841_607430" — pre-A-12 era rows.
    m = re.match(
        r"^(\d{4})-(\d{2})-(\d{2})_(\d{2})(\d{2})(\d{2})_(\d+)$",
        pk,
    )
    if m:
        try:
            from datetime import datetime as _dt
            _t = _dt(int(m.group(1)), int(m.group(2)),
                     int(m.group(3)), int(m.group(4)),
                     int(m.group(5)), int(m.group(6)))
            # Scale to keep tiny values small; use msec since epoch
            return int(_t.timestamp()) * 1000 + int(m.group(7)) // 1000
        except Exception:
            return 0
    return 0


@dataclass
class Snapshot:
    # --- Identity (required) ---
    snapshot_id: str
    symbol: str
    period_type: str
    period_key: str
    # A-02: integer sequence for deterministic ordering.
    period_sequence: int = 0

    # --- Period ---
    # D-09 (2026-11-01): period_end has NO authoritative source in the
    # current pipeline (no field in RawStockData / DerivedMetrics /
    # AnalysisResult). It defaults to None and is stored as NULL.
    # Rows with NULL period_end MUST remain valid (audit_status stays
    # UNVERIFIED). Do NOT fabricate a date from period_key (Mnn).
    # validate_snapshot does NOT enforce a non-null value.
    period_end: Optional[str] = None
    schema_version: str = SNAPSHOT_SCHEMA_VERSION

    # --- Score & Modules ---
    final_score: float = 0.0
    final_score_raw: float = 0.0
    module_scores: Dict[str, float] = field(default_factory=dict)
    weights_effective: Dict[str, float] = field(default_factory=dict)
    weight_regime_profile: Optional[str] = None

    # --- Industry ---
    industry_key: Optional[str] = None
    industry_source: str = "missing"
    industry_profile_hash: Optional[str] = None

    # --- Global Rank ---
    global_universe_id: Optional[str] = None
    global_universe_size: Optional[int] = None
    global_rank: Optional[int] = None
    global_percentile: Optional[float] = None

    # --- Sector Rank ---
    sector_universe_id: Optional[str] = None
    sector_universe_size: Optional[int] = None
    sector_rank: Optional[int] = None
    sector_percentile: Optional[float] = None

    # --- Lineage ---
    config_hash: str = ""
    weight_regime_hash: str = ""
    code_version: str = ""
    model_version: str = ""  # app4: model identity (SYSTEM_BUILD_ID)
    # app25 (F-176 D4=C): True when this row's model_version was
    # NULL in the DB (pre-app4) or explicitly the legacy sentinel.
    # Distinguishes 'model identity unknown' from 'model==code_version'.
    legacy_pre_app4: bool = False
    session_id: str = ""
    run_id: str = ""
    created_at: str = ""

    # --- Audit ---
    audit_status: str = "UNVERIFIED"
    audit_warnings: List[str] = field(default_factory=list)
    audit_errors: List[str] = field(default_factory=list)

    # --- Supersession ---
    supersedes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def validate_snapshot(s: Snapshot) -> List[str]:
    errors: List[str] = []
    if not s.snapshot_id:
        errors.append("snapshot_id required")
    if not s.symbol or not isinstance(s.symbol, str):
        errors.append("symbol required (str)")
    elif s.symbol != s.symbol.upper():
        errors.append(f"symbol must be uppercase: {s.symbol!r}")
    if s.period_type not in VALID_PERIOD_TYPES:
        errors.append(f"invalid period_type: {s.period_type!r}")
    if not s.period_key or not isinstance(s.period_key, str):
        errors.append("period_key required")
    elif s.period_type == "financial_period":
        # MONTHLY_ORDINAL_PERIOD_CONTRACT is the sole authority for
        # financial-period ordering. Legacy timestamp/quarter/week labels
        # remain readable from historical databases, but new financial
        # snapshots must use canonical M1..M999 (no padding, no M00).
        if not re.fullmatch(r"M(?:[1-9][0-9]{0,2})?", s.period_key):
            errors.append(
                "financial_period must be canonical MONTHLY_ORDINAL M1..M999"
            )
    if s.schema_version != SNAPSHOT_SCHEMA_VERSION:
        errors.append(f"schema_version mismatch: {s.schema_version!r}")

    if isinstance(s.final_score, bool) or not isinstance(s.final_score, (int, float)):
        errors.append("final_score must be a non-boolean number")
    elif not math.isfinite(float(s.final_score)):
        errors.append("final_score must be finite")
    elif not (0.0 <= s.final_score <= 100.0):
        errors.append(f"final_score out of range: {s.final_score}")
    if isinstance(s.final_score_raw, bool) or not isinstance(s.final_score_raw, (int, float)):
        errors.append("final_score_raw must be a non-boolean number")
    elif not math.isfinite(float(s.final_score_raw)):
        errors.append("final_score_raw must be finite")

    if not isinstance(s.module_scores, dict) or not s.module_scores:
        errors.append("module_scores required (non-empty dict)")
    else:
        missing = [m for m in VALID_MODULES if m not in s.module_scores]
        if missing:
            errors.append(f"module_scores missing keys: {missing}")
        invalid_modules = [k for k, v in s.module_scores.items()
                           if isinstance(v, bool)
                           or not isinstance(v, (int, float))
                           or not math.isfinite(float(v))
                           or not 0.0 <= float(v) <= 100.0]
        if invalid_modules:
            errors.append(f"module_scores contains invalid values: {invalid_modules}")

    if not isinstance(s.weights_effective, dict) or not s.weights_effective:
        errors.append("weights_effective required (non-empty dict)")
    else:
        invalid_weights = [k for k, v in s.weights_effective.items()
                           if isinstance(v, bool)
                           or not isinstance(v, (int, float))
                           or not math.isfinite(float(v))
                           or float(v) < 0.0]
        if invalid_weights:
            errors.append(f"weights_effective contains invalid values: {invalid_weights}")
        else:
            total = sum(float(v) for v in s.weights_effective.values())
            if abs(total - 1.0) > 0.01:
                errors.append(f"weights_effective sum != 1.0: {total}")

    if s.industry_source not in VALID_INDUSTRY_SOURCES:
        errors.append(f"invalid industry_source: {s.industry_source!r}")

    for name, p in (("global_percentile", s.global_percentile),
                    ("sector_percentile", s.sector_percentile)):
        if p is not None:
            if not isinstance(p, (int, float)) or not (0.0 <= p <= 1.0):
                errors.append(f"{name} out of range: {p}")

    if s.audit_status not in VALID_AUDIT_STATUSES:
        errors.append(f"invalid audit_status: {s.audit_status!r}")

    for fname in ("config_hash", "weight_regime_hash", "code_version",
                  "session_id", "run_id", "created_at"):
        if not getattr(s, fname):
            errors.append(f"{fname} required")

    return errors


def make_config_identity(config_hash: str,
                         weight_regime_hash: str,
                         industry_profile_hash: Optional[str]) -> str:
    parts = [str(config_hash or ""),
             str(weight_regime_hash or ""),
             str(industry_profile_hash or "")]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


# === app11b (schema-init cache) ===
# Module-level cache: db_path -> identity. Populated after successful
# schema init. Consulted (and verified) before re-running executescript.
#
# v1.2.0: the cache stores immutable tuples (identity hashes), which
# are safe to read from any thread. The write path is serialized by
# the module-level _CONN_CACHE_LOCK to prevent a thread seeing a
# partially-populated dict entry.
_HISTORY_STORE_SCHEMA_CACHE = {}


def _get_db_identity(db_path):
    """Return an identity token for a DB file.

    Prefers inode on POSIX (Android, Linux, macOS). Falls back to
    (mtime_ns, size). Returns None if file doesn't exist.

    Contract:
      - Returns a hashable tuple on success.
      - Returns None when the file is absent or stat fails.
      - Distinguishes a file replaced via delete+recreate (inode
        changes) from a file merely modified (inode unchanged).
    """
    try:
        _st = os.stat(db_path)
    except OSError:
        return None
    _ino = getattr(_st, "st_ino", None)
    if _ino is not None and _ino != 0:
        return ("inode", _st.st_dev, _ino)
    return ("mtime_size", _st.st_mtime_ns, _st.st_size)


# === SQLITE SCHEMA ===
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id            TEXT PRIMARY KEY,
    symbol                 TEXT NOT NULL,
    period_type            TEXT NOT NULL,
    period_key             TEXT NOT NULL,
    period_sequence        INTEGER,
    period_end             TEXT,
    schema_version         TEXT NOT NULL,
    final_score            REAL NOT NULL,
    final_score_raw        REAL NOT NULL,
    module_scores_json     TEXT NOT NULL,
    weights_json           TEXT NOT NULL,
    weight_regime_profile  TEXT,
    industry_key           TEXT,
    industry_source        TEXT NOT NULL,
    industry_profile_hash  TEXT,
    global_universe_id     TEXT,
    global_universe_size   INTEGER,
    global_rank            INTEGER,
    global_percentile      REAL,
    sector_universe_id     TEXT,
    sector_universe_size   INTEGER,
    sector_rank            INTEGER,
    sector_percentile      REAL,
    config_hash            TEXT NOT NULL,
    weight_regime_hash     TEXT NOT NULL,
    code_version           TEXT NOT NULL,
    model_version          TEXT,  -- app4: SYSTEM_BUILD_ID; NULL pre-app4
    session_id             TEXT NOT NULL,
    run_id                 TEXT NOT NULL,
    created_at             TEXT NOT NULL,
    audit_status           TEXT NOT NULL,
    audit_warnings_json    TEXT,
    audit_errors_json      TEXT,
    supersedes             TEXT,
    UNIQUE(symbol, period_key, config_hash,
           weight_regime_hash, industry_profile_hash)
);

CREATE TABLE IF NOT EXISTS snapshot_revisions (
    revision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    period_key TEXT NOT NULL,
    model_version TEXT,
    archived_at TEXT NOT NULL,
    archive_reason TEXT NOT NULL,
    snapshot_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshot_revisions_symbol_period
    ON snapshot_revisions(symbol, period_key, archived_at);

CREATE INDEX IF NOT EXISTS idx_sym_period
    ON snapshots(symbol, period_key);
CREATE INDEX IF NOT EXISTS idx_batch
    ON snapshots(period_key, global_universe_id);
CREATE INDEX IF NOT EXISTS idx_industry
    ON snapshots(industry_key, period_key);

CREATE TABLE IF NOT EXISTS batches (
    batch_id        TEXT PRIMARY KEY,
    period_key      TEXT NOT NULL,
    universe_id     TEXT NOT NULL,
    universe_type   TEXT,
    universe_size   INTEGER,
    created_at      TEXT,
    config_hash     TEXT,
    UNIQUE(period_key, universe_id)
);

CREATE INDEX IF NOT EXISTS idx_batch_universe
    ON batches(period_key, universe_id);

CREATE TABLE IF NOT EXISTS decision_hysteresis (
    symbol              TEXT PRIMARY KEY,
    last_state          TEXT NOT NULL,
    confirmations       INTEGER NOT NULL DEFAULT 0,
    last_period_key     TEXT,
    updated_at          TEXT NOT NULL
);
"""


class HistoryStore:
    """Phase 1 Step 2: SQLite-backed history store."""

    def __init__(self, db_path: Optional[str] = None):
        import os as _os
        if db_path is None:
            db_path = _os.environ.get("FIS_HISTORY_DB", "fis_history.db")
        self.db_path = db_path
        self._init_schema()

    def _connect(self):
        # app16 (connection cache): delegate to module-level cache.
        # All existing `try/finally: conn.close()` blocks in this class
        # become no-ops via _CachedConnection.close().
        return _get_cached_conn(self.db_path)

    def _init_schema(self):
        # app11b / app11b_c (schema-init cache): skip the expensive
        # executescript(CREATE TABLE IF NOT EXISTS ...) when we already
        # initialized the schema for this exact database file in this
        # process.
        #
        # Safety guarantees:
        #   1. Cache key = (db_path, identity). Identity = inode on
        #      POSIX (Android/Linux), else (mtime_ns, size). When the
        #      DB file is deleted+recreated, identity changes -> cache
        #      miss -> full re-init.
        #   2. Fast path returns immediately on cache hit. No SQLite
        #      round-trip. (app11b_c: removed the SELECT 1 verify
        #      which added a full connect+execute+close per call,
        #      costing more than the executescript it aimed to avoid.)
        #   3. If a downstream caller drops the snapshots table, the
        #      next write_snapshot() will fail loudly with sqlite3
        #      OperationalError (not silent corruption). To force
        #      re-init, clear the cache manually:
        #          _HISTORY_STORE_SCHEMA_CACHE.pop(db_path, None)
        _key = str(self.db_path)
        _identity = _get_db_identity(self.db_path)

        if (_identity is not None
                and _HISTORY_STORE_SCHEMA_CACHE.get(_key) == _identity):
            return

        # Full init
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA_SQL)
            conn.commit()
            self._ensure_period_sequence_column(conn)
            self._ensure_model_version_column(conn)  # app4
        finally:
            conn.close()

        _new_identity = _get_db_identity(self.db_path)
        if _new_identity is not None:
            _HISTORY_STORE_SCHEMA_CACHE[_key] = _new_identity

    def _ensure_period_sequence_column(self, conn):
        """A-02: idempotent migration. Add period_sequence if missing,
        backfill existing rows. Never raises."""
        try:
            cur = conn.execute("PRAGMA table_info(snapshots)")
            cols = [r[1] for r in cur.fetchall()]
            if "period_sequence" in cols:
                return
            conn.execute(
                "ALTER TABLE snapshots ADD COLUMN period_sequence INTEGER"
            )
            cur = conn.execute(
                "SELECT snapshot_id, period_key, period_type "
                "FROM snapshots WHERE period_sequence IS NULL"
            )
            rows = cur.fetchall()
            for r in rows:
                seq = _period_key_to_sequence(
                    r[1], r[2] or "financial_period")
                conn.execute(
                    "UPDATE snapshots SET period_sequence=? "
                    "WHERE snapshot_id=?", (seq, r[0]))
            conn.commit()
        except Exception as _e_seq8:
            # F-35 (app8): surface migration failure instead of
            # silent swallow.
            try:
                import logging as _lg8
                _lg8.getLogger(__name__).warning(
                    "history_store: period_sequence migration failed: "
                    "%s: %s", type(_e_seq8).__name__, _e_seq8,
                )
            except Exception:
                pass

    def _ensure_model_version_column(self, conn):
        """app4: idempotent migration. Add model_version if missing,
        backfill from code_version. Never raises."""
        try:
            cur = conn.execute("PRAGMA table_info(snapshots)")
            cols = [r[1] for r in cur.fetchall()]
            if "model_version" in cols:
                return
            conn.execute(
                "ALTER TABLE snapshots ADD COLUMN model_version TEXT"
            )
            # F-36 / B6 (app23): legacy rows (pre-app4) had NO
            # model_version. Backfilling with code_version conflates
            # two concepts (model identity vs config code version).
            # Use an explicit sentinel so consumers can distinguish
            # legacy rows from current ones via model_compatibility.
            conn.execute(
                "UPDATE snapshots SET model_version = 'legacy_pre_app4' "
                "WHERE model_version IS NULL"
            )
            conn.commit()
        except Exception as _e_mv8:
            # F-36 (app8): surface migration failure instead of
            # silent swallow.
            try:
                import logging as _lg8b
                _lg8b.getLogger(__name__).warning(
                    "history_store: model_version migration failed: "
                    "%s: %s", type(_e_mv8).__name__, _e_mv8,
                )
            except Exception:
                pass

    def _row_to_snapshot(self, row) -> Snapshot:
        _keys = row.keys() if hasattr(row, "keys") else []
        _pseq = (row["period_sequence"]
                 if "period_sequence" in _keys else 0) or 0
        # app25 (F-176 D4=C): do NOT fall back to code_version.
        # That conflated model identity with config code version.
        _mver_raw = (row["model_version"]
                     if "model_version" in _keys else None)
        if _mver_raw is None or _mver_raw == "" or _mver_raw == "legacy_pre_app4":
            _mver = "legacy_pre_app4"
            _legacy = True
        else:
            _mver = _mver_raw
            _legacy = False
        return Snapshot(
            snapshot_id=row["snapshot_id"],
            symbol=row["symbol"],
            period_type=row["period_type"],
            period_key=row["period_key"],
            period_sequence=_pseq,
            period_end=row["period_end"],
            schema_version=row["schema_version"],
            final_score=row["final_score"],
            final_score_raw=row["final_score_raw"],
            module_scores=json.loads(row["module_scores_json"] or "{}"),
            weights_effective=json.loads(row["weights_json"] or "{}"),
            weight_regime_profile=row["weight_regime_profile"],
            industry_key=row["industry_key"],
            industry_source=row["industry_source"],
            industry_profile_hash=row["industry_profile_hash"],
            global_universe_id=row["global_universe_id"],
            global_universe_size=row["global_universe_size"],
            global_rank=row["global_rank"],
            global_percentile=row["global_percentile"],
            sector_universe_id=row["sector_universe_id"],
            sector_universe_size=row["sector_universe_size"],
            sector_rank=row["sector_rank"],
            sector_percentile=row["sector_percentile"],
            config_hash=row["config_hash"],
            weight_regime_hash=row["weight_regime_hash"],
            code_version=row["code_version"],
            model_version=_mver,  # app4
            legacy_pre_app4=_legacy,  # app25
            session_id=row["session_id"],
            run_id=row["run_id"],
            created_at=row["created_at"],
            audit_status=row["audit_status"],
            audit_warnings=json.loads(row["audit_warnings_json"] or "[]"),
            audit_errors=json.loads(row["audit_errors_json"] or "[]"),
            supersedes=row["supersedes"],
        )

    # === WRITE API ===
    def write_snapshot(self, snapshot: Snapshot) -> str:
        errors = validate_snapshot(snapshot)
        if errors:
            raise ValueError(f"Invalid snapshot: {errors}")

        d = snapshot.to_dict()
        _seq = d.get("period_sequence", 0)
        if not isinstance(_seq, int) or _seq == 0:
            d["period_sequence"] = _period_key_to_sequence(
                d.get("period_key", ""),
                d.get("period_type", "financial_period"))
        # # app26: warn on M00 write (F-165 D5=C)
        # period_key='M00' is the unassigned-period sentinel (see
        # pipeline._derive_period_key). Because the logical UNIQUE key
        # is (symbol, period_key, config_hash, weight_regime_hash,
        # industry_profile_hash), EVERY M00 write for the same symbol
        # under the same config will OVERWRITE the previous M00 row.
        # We warn loudly so the caller (GUI / batch) can decide to
        # assign a proper period label before persisting.
        if d.get("period_key") == "M00":
            logger.warning(
                "F-165: writing snapshot with period_key='M00' "
                "(symbol=%s). Any existing M00 snapshot for the same "
                "logical key will be silently OVERWRITTEN by "
                "DELETE+INSERT. Assign an explicit period label "
                "(M1/M2/...) to avoid orphan accumulation.",
                d.get("symbol"),
            )
        conn = self._connect()
        try:
            # ARCHITECTURE §3.2: logical key = (symbol, period_key,
            # config_hash, weight_regime_hash, industry_profile_hash).
            # SQLite treats NULL as distinct in UNIQUE constraints, so
            # `INSERT OR REPLACE` does NOT fire for NULL hashes. We do an
            # explicit DELETE+INSERT matched via COALESCE(...,'') instead.
            cur = conn.execute(
                "SELECT snapshot_id FROM snapshots "
                "WHERE symbol=? AND period_key=? AND config_hash=? "
                "AND weight_regime_hash=? "
                "AND COALESCE(industry_profile_hash,'')=?",
                (d["symbol"], d["period_key"], d["config_hash"],
                 d["weight_regime_hash"], d["industry_profile_hash"] or "")
            )
            existing = cur.fetchone()
            if existing is not None:
                if existing["snapshot_id"] != d["snapshot_id"]:
                    d["supersedes"] = existing["snapshot_id"]
                    old_row = conn.execute(
                        "SELECT * FROM snapshots WHERE snapshot_id=?",
                        (existing["snapshot_id"],)
                    ).fetchone()
                    if old_row is not None:
                        old_dict = {k: old_row[k] for k in old_row.keys()}
                        from datetime import datetime, timezone
                        conn.execute(
                            "INSERT INTO snapshot_revisions "
                            "(snapshot_id,symbol,period_key,model_version,archived_at,archive_reason,snapshot_json) "
                            "VALUES (?,?,?,?,?,?,?)",
                            (old_dict.get("snapshot_id"), old_dict.get("symbol"),
                             old_dict.get("period_key"), old_dict.get("model_version"),
                             datetime.now(timezone.utc).isoformat(),
                             "logical_snapshot_replaced", json.dumps(old_dict, sort_keys=True, default=str))
                        )
                conn.execute(
                    "DELETE FROM snapshots WHERE snapshot_id=?",
                    (existing["snapshot_id"],)
                )

            conn.execute(
                "INSERT INTO snapshots ("
                "snapshot_id, symbol, period_type, period_key, "
                "period_sequence, period_end,"
                "schema_version, final_score, final_score_raw,"
                "module_scores_json, weights_json, weight_regime_profile,"
                "industry_key, industry_source, industry_profile_hash,"
                "global_universe_id, global_universe_size, global_rank,"
                "global_percentile, sector_universe_id, sector_universe_size,"
                "sector_rank, sector_percentile, config_hash,"
                "weight_regime_hash, code_version, model_version, session_id, run_id,"
                "created_at, audit_status, audit_warnings_json,"
                "audit_errors_json, supersedes"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    d["snapshot_id"], d["symbol"], d["period_type"],
                    d["period_key"], d["period_sequence"],
                    d["period_end"], d["schema_version"],
                    float(d["final_score"]), float(d["final_score_raw"]),
                    json.dumps(d["module_scores"]),
                    json.dumps(d["weights_effective"]),
                    d["weight_regime_profile"],
                    d["industry_key"], d["industry_source"],
                    d["industry_profile_hash"],
                    d["global_universe_id"], d["global_universe_size"],
                    d["global_rank"], d["global_percentile"],
                    d["sector_universe_id"], d["sector_universe_size"],
                    d["sector_rank"], d["sector_percentile"],
                    d["config_hash"], d["weight_regime_hash"],
                    d["code_version"], d["model_version"], d["session_id"], d["run_id"],
                    d["created_at"], d["audit_status"],
                    json.dumps(d["audit_warnings"]),
                    json.dumps(d["audit_errors"]), d["supersedes"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return d["snapshot_id"]

    # === QUERY API ===
    def get_snapshot(self, symbol: str,
                     period_key: str) -> Optional[Snapshot]:
        conn = self._connect()
        try:
            cur = conn.execute(
                "SELECT * FROM snapshots WHERE symbol=? AND period_key=? "
                "ORDER BY created_at DESC LIMIT 1",
                (symbol.upper(), period_key),
            )
            row = cur.fetchone()
            return self._row_to_snapshot(row) if row else None
        finally:
            conn.close()

    def get_series(self, symbol: str, n: int,
                   period_type: Optional[str] = None) -> List[Snapshot]:
        # app14 (2026-11-03): guard n <= 0 / non-numeric.
        # Prior code passed int(n) directly to LIMIT. n=0 or n<0
        # would produce empty or surprising SQL result. Clamp to
        # >=1 (default 5 if non-numeric).
        try:
            n = int(n)
        except (TypeError, ValueError):
            n = 5
        if n < 1:
            n = 1
        conn = self._connect()
        try:
            # K-16 (2026-10-16, app315): prioritize canonical M rows over
            # legacy timestamps. DB contains two period_key formats
            # (Mnn, timestamp_legacy). Raw period_sequence DESC
            # placed legacy timestamps (~1.79e12) above Mnn
            # (1..999), burying canonical rows behind legacy artifacts.
            # F-176 (2026-11-01): W prefix removed from ordering.
            _order_clause = (
                "ORDER BY "
                "  CASE WHEN period_key LIKE 'M%' "
                "       THEN 0 ELSE 1 END ASC, "
                "  period_sequence DESC, period_key DESC LIMIT ?"
            )
            if period_type:
                if period_type not in VALID_PERIOD_TYPES:
                    return []
                if period_type == "financial_period":
                    # Read only canonical M1..M999. Historical Q/H/date,
                    # M00 and padded M01..M09 remain stored but are not
                    # eligible for the approved monthly trend axis.
                    _axis_filter = (
                        " AND (period_key GLOB 'M[1-9]' "
                        "OR period_key GLOB 'M[1-9][0-9]' "
                        "OR period_key GLOB 'M[1-9][0-9][0-9]') "
                    )
                    cur = conn.execute(
                        "SELECT * FROM snapshots WHERE symbol=? AND period_type=? "
                        + _axis_filter + _order_clause,
                        (symbol.upper(), period_type, int(n)),
                    )
                    rows = cur.fetchall()
                    return [self._row_to_snapshot(r) for r in rows]
                # market_snapshot uses a separate calendar-date axis.
                # Validate actual dates in Python (GLOB checks shape only)
                # and take n valid records, so malformed dates cannot crowd
                # valid observations out of the requested window.
                cur = conn.execute(
                    "SELECT * FROM snapshots WHERE symbol=? AND period_type=? "
                    "AND period_key GLOB '????-??-??' "
                    + _order_clause.replace(" LIMIT ?", ""),
                    (symbol.upper(), period_type),
                )
                rows = cur.fetchall()
                from datetime import date as _date
                valid_rows = []
                for row in rows:
                    try:
                        _date.fromisoformat(str(row["period_key"]))
                        valid_rows.append(row)
                        if len(valid_rows) >= int(n):
                            break
                    except (TypeError, ValueError):
                        continue
                return [self._row_to_snapshot(r) for r in valid_rows]
            cur = conn.execute(
                "SELECT * FROM snapshots WHERE symbol=? " + _order_clause,
                (symbol.upper(), int(n)),
            )
            rows = cur.fetchall()
            return [self._row_to_snapshot(r) for r in rows]
        finally:
            conn.close()

    def get_batch(self, period_key: str,
                  universe_id: str) -> List[Snapshot]:
        conn = self._connect()
        try:
            cur = conn.execute(
                "SELECT * FROM snapshots "
                "WHERE period_key=? AND global_universe_id=? "
                "ORDER BY final_score DESC, symbol ASC",
                (period_key, universe_id),
            )
            return [self._row_to_snapshot(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def get_snapshots_by_period(self, period_key: str,
                                 period_type: str = "financial_period",
                                 identity=None,
                                 ) -> List[Snapshot]:
        """Phase 8 app62 + app35: return snapshots for a period.

        Unlike get_batch, this does NOT require universe_id.
        Used by RelativeTrendEngine to compute cross-symbol rank.

        app35: optional `identity` filter for multi-config isolation.
        `identity` = (config_hash, weight_regime_hash,
                       industry_profile_hash) - a 3-tuple of strings.
        When provided, only snapshots matching the EXACT identity are
        returned. This prevents cross-configuration contamination of
        rank universes when the same (symbol, period_key) has multiple
        snapshots under different config/regime/industry.

        When identity is None: legacy behavior (all snapshots for period).
        Callers that require comparability MUST pass identity.
        """
        if not isinstance(period_key, str) or not period_key.strip():
            return []
        conn = self._connect()
        try:
            if identity is None:
                cur = conn.execute(
                    "SELECT * FROM snapshots "
                    "WHERE period_key=? AND period_type=? "
                    "ORDER BY final_score DESC, symbol ASC",
                    (period_key.strip(), period_type),
                )
            else:
                try:
                    _ch, _wrh, _iph = identity
                except (TypeError, ValueError):
                    raise ValueError(
                        "identity must be a 3-tuple "
                        "(config_hash, weight_regime_hash, "
                        "industry_profile_hash)"
                    )
                cur = conn.execute(
                    "SELECT * FROM snapshots "
                    "WHERE period_key=? AND period_type=? "
                    "AND config_hash=? AND weight_regime_hash=? "
                    "AND COALESCE(industry_profile_hash,'')=? "
                    "ORDER BY final_score DESC, symbol ASC",
                    (period_key.strip(), period_type,
                     _ch or "", _wrh or "", _iph or ""),
                )
            return [self._row_to_snapshot(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def count_snapshots(self, symbol: Optional[str] = None) -> int:
        """app128: diagnostic count. Returns -1 on error.

        If symbol is provided, count only for that symbol
        (case-insensitive: uppercased before query).
        """
        try:
            conn = self._connect()
            try:
                if symbol is None:
                    cur = conn.execute(
                        "SELECT COUNT(*) FROM snapshots"
                    )
                else:
                    cur = conn.execute(
                        "SELECT COUNT(*) FROM snapshots WHERE symbol=?",
                        (str(symbol).upper(),),
                    )
                row = cur.fetchone()
                return int(row[0]) if row else 0
            finally:
                conn.close()
        except Exception:
            return -1

    def list_symbols(self) -> List[str]:
        """app129: return distinct symbols in DB, sorted ascending.

        Useful for diagnostics: which symbols have at least one snapshot.
        Never raises; returns [] on error.
        """
        try:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT DISTINCT symbol FROM snapshots "
                    "WHERE symbol IS NOT NULL ORDER BY symbol"
                )
                return [r[0] for r in cur.fetchall()]
            finally:
                conn.close()
        except Exception:
            return []

    def get_period_keys(self, symbol: str) -> List[str]:
        """app134: distinct period_keys for symbol, sorted ascending.

        Useful for diagnosing insufficient_data: shows which
        periods are actually persisted.
        Never raises; returns [] on error.
        """
        if not isinstance(symbol, str) or not symbol.strip():
            return []
        try:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT DISTINCT period_key FROM snapshots "
                    "WHERE symbol=? ORDER BY period_key",
                    (symbol.upper(),),
                )
                return [r[0] for r in cur.fetchall()]
            finally:
                conn.close()
        except Exception:
            return []

    def get_snapshots_by_symbol(self, symbol: str,
                                limit: int = 10) -> List[Snapshot]:
        """app135: newest-first N snapshots for symbol.

        Diagnostic helper. Never raises; returns [] on error.
        """
        if not isinstance(symbol, str) or not symbol.strip():
            return []
        try:
            _lim = int(limit)
        except (TypeError, ValueError):
            _lim = 10
        if _lim < 1:
            _lim = 1
        if _lim > 1000:
            _lim = 1000
        try:
            conn = self._connect()
            try:
                # K-16 (2026-10-16, app315): prioritize canonical M rows.
                # F-176 (2026-11-01): W prefix removed.
                cur = conn.execute(
                    "SELECT * FROM snapshots WHERE symbol=? "
                    "ORDER BY "
                    "  CASE WHEN period_key LIKE 'M%' "
                    "       THEN 0 ELSE 1 END ASC, "
                    "  period_sequence DESC, period_key DESC LIMIT ?",
                    (symbol.upper(), _lim),
                )
                rows = cur.fetchall()
                return [self._row_to_snapshot(r) for r in rows]
            finally:
                conn.close()
        except Exception:
            return []

    def snapshot_diagnostics(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        """app140: aggregate diagnostic report for trend debugging.

        Returns:
            {
              "status": "ok" | "empty" | "error",
              "db_path": str,
              "total_count": int,
              "symbols": list[str],
              "symbol": str | None,
              "symbol_count": int | None,
              "period_keys": list[str] | None,
              "recent_snapshots": list[dict] | None,
            }
        Never raises.
        """
        out: Dict[str, Any] = {
            "status": "ok",
            "db_path": self.db_path,
            "total_count": 0,
            "symbols": [],
            "symbol": symbol,
            "symbol_count": None,
            "period_keys": None,
            "recent_snapshots": None,
        }
        try:
            out["total_count"] = self.count_snapshots()
            out["symbols"] = self.list_symbols()
            if isinstance(symbol, str) and symbol.strip():
                sym = symbol.upper()
                out["symbol_count"] = self.count_snapshots(sym)
                out["period_keys"] = self.get_period_keys(sym)
                snaps = self.get_snapshots_by_symbol(sym, limit=5)
                out["recent_snapshots"] = [
                    {
                        "period_key": s.period_key,
                        "final_score": s.final_score,
                        "created_at": s.created_at,
                    }
                    for s in snaps
                ]
            if out["total_count"] == 0:
                out["status"] = "empty"
        except Exception:
            out["status"] = "error"
        return out

    def list_industries(self) -> List[str]:
        conn = self._connect()
        try:
            cur = conn.execute(
                "SELECT DISTINCT industry_key FROM snapshots "
                "WHERE industry_key IS NOT NULL ORDER BY industry_key"
            )
            return [r[0] for r in cur.fetchall()]
        finally:
            conn.close()

    # === app47: hysteresis state persistence ===
    def get_hysteresis_state(self, symbol: str):
        """Return (last_state, confirmations) or (None, 0).

        Never raises: on missing row or storage error, returns (None, 0).
        """
        if not isinstance(symbol, str) or not symbol.strip():
            return (None, 0)
        try:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT last_state, confirmations "
                    "FROM decision_hysteresis WHERE symbol=?",
                    (symbol.upper(),),
                )
                row = cur.fetchone()
                if row is None:
                    return (None, 0)
                state = row[0]
                try:
                    confs = int(row[1]) if row[1] is not None else 0
                except (TypeError, ValueError):
                    confs = 0
                return (state, confs)
            finally:
                conn.close()
        except Exception:
            return (None, 0)

    def set_hysteresis_state(self, symbol: str, state: str,
                             confirmations: int = 0,
                             last_period_key=None) -> bool:
        """Upsert hysteresis state. Returns True on success, False on error."""
        if not isinstance(symbol, str) or not symbol.strip():
            return False
        if not isinstance(state, str) or not state.strip():
            return False
        try:
            confs = int(confirmations) if confirmations is not None else 0
        except (TypeError, ValueError):
            confs = 0
        try:
            from datetime import datetime as _dt, timezone as _tz
            _now = _dt.now(_tz.utc).isoformat()
        except Exception:
            _now = ""
        try:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO decision_hysteresis "
                    "(symbol, last_state, confirmations, last_period_key, "
                    " updated_at) VALUES (?, ?, ?, ?, ?)",
                    (symbol.upper(), state, confs,
                     last_period_key, _now),
                )
                conn.commit()
                return True
            finally:
                conn.close()
        except Exception:
            return False


__all__ = [
    "MODULE_VERSION", "SNAPSHOT_SCHEMA_VERSION", "STORE_SCHEMA_VERSION",
    "VALID_PERIOD_TYPES", "VALID_AUDIT_STATUSES", "VALID_INDUSTRY_SOURCES",
    "VALID_MODULES", "Snapshot", "validate_snapshot", "make_config_identity",
    "HistoryStore",
]
