"""Fail-closed reconciliation of Trend AI prices against the comparison panel."""

import json
import math
import os
from datetime import datetime, timezone

MODULE_VERSION = "v1.0.0"
DEFAULT_TOLERANCE_RATIO = 0.005  # 0.5%; same-period price snapshots should be near-identical.


def _finite_positive(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)) and float(value) > 0)


def _symbol_from_trend(data, path):
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    raw = data.get("symbol") or meta.get("symbol")
    if not raw:
        name = os.path.basename(path)
        for suffix in ("_trend_ai.json", "_trend.json"):
            if name.lower().endswith(suffix):
                raw = name[:-len(suffix)]
                break
    return str(raw or "").strip().upper()


def build_price_alignment_audit(panel_data, trend_paths, tolerance_ratio=DEFAULT_TOLERANCE_RATIO):
    """Compare same-symbol/same-period Trend prices with Panel prices.

    Does not overwrite either source. Mismatches are explicit evidence and
    must downgrade comparison trust until the period/price conflict is fixed.
    When multiple Trend AI files exist for a symbol, the newest metadata
    generated_at is preferred; legacy *_trend.json files are ignored.
    """
    panel_rows = panel_data.get("panel", []) if isinstance(panel_data, dict) else []
    panel_map = {}
    panel_duplicates = {}
    for row in panel_rows if isinstance(panel_rows, list) else []:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol", "")).strip().upper()
        label = str(row.get("label", "")).strip().upper()
        price = row.get("price")
        if not symbol or not label or not _finite_positive(price):
            continue
        key = (symbol, label)
        if key in panel_map:
            panel_duplicates.setdefault(symbol, []).append(label)
        else:
            panel_map[key] = float(price)

    selected = {}
    for path in sorted(set(trend_paths or [])):
        if not str(path).lower().endswith("_trend_ai.json"):
            continue
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        symbol = _symbol_from_trend(data, path)
        if not symbol:
            continue
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        generated = str(meta.get("generated_at") or data.get("generated_at") or "")
        candidate = (generated, str(path), data)
        if symbol not in selected or candidate[:2] > selected[symbol][:2]:
            selected[symbol] = candidate

    per_symbol = []
    for symbol, (generated, path, data) in sorted(selected.items()):
        periods = data.get("periods", [])
        trend_prices = {}
        duplicates = []
        for period in periods if isinstance(periods, list) else []:
            if not isinstance(period, dict):
                continue
            label = str(period.get("period", "")).strip().upper()
            metrics = period.get("key_metrics") if isinstance(period.get("key_metrics"), dict) else {}
            price = metrics.get("price")
            if not label or not _finite_positive(price):
                continue
            if label in trend_prices:
                duplicates.append(label)
            trend_prices[label] = float(price)

        panel_labels = sorted(label for (sym, label) in panel_map if sym == symbol)
        trend_labels = sorted(trend_prices, key=lambda x: (x[0], int(x[1:]) if x.startswith("M") and x[1:].isdigit() else -1))
        matched = sorted(set(trend_prices).intersection(panel_labels))
        mismatch = []
        for label in matched:
            trend_price = trend_prices[label]
            panel_price = panel_map[(symbol, label)]
            diff = abs(trend_price - panel_price) / max(abs(panel_price), 1.0)
            if diff > float(tolerance_ratio):
                mismatch.append({
                    "period": label,
                    "trend_price": trend_price,
                    "panel_price": panel_price,
                    "relative_difference": round(diff, 8),
                })
        trend_only = sorted(set(trend_prices) - set(panel_labels))
        panel_only = sorted(set(panel_labels) - set(trend_prices))
        cross_period_matches = []
        for trend_label, trend_price in trend_prices.items():
            for panel_label in panel_labels:
                if panel_label == trend_label:
                    continue
                panel_price = panel_map[(symbol, panel_label)]
                diff = abs(trend_price - panel_price) / max(abs(panel_price), 1.0)
                if diff <= float(tolerance_ratio):
                    cross_period_matches.append({
                        "trend_period": trend_label,
                        "panel_period": panel_label,
                        "price": trend_price,
                        "relative_difference": round(diff, 8),
                    })
        duplicate_panel = sorted(set(panel_duplicates.get(symbol, [])))
        if duplicates or duplicate_panel:
            status = "AMBIGUOUS"
        elif mismatch:
            status = "MISMATCH"
        elif matched and trend_only:
            status = "PARTIAL"
        elif matched:
            status = "ALIGNED"
        else:
            status = "NO_OVERLAP"
        per_symbol.append({
            "symbol": symbol,
            "status": status,
            "source_file": path,
            "trend_generated_at": generated or None,
            "matched_periods": matched,
            "mismatches": mismatch,
            "mismatch_periods": [item["period"] for item in mismatch],
            "trend_only_periods": trend_only,
            "panel_only_periods": panel_only,
            "cross_period_price_matches": cross_period_matches,
            "duplicate_trend_periods": sorted(set(duplicates)),
            "duplicate_panel_periods": duplicate_panel,
            "tolerance_ratio": float(tolerance_ratio),
        })

    return {
        "schema_version": "comparison_price_alignment_audit/v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "generator": "comparison_price_alignment.build_price_alignment_audit",
        "tolerance_ratio": float(tolerance_ratio),
        "trend_ai_files_considered": len(selected),
        "summary": {
            "ALIGNED": sum(1 for item in per_symbol if item["status"] == "ALIGNED"),
            "MISMATCH": sum(1 for item in per_symbol if item["status"] == "MISMATCH"),
            "PARTIAL": sum(1 for item in per_symbol if item["status"] == "PARTIAL"),
            "AMBIGUOUS": sum(1 for item in per_symbol if item["status"] == "AMBIGUOUS"),
            "NO_OVERLAP": sum(1 for item in per_symbol if item["status"] == "NO_OVERLAP"),
        },
        "per_symbol": per_symbol,
    }


def load_price_alignment_map(path="FIS_COMPARISON_PRICE_ALIGNMENT_AUDIT.json"):
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return {
            str(item.get("symbol", "")).strip().upper(): item
            for item in (data.get("per_symbol") or [])
            if isinstance(item, dict) and item.get("symbol")
        }
    except Exception:
        return {}


__all__ = ["MODULE_VERSION", "DEFAULT_TOLERANCE_RATIO", "build_price_alignment_audit", "load_price_alignment_map"]
