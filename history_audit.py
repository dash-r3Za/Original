"""Read-only forensic audit for FIS history_store SQLite databases.

This module never writes to, migrates, repairs, or deletes database rows.
It classifies historical snapshots and emits aggregate diagnostics so that
legacy records can be reviewed before any separately approved migration.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

MODULE_VERSION = "v1.0.0"
_CANONICAL_MONTH = re.compile(r"^M[1-9][0-9]{0,2}$")


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _valid_iso_date(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _decode_json_object(value: Any) -> tuple[bool, dict]:
    if not isinstance(value, str) or not value.strip():
        return False, {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return False, {}
    return isinstance(parsed, dict), parsed if isinstance(parsed, dict) else {}


def _row_findings(row: sqlite3.Row, columns: set[str]) -> list[str]:
    findings: list[str] = []
    period_key = row["period_key"] if "period_key" in columns else None
    if _is_missing(period_key):
        findings.append("missing_period_key")
    elif period_key == "M00":
        findings.append("unassigned_period_M00")
    elif not _CANONICAL_MONTH.fullmatch(str(period_key)):
        findings.append("legacy_or_noncanonical_period_key")

    period_end = row["period_end"] if "period_end" in columns else None
    if not _valid_iso_date(period_end):
        findings.append("missing_or_invalid_period_end")

    if "financial_period_key" in columns and _is_missing(row["financial_period_key"]):
        findings.append("missing_financial_period_key")
    if "analysis_run_id" in columns and _is_missing(row["analysis_run_id"]):
        findings.append("missing_analysis_run_id")

    if "audit_status" not in columns or row["audit_status"] != "VERIFIED":
        findings.append("not_verified_audit_status")

    for col, finding in (("module_scores_json", "invalid_module_scores_json"),
                         ("weights_json", "invalid_weights_json")):
        if col in columns:
            ok, obj = _decode_json_object(row[col])
            if not ok or not obj:
                findings.append(finding)
            else:
                vals = list(obj.values())
                if any(isinstance(v, bool) or not isinstance(v, (int, float))
                       or not math.isfinite(float(v)) for v in vals):
                    findings.append(finding)

    for col in ("config_hash", "weight_regime_hash", "code_version",
                "session_id", "run_id", "created_at"):
        if col in columns and _is_missing(row[col]):
            findings.append(f"missing_{col}")
    return findings


def audit_database(db_path: str | Path, sample_limit: int = 25) -> dict:
    """Audit a SQLite database through a read-only URI; never mutate it."""
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(str(path))
    uri = path.as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "snapshots" not in tables:
            raise ValueError("SQLite database has no snapshots table")
        columns = {r[1] for r in conn.execute("PRAGMA table_info(snapshots)")}
        rows = conn.execute("SELECT * FROM snapshots ORDER BY created_at, snapshot_id").fetchall()
        finding_counts: Counter[str] = Counter()
        period_class_counts: Counter[str] = Counter()
        period_examples: Counter[str] = Counter()
        status_counts: Counter[str] = Counter()
        industry_counts: Counter[str] = Counter()
        samples = []
        for row in rows:
            findings = _row_findings(row, columns)
            finding_counts.update(findings)
            period_key = str(row["period_key"] or "<NULL>")
            if period_key == "M00":
                period_class = "unassigned_M00"
            elif _CANONICAL_MONTH.fullmatch(period_key):
                period_class = "canonical_monthly_ordinal"
            elif re.fullmatch(r"\d{4}Q[1-4]", period_key):
                period_class = "legacy_quarter"
            elif re.fullmatch(r"\d{4}H[1-2]", period_key):
                period_class = "legacy_half_year"
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", period_key):
                period_class = "legacy_calendar_date"
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{6}_\d+", period_key):
                period_class = "legacy_timestamp"
            else:
                period_class = "other_noncanonical"
            period_class_counts[period_class] += 1
            if len(period_examples) < 20 and period_class != "canonical_monthly_ordinal":
                period_examples[period_key] += 1
            status_counts[str(row["audit_status"] or "<NULL>")] += 1
            if "industry_source" in columns:
                industry_counts[str(row["industry_source"] or "<NULL>")] += 1
            if findings and len(samples) < max(0, int(sample_limit)):
                samples.append({
                    "snapshot_id": row["snapshot_id"] if "snapshot_id" in columns else None,
                    "symbol": row["symbol"] if "symbol" in columns else None,
                    "period_key": row["period_key"] if "period_key" in columns else None,
                    "created_at": row["created_at"] if "created_at" in columns else None,
                    "findings": findings,
                })
        batch_count = (conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
                       if "batches" in tables else None)
        hysteresis_count = (conn.execute("SELECT COUNT(*) FROM decision_hysteresis").fetchone()[0]
                            if "decision_hysteresis" in tables else None)
        return {
            "audit_version": MODULE_VERSION,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "database": path.name,
            "read_only": True,
            "rows_scanned": len(rows),
            "tables": sorted(tables),
            "table_counts": {
                "snapshots": len(rows), "batches": batch_count,
                "decision_hysteresis": hysteresis_count,
            },
            "audit_status_counts": dict(status_counts),
            "period_key_class_counts": dict(period_class_counts),
            "period_key_examples": dict(period_examples),
            "industry_source_counts": dict(industry_counts),
            "finding_counts": dict(finding_counts),
            "rows_with_findings": sum(1 for r in rows if _row_findings(r, columns)),
            "sample_findings": samples,
            "migration_performed": False,
            "repair_performed": False,
            "deletion_performed": False,
            "warning": (
                "This report is diagnostic only. No historical period, source, "
                "or verification status is inferred or changed."
            ),
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="fis_history.db", help="SQLite database path")
    parser.add_argument("--out", default="FIS_HISTORY_AUDIT_REPORT.json")
    parser.add_argument("--sample-limit", type=int, default=25)
    args = parser.parse_args()
    report = audit_database(args.db, args.sample_limit)
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in (
        "database", "read_only", "rows_scanned", "table_counts",
        "audit_status_counts", "period_key_class_counts", "finding_counts",
        "rows_with_findings", "migration_performed", "repair_performed",
        "deletion_performed")}, ensure_ascii=False, indent=2))
    print(f"REPORT_WRITTEN={Path(args.out).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
