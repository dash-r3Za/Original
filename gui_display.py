# PATCH p213_009: index comparison column
# gui_display.py (Patch15 – BPT diagnostic/evidence coverage split)
"""
میکسین نمایش نتایج، پاپ‌آپ تحلیلی، مقایسه، نمودار و خروجی AI

v48.34-R10.27 (این نسخه):
- بازگرداندن بخش «مقایسه چند سهم» از v48.31-R10.23:
  * _compute_rank_trajectory + _rank_to_percentile برگشتند
  * ستون trajectory در جدول مقایسه
  * _build_single_comparison_summary + _show_comparison_summary_popup
  * _on_comparison_double_click → کپی متن Summary
  * _copy_comparison_summary → متن خوانا
  * Schema: comparison_summary/1.1
- سایر قابلیت‌های v48.34 (app5..app28, Trend JSON, aggregate_trend) حفظ شد.
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import json

try:
    from common_weight_scoring import COMMON_WEIGHTS as _COMMON_WEIGHTS_B210
    from common_weight_scoring import compute_common_weight_score as _compute_common_weight_score_b210
except Exception:
    _COMMON_WEIGHTS_B210 = {}
    _compute_common_weight_score_b210 = None
import os
import math
import re
import unicodedata
import logging
from datetime import datetime

try:
    import matplotlib
    matplotlib.use('TkAgg')
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure
    MATPLOTLIB_AVAILABLE = True
except ImportError:
    MATPLOTLIB_AVAILABLE = False

# PATCH-54: safe risk_components iteration (dict OR list)
def _gui_safe_risk_components(risk_details):
    if not isinstance(risk_details, dict):
        return []
    rc = risk_details.get("risk_components", {})
    items = []
    if isinstance(rc, dict):
        items = list(rc.items())
    elif isinstance(rc, list):
        for i, c in enumerate(rc):
            if isinstance(c, dict):
                n = (c.get("component_name") or c.get("name")
                     or c.get("field") or f"component_{i}")
                items.append((n, c))
    return items

from gui_helpers import (
    fa,
    build_ai_friendly_report,
    build_ai_lean_report,
    build_ai_analytical_report,
    build_ai_audit_report,
    build_ai_stock_intelligence_report,
    build_flag_audit,
    build_score_waterfall,
    wrap_text,
    _is_valid_stock_dict,
    _is_trend_or_period_file,
    _comparison_score_error,
    safe_asksaveasfilename,
    compute_competition_ranks,
    # app86: align_scores_to_slots import removed (unused after app72)
)
from utils import format_ratio_pct

logger = logging.getLogger(__name__)


# P2-2: trust override (owner-approved per-symbol bypass)
def _gui_trust_override(symbol):
    """Return True if symbol is in trust_override.json verified list."""
    _p = "trust_override.json"
    if not os.path.isfile(_p):
        return False
    try:
        with open(_p, "r", encoding="utf-8") as _f:
            _d = json.load(_f)
        return str(symbol) in (_d.get("verified_symbols") or [])
    except Exception:
        return False


# app4 (Stage 1.2): independent recomputation helper.
def _recompute_alpha_check(d, panel_path):
    checks = {}
    warnings = []
    try:
        if not (isinstance(d, dict) and d.get("available") is True):
            return checks, warnings
        sm = d.get("source_meta")
        if not isinstance(sm, dict):
            return checks, warnings
        wd = sm.get("window_definitions")
        if not (isinstance(wd, dict) and wd):
            checks["recompute"] = "no_window_definitions"
            return checks, warnings
        if not panel_path or not os.path.isfile(panel_path):
            checks["recompute"] = "panel_file_not_found"
            return checks, warnings
        with open(panel_path, "r", encoding="utf-8") as pf:
            panel = json.load(pf)
        sym_upper = str(d.get("symbol", "")).strip().upper()
        rows = [r for r in (panel.get("panel") or [])
                if str(r.get("symbol", "")).strip().upper() == sym_upper]
        if not rows:
            checks["recompute"] = "symbol_not_in_panel"
            return checks, warnings
        by_label = {r.get("label"): r for r in rows if r.get("label")}
        def _px(lbl):
            r = by_label.get(lbl)
            if not isinstance(r, dict):
                return None
            p = r.get("price")
            if isinstance(p, (int, float)) and not isinstance(p, bool) and p > 0:
                return float(p)
            return None
        def _mo(lbl):
            if isinstance(lbl, str) and lbl.startswith("M"):
                return "O" + lbl[1:]
            return lbl
        mismatch_count = 0
        for wn, sk in (("1m", "alpha_1m"), ("3m", "alpha_3m"), ("5m", "alpha_5m")):
            w = wd.get(wn)
            if not isinstance(w, dict):
                continue
            f_lbl = w.get("from")
            t_lbl = w.get("to")
            b = w.get("benchmark_return")
            if not (isinstance(f_lbl, str) and isinstance(t_lbl, str)
                    and isinstance(b, (int, float)) and not isinstance(b, bool)):
                continue
            pf_v = _px(_mo(f_lbl))
            pt_v = _px(_mo(t_lbl))
            if pf_v is None or pt_v is None:
                continue
            computed = ((pt_v / pf_v) - 1.0) - float(b)
            stored_str = d.get(sk)
            if not isinstance(stored_str, str) or not stored_str.strip():
                checks["recompute_" + wn] = "stored_null"
                continue
            try:
                stored_f = float(stored_str.strip().rstrip("%").replace("+", "")) / 100.0
            except (ValueError, TypeError):
                checks["recompute_" + wn] = "stored_unparseable"
                continue
            diff = abs(computed - stored_f)
            matched = diff < 1e-3
            checks["recompute_" + wn] = {
                "stored": round(stored_f, 6),
                "computed": round(computed, 6),
                "diff": round(diff, 6),
                "status": "match" if matched else "mismatch",
            }
            if not matched:
                mismatch_count += 1
                warnings.append("recompute_mismatch:" + wn)
        if mismatch_count > 0:
            checks["recompute_summary"] = {
                "attempted": True,
                "mismatches": mismatch_count,
                "note": "stored alphas do not match recomputation from panel+windows",
            }
    except Exception as e:
        checks["recompute"] = "error:" + type(e).__name__
    return checks, warnings

# ✅ F1-2b: expose MODULE_VERSION for audit / consistency with other modules
# app92: patch history for cross-symbol comparison module
#   v48.37-R10.30  baseline
#   v48.38-R10.31  + app79..app91 (canonical score source, unified toast kind,
#                  defensive _run_multi_trend wrapper, horizontal scrollbar,
#                  sort indicator, legend, dead-method removal,
#                  unused-import cleanup, churn-row highlight,
#                  status kind, per-row trajectory try/except,
#                  tie-aware rank, em-dash placeholders)
# app100: patch history (schema compatibility)
#   v48.39-R10.32  + app99 (per-period CI fallback for besoigh-style payloads)
MODULE_VERSION = "v49.1-R11.1-B2.14-LTR-ROWSPACING-N8-REMOVED"  # exact M cohort ranks, no gap compression
COMPARISON_LAYOUT_DIRECTION = "ltr"
COMPARISON_ROW_PADY = 5
_COMPARISON_BASE_COLUMNS = [
    'symbol', 'sector', 'industry_pct', 'decision', 'common_weight_score',
    'common_weight_rank', 'out_score', 'out_risk', 'out_conf', 'out_gate',
    'out_decision', 'critical_flags', 'conviction', 'out_profit', 'out_growth',
    'out_valuation', 'out_finhealth', 'out_momentum', 'weight_regime_status',
    'industry_profile_status', 'value_integrity_status', 'business_trend',
    'v32_trend', 'trend_dir', 'trend_delta', 'trend_quality', 'rank_traj',
    'vs_index', 'gold', 'latest', 'prev', 'prev2', 'prev3', 'prev4',
    'rank_change', 'trajectory'
]
# In the RTL desktop layout the semantic sequence was displayed in reverse.
# Reverse the physical column sequence for the requested LTR comparison view.
COMPARISON_COLUMNS = tuple(reversed(_COMPARISON_BASE_COLUMNS))
# app55_integrity_fallback: integrity column fallback (added by app55)

# ✅ FIX-RANK-002: threshold براي تعيين جهت در فضاي percentile
_TRAJECTORY_FLAT_THRESHOLD = 0.05
# ✅ FIX-RANK-003: ضريب نرمال‌سازي tanh
_TRAJECTORY_TANH_FACTOR = 3.0
# app64: universe churn threshold for trajectory validity
_TRAJECTORY_UNIVERSE_CHURN_THRESHOLD = 0.3
# TAI-01 (2026-11-07): trend window size (per MONTHLY_ORDINAL_PERIOD_CONTRACT)
_TREND_WINDOW_SIZE = 5
# C-06: comparison_summary schema version (single source of truth).
_COMPARISON_SUMMARY_SCHEMA_VERSION = "comparison_summary/1.1"

# ═══════════════════════════════════════════════════════════════════
# app9: عرض ستون‌های جدول «مقایسه چند سهم» — قابل ویرایش دستی
# ═══════════════════════════════════════════════════════════════════
# هر عدد = حداکثر تعداد کاراکتر آن ستون.
# اگر محتوای سلول از عدد بیشتر باشد، با "…" بریده می‌شود.
#
# مثال‌های تنظیم:
#   'symbol': 4       → نماد حداکثر ۴ کاراکتر (AAPL → AAP…)
#   'vs_index': 12    → نسبت به شاخص حداکثر ۱۲ کاراکتر
#   'decision': 6     → تصمیم حداکثر ۶ کاراکتر
#
# برای فشرده‌تر: اعداد را کم کنید (مثلاً symbol=3, decision=4)
# برای پهن‌تر: اعداد را زیاد کنید (مثلاً vs_index=15, trajectory=8)
#
# نکته: ستون '_spacer' به‌طور خودکار در کد اضافه می‌شود و اینجا
# نیازی به تعریف ندارد.
# ═══════════════════════════════════════════════════════════════════

# Landscape (حالت افقی، دستگاه چرخیده):
COMPARISON_COL_WIDTHS_LANDSCAPE = {
    'symbol':5,
    'sector': 8,
    'industry_pct': 8,
    'decision': 5,
    'common_weight_score': 7,
    'common_weight_rank': 8,
    'vs_index': 10,
    'gold': 10,
    'latest': 13,
    'prev': 13,
    'prev2': 13,
    'prev3': 13,
    'prev4': 13,
    'rank_change': 4,
    'trajectory': 6,
    'business_trend': 3,
    'v32_trend': 9,
    'out_score': 4,
    'out_decision': 10,
    'out_gate': 7,
    'critical_flags': 7,
    'weight_regime_status': 10,
    'industry_profile_status': 10,
    'value_integrity_status': 10,
    'out_risk': 3,
    'out_conf': 3,
    'out_gate': 4,
    'critical_flags': 2,
    'conviction': 3,
    'out_profit': 3,
    'out_growth': 3,
    'out_valuation': 3,
    'out_finhealth': 3,
    'out_momentum': 3,
    'trend_quality': 3,
    'trend_dir': 3,
    'trend_delta': 3,
    'rank_traj': 4,
    'extended_8': 2,
}

# Portrait (حالت عمودی، دستگاه عادی):
COMPARISON_COL_WIDTHS_PORTRAIT = {
    'symbol': 5,
    'sector': 5,
    'industry_pct': 8,
    'decision': 7,
    'common_weight_score': 8,
    'common_weight_rank': 8,
    'vs_index': 14,
    'gold': 1,
    'latest': 13,
    'prev': 13,
    'prev2': 13,
    'prev3': 13,
    'prev4': 13,
    'rank_change': 5,
    'trajectory': 1,
    'business_trend': 1,
    'v32_trend': 1,
    'out_score': 1,
    'out_decision': 10,
    'out_gate': 7,
    'critical_flags': 7,
    'weight_regime_status': 10,
    'industry_profile_status': 10,
    'value_integrity_status': 10,
    'out_risk': 1,
    'out_conf': 1,
    'out_gate': 1,
    'critical_flags': 1,
    'conviction': 1,
    'out_profit': 1,
    'out_growth': 1,
    'out_valuation': 1,
    'out_finhealth': 1,
    'out_momentum': 1,
    'trend_quality': 1,
    'trend_dir': 1,
    'trend_delta': 1,
    'rank_traj': 1,
    'extended_8': 1,
}

# ═══════════════════════════════════════════════════════════════════
# app15b: اندازه فونت جدول مقایسه — قابل تنظیم
# ═══════════════════════════════════════════════════════════════════
# 2=ریز، 3=کوچک (پیش‌فرض)، 4=قبل از app15b، 5=متوسط، 6=خوانا
# ═══════════════════════════════════════════════════════════════════
COMPARISON_FONT_SIZE_HEADER = 4
COMPARISON_FONT_SIZE_ROW = 4

# ═══════════════════════════════════════════════════════════════════
# app12: سوئیچ دستی جهت نمایش جدول مقایسه
# ═══════════════════════════════════════════════════════════════════
# None        → تشخیص خودکار (پیش‌فرض)
# 'landscape' → همیشه از COMPARISON_COL_WIDTHS_LANDSCAPE استفاده کن
# 'portrait'  → همیشه از COMPARISON_COL_WIDTHS_PORTRAIT استفاده کن
#
# اگر تغییر COMPARISON_COL_WIDTHS_LANDSCAPE اثر نمی‌کند، مقدار این را
# به 'landscape' تغییر دهید و GUI را کاملاً ببندید و دوباره اجرا کنید.
# ═══════════════════════════════════════════════════════════════════

FORCE_ORIENTATION = 'landscape'  # app13: forced (Pydroid3 detection broken)

# ============================================================
# bt_05 (2026-11-04): Business Performance Trend — inline
# ============================================================
# Self-contained compute + UI. Pure diagnostic. Zero effect on
# final_score/stars/recommendation/risk_level. Read-only.
# ============================================================

_BT_GROUP_WEIGHTS = {
    "operational_growth": 0.30,
    "profitability": 0.25,
    "cashflow": 0.25,
    "financial_strength": 0.20,
}
_BT_IMPORTANCE = {"very_high": 3.0, "high": 2.0, "medium": 1.5, "low": 1.0}
_BT_GROUP_METRICS = {
    "operational_growth": [
        ("revenue_growth_1m", "high", 3.0),
        ("revenue_growth_3m", "high", 3.0),
        ("revenue_growth_5m", "medium", 3.0),
        ("revenue_growth_9m", "very_high", 2.0),
    ],
    "profitability": [
        ("roe", "very_high", 0.03),
        ("roa", "high", 0.03),
        ("gross_margin_ttm", "high", 3.0),
        ("ttm_operating_margin", "very_high", 3.0),
        ("net_margin_ttm", "very_high", 3.0),
    ],
    "cashflow": [("operating_cash_to_revenue", "very_high", 0.02)],
    "financial_strength": [
        ("debt_to_asset", "very_high", 2.0),
        ("interest_coverage_ratio", "high", 0.5),
    ],
}
_BT_AVG_FAMILIES = [
    ("prod_growth", "high", 5.0),
    ("sales_vol_growth", "high", 5.0),
]
_BT_DIRECTIONS = {
    "roe": "higher_better", "roa": "higher_better",
    "gross_margin_ttm": "higher_better",
    "ttm_operating_margin": "higher_better",
    "net_margin_ttm": "higher_better",
    "operating_cash_to_revenue": "higher_better",
    "debt_to_asset": "lower_better",
    "interest_coverage_ratio": "higher_better",
    "revenue_growth_1m": "higher_better",
    "revenue_growth_3m": "higher_better",
    "revenue_growth_5m": "higher_better",
    "revenue_growth_9m": "higher_better",
}
_BT_GROUP_WEIGHTS = {
    "operational_growth": 0.30,
    "profitability": 0.25,
    "cashflow": 0.25,
    "financial_strength": 0.20,
}
_BT_IMPORTANCE = {"very_high": 3.0, "high": 2.0, "medium": 1.5, "low": 1.0}

_BT_FAMILIES = {
    "revenue_growth_family": [
        ("revenue_growth_1m", "high", 3.0),
        ("revenue_growth_3m", "high", 3.0),
        ("revenue_growth_5m", "medium", 3.0),
        ("revenue_growth_9m", "very_high", 2.0),
    ],
    "margins_family": [
        ("gross_margin_ttm", "high", 3.0),
        ("ttm_operating_margin", "very_high", 3.0),
        ("net_margin_ttm", "very_high", 3.0),
    ],
    "roe_roa_family": [
        ("roe", "very_high", 0.03),
        ("roa", "high", 0.03),
    ],
    "cashflow_family": [
        ("operating_cash_to_revenue", "very_high", 0.02),
    ],
    "debt_family": [
        ("debt_to_asset", "very_high", 2.0),
        ("interest_coverage_ratio", "high", 0.5),
    ],
    "avg_prod_family": [("avg_prod_growth", "high", 5.0)],
    "avg_vol_family": [("avg_sales_vol_growth", "high", 5.0)],
}

_BT_GROUP_FAMILIES = {
    "operational_growth": ["revenue_growth_family", "avg_prod_family", "avg_vol_family"],
    "profitability": ["margins_family", "roe_roa_family"],
    "cashflow": ["cashflow_family"],
    "financial_strength": ["debt_family"],
}

_BT_DIRECTIONS = {
    "roe": "higher_better",
    "roa": "higher_better",
    "gross_margin_ttm": "higher_better",
    "ttm_operating_margin": "higher_better",
    "net_margin_ttm": "higher_better",
    "operating_cash_to_revenue": "higher_better",
    "debt_to_asset": "lower_better",
    "interest_coverage_ratio": "higher_better",
    "revenue_growth_1m": "higher_better",
    "revenue_growth_3m": "higher_better",
    "revenue_growth_5m": "higher_better",
    "revenue_growth_9m": "higher_better",
    "avg_prod_growth": "higher_better",
    "avg_sales_vol_growth": "higher_better",
}

_BT_MIN_GROUP_COVERAGE = 0.70
_BT_MIN_METRIC_COVERAGE = 0.50
_BT_MIN_METRIC_COVERAGE_IN_GROUP = 0.30


def _bt_is_finite(x):
    if isinstance(x, bool):
        return False
    if not isinstance(x, (int, float)):
        return False
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError, OverflowError):
        return False


def _bt_get_val(period, field):
    """Read a finite period metric, deriving CFO/revenue when possible.

    The derived cash-conversion ratio is diagnostic-only here.  The source
    pair is read from the same period record, but the exported Trend AI schema
    does not prove source-level fiscal-period alignment; callers must not
    treat this derivation as scoring-eligible evidence.
    """
    if not isinstance(period, dict):
        return None
    key_metrics = period.get("key_metrics") or {}
    v = key_metrics.get(field) if isinstance(key_metrics, dict) else None
    if _bt_is_finite(v):
        return float(v)
    if field == "operating_cash_to_revenue":
        cfo = key_metrics.get("operating_cash_flow") if isinstance(key_metrics, dict) else None
        revenue = key_metrics.get("revenue_quarterly") if isinstance(key_metrics, dict) else None
        if _bt_is_finite(cfo) and _bt_is_finite(revenue) and float(revenue) > 0:
            return float(cfo) / float(revenue)
    return None


def _bt_avg_family(period, family):
    vals = [_bt_get_val(period, family + "_" + str(i)) for i in range(1, 6)]
    present = [v for v in vals if v is not None]
    return sum(present) / len(present) if present else None


def _bt_parse_period_index(period_key):
    """Return canonical M1..M999 ordinal; never normalize or infer IDs."""
    if not isinstance(period_key, str):
        return None
    import re as _re_bt14
    if period_key != period_key.strip() or period_key != period_key.upper():
        return None
    m = _re_bt14.fullmatch(r"M([1-9][0-9]{0,2})", period_key)
    return int(m.group(1)) if m else None


def _bt_collect_points(periods, metric):
    points = []
    for pos, p in enumerate(periods):
        v = _bt_get_val(p, metric)
        if v is None:
            continue
        idx = _bt_parse_period_index(p.get("period"))
        if idx is None:
            continue
        points.append((idx, v))
    points.sort(key=lambda item: item[0])
    return points


def _bt_collect_points_avg(periods, family_prefix):
    points = []
    for pos, p in enumerate(periods):
        v = _bt_avg_family(p, family_prefix)
        if v is None:
            continue
        idx = _bt_parse_period_index(p.get("period"))
        if idx is None:
            continue
        points.append((idx, v))
    points.sort(key=lambda item: item[0])
    return points


def _bt_median(values):
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 == 1 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def _bt_theil_sen(points):
    n = len(points)
    if n < 2:
        return None
    slopes = []
    for i in range(n):
        for j in range(i + 1, n):
            dx = points[j][0] - points[i][0]
            if dx <= 0:
                continue
            slopes.append((points[j][1] - points[i][1]) / dx)
    return _bt_median(slopes)


def _bt_consistency(points, slope):
    n = len(points)
    if n < 2:
        return 0.0
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    mx = sum(xs) / n
    my = sum(ys) / n
    ss_tot = sum((y - my) ** 2 for y in ys)
    if ss_tot < 1e-12:
        return 1.0 if abs(slope) < 1e-9 else 0.0
    ss_res = sum((ys[i] - (my + slope * (xs[i] - mx))) ** 2
                 for i in range(n))
    return max(0.0, min(1.0, 1.0 - ss_res / ss_tot))


def _bt_trend_core(points, mat, direction):
    if len(points) < 3:
        return None
    slope = _bt_theil_sen(points)
    if slope is None:
        return None
    consistency = _bt_consistency(points, slope)
    if mat <= 0:
        return None
    raw = max(-5.0, min(5.0, slope * 3.0 / mat))
    base = math.tanh(raw)
    if direction == "lower_better":
        base = -base
    return {
        "slope": slope,
        "consistency": consistency,
        "delta_total": points[-1][1] - points[0][1],
        "signal": base * consistency,
        "n_points": len(points),
    }


def _bt_family_importance(members):
    imp_order = {"very_high": 4, "high": 3, "medium": 2, "low": 1}
    best = "medium"
    best_rank = 0
    for entry in members:
        imp = entry[1]
        rank = imp_order.get(imp, 0)
        if rank > best_rank:
            best = imp
            best_rank = rank
    return best


def _bt_analyze_family(periods, family_name):
    members = _BT_FAMILIES.get(family_name, [])
    member_signals = []
    for entry in members:
        metric = entry[0]
        imp = entry[1]
        mat = entry[2]
        if metric == "avg_prod_growth":
            points = _bt_collect_points_avg(periods, "prod_growth")
        elif metric == "avg_sales_vol_growth":
            points = _bt_collect_points_avg(periods, "sales_vol_growth")
        else:
            points = _bt_collect_points(periods, metric)
        direction = _BT_DIRECTIONS.get(metric, "higher_better")
        r = _bt_trend_core(points, mat, direction)
        if r is not None:
            member_record = {
                "metric": metric,
                "importance": imp,
                "signal": r["signal"],
                "slope": r["slope"],
                "consistency": r["consistency"],
            }
            if metric == "operating_cash_to_revenue":
                member_record["value_source"] = "key_metric_or_same_period_cfo_revenue_derivation"
                member_record["period_alignment"] = "not_independently_verified_diagnostic_only"
            member_signals.append(member_record)

    if not member_signals:
        return {
            "family": family_name,
            "status": "not_assessable",
            "signal": None,
            "disagreement": None,
            "n_present": 0,
            "n_members": len(members),
            "importance": _bt_family_importance(members),
            "members": [],
        }

    tw = sum(_BT_IMPORTANCE.get(m["importance"], 1.5) for m in member_signals)
    ws = sum(m["signal"] * _BT_IMPORTANCE.get(m["importance"], 1.5)
             for m in member_signals)
    family_signal = ws / tw if tw > 0 else 0.0

    if len(member_signals) >= 2:
        mean_sig = sum(m["signal"] for m in member_signals) / len(member_signals)
        var = sum((m["signal"] - mean_sig) ** 2 for m in member_signals) / len(member_signals)
        disagreement = math.sqrt(var)
    else:
        disagreement = 0.0

    return {
        "family": family_name,
        "status": "computed",
        "signal": family_signal,
        "disagreement": disagreement,
        "n_present": len(member_signals),
        "n_members": len(members),
        "importance": _bt_family_importance(members),
        "members": member_signals,
    }


def _bt_aggregate_group(family_results):
    total_w = sum(_BT_IMPORTANCE.get(fr["importance"], 1.5)
                  for fr in family_results if fr["n_members"] > 0)
    present_w = sum(_BT_IMPORTANCE.get(fr["importance"], 1.5)
                    for fr in family_results if fr["status"] == "computed")
    mc = present_w / total_w if total_w > 0 else 0.0

    if mc < _BT_MIN_METRIC_COVERAGE_IN_GROUP:
        return {
            "status": "insufficient_metric_coverage",
            "score": None,
            "metric_coverage": round(mc, 3),
            "families": family_results,
            "material_improved": 0,
            "material_weakened": 0,
        }

    tw = ws = 0.0
    mi = mw = 0
    for fr in family_results:
        if fr["status"] != "computed":
            continue
        w = _BT_IMPORTANCE.get(fr["importance"], 1.5)
        tw += w
        ws += fr["signal"] * w
        if fr["signal"] > 0.2:
            mi += 1
        elif fr["signal"] < -0.2:
            mw += 1

    if tw == 0:
        return {
            "status": "insufficient_data",
            "score": None,
            "metric_coverage": round(mc, 3),
            "families": family_results,
            "material_improved": 0,
            "material_weakened": 0,
        }

    score = 50.0 + 50.0 * (ws / tw)
    score = max(0.0, min(100.0, score))
    return {
        "status": "computed",
        "score": round(score, 1),
        "metric_coverage": round(mc, 3),
        "material_improved": mi,
        "material_weakened": mw,
        "families": family_results,
    }


def _bt_analyze_impl(periods, temporal_valid=None, temporal_result=None):
    # TAI-04 (2026-11-07): structured temporal_result dict.
    # Legacy temporal_valid (bool) kept for backward compat.
    _evidence = "standard"
    if isinstance(temporal_result, dict):
        if temporal_result.get("valid") is not True:
            return {
                "status": "temporal_invalid",
                "score": None,
                "partial_score": None,
                "direction": "unknown",
                "n": len(periods) if periods else 0,
                "reason": temporal_result.get("reason") or "temporal_invalid",
                "evidence_sufficiency": temporal_result.get("evidence_sufficiency"),
                "fundamental_temporal_integrity": temporal_result,
                "groups": {},
            }
        _evidence = temporal_result.get("evidence_sufficiency") or "standard"
    elif temporal_valid is not True:
        if temporal_valid is None:
            logger.warning("F-184: _bt_analyze called without temporal_result/temporal_valid; fail-closed")
        return {
            "status": "temporal_invalid",
            "score": None,
            "partial_score": None,
            "direction": "unknown",
            "n": len(periods) if periods else 0,
            "reason": ("temporal_comparison_invalid"
                       if temporal_valid is False
                       else "temporal_comparison_not_verified"),
            "groups": {},
        }

    if not periods or len(periods) < 2:
        return {
            "status": "insufficient_history",
            "score": None,
            "partial_score": None,
            "direction": "unknown",
            "n": len(periods) if periods else 0,
            "evidence_sufficiency": "insufficient",
            "groups": {},
        }

    if len(periods) == 2:
        # TAI-04: 2 periods is preliminary, not temporal_invalid.
        return {
            "status": "computed",
            "score": None,
            "partial_score": None,
            "direction": "unknown",
            "n": 2,
            "reason": "min_three_points_for_slope",
            "evidence_sufficiency": _evidence,
            "groups": {},
        }

    # TAI-05 (2026-11-07): validate weights before use.
    _weights_valid = True
    _weights_err = None
    for _gw, _gwv in _BT_GROUP_WEIGHTS.items():
        if isinstance(_gwv, bool) or not isinstance(_gwv, (int, float)):
            _weights_valid = False; _weights_err = _gw + ':not_numeric'; break
        if not math.isfinite(_gwv):
            _weights_valid = False; _weights_err = _gw + ':non_finite'; break
        if _gwv < 0:
            _weights_valid = False; _weights_err = _gw + ':negative'; break
    if not _weights_valid:
        return {
            "status": "invalid_weights",
            "score": None,
            "partial_score": None,
            "direction": "unknown",
            "n": len(periods),
            "insufficient_reason": "weights_config_invalid",
            "weights_error": _weights_err,
            "evidence_sufficiency": _evidence,
            "groups": {},
        }

    group_results = {}
    group_coverage_num = 0.0
    total_group_weight = sum(_BT_GROUP_WEIGHTS.values())

    for g, weight in _BT_GROUP_WEIGHTS.items():
        families = _BT_GROUP_FAMILIES.get(g, [])
        family_results = [_bt_analyze_family(periods, fam) for fam in families]
        res = _bt_aggregate_group(family_results)
        res["weight"] = weight
        # TAI-05 (2026-11-07): explicit missing_reason per group.
        if res["status"] == "computed":
            res["missing_reason"] = None
        elif res["status"] == "insufficient_metric_coverage":
            res["missing_reason"] = "metrics_unavailable"
        elif res["status"] == "insufficient_data":
            res["missing_reason"] = "not_applicable_or_no_data"
        else:
            res["missing_reason"] = res.get("status", "unknown")
        if res["status"] == "computed":
            group_coverage_num += weight
        group_results[g] = res

    group_coverage = group_coverage_num / total_group_weight

    mc_num = mc_den = 0.0
    for g, weight in _BT_GROUP_WEIGHTS.items():
        mc = group_results[g].get("metric_coverage", 0.0) or 0.0
        mc_num += mc * weight
        mc_den += weight
    metric_coverage = mc_num / mc_den if mc_den > 0 else 0.0

    overall_delta = 0.0
    eff_w = 0.0
    for g, weight in _BT_GROUP_WEIGHTS.items():
        if group_results[g]["status"] != "computed":
            continue
        gd = (group_results[g]["score"] - 50.0) / 50.0
        overall_delta += gd * weight
        eff_w += weight

    # TAI-05 / F-185 (2026-11-07): guard MUST precede division.
    # If all groups are missing, return insufficient_data early.
    if eff_w == 0:
        return {
            "status": "insufficient_data",
            "score": None,
            "partial_score": None,
            "direction": "unknown",
            "group_coverage": 0.0,
            "metric_coverage": round(metric_coverage, 3),
            "n": len(periods),
            "insufficient_reason": "no_computed_groups",
            "confidence_penalty": "missing_data",
            "evidence_sufficiency": _evidence,
            "groups": group_results,
        }

    # TAI-05: normalize by eff_w. eff_w > 0 guaranteed here.
    overall_score = 50.0 + 50.0 * (overall_delta / eff_w)
    overall_score = max(0.0, min(100.0, overall_score))
    partial_score = overall_score

    # TAI-05 (2026-11-07): metadata-only confidence penalty.
    # Does NOT change score; downstream may reduce trust.
    _mr = [r.get("missing_reason") for r in group_results.values()]
    if any(x == "not_applicable_or_no_data" for x in _mr):
        _conf_pen = "missing_data"
    elif any(x == "metrics_unavailable" for x in _mr):
        _conf_pen = "partial_coverage"
    else:
        _conf_pen = None

    if group_coverage < _BT_MIN_GROUP_COVERAGE or metric_coverage < _BT_MIN_METRIC_COVERAGE:
        return {
            "status": "insufficient_coverage",
            "score": None,
            "partial_score": (round(partial_score, 1)
                              if partial_score is not None else None),
            "direction": "unknown",
            "group_coverage": round(group_coverage, 3),
            "metric_coverage": round(metric_coverage, 3),
            "n": len(periods),
            "confidence_penalty": _conf_pen,
            "evidence_sufficiency": _evidence,
            "groups": group_results,
        }

    score = round(overall_score, 1)
    if score > 60:
        direction = "improving"
    elif score < 40:
        direction = "weakening"
    else:
        direction = "neutral"

    return {
        "status": "computed",
        "score": score,
        "partial_score": None,
        "direction": direction,
        "group_coverage": round(group_coverage, 3),
        "metric_coverage": round(metric_coverage, 3),
        "n": len(periods),
        "confidence_penalty": _conf_pen,
        "evidence_sufficiency": _evidence,
        "groups": group_results,
    }


def _bt_evidence_coverage(periods):
    """Coverage of BPT metrics with explicit field-level source evidence.

    The historical Trend AI export generally lacks this evidence; in that case
    evidence coverage is zero while diagnostic coverage may remain positive.
    """
    total = verified = 0
    for period in periods or []:
        if not isinstance(period, dict):
            continue
        metrics = period.get("key_metrics")
        if not isinstance(metrics, dict):
            continue
        evidence_map = period.get("field_evidence")
        if not isinstance(evidence_map, dict):
            evidence_map = period.get("field_period_identity")
        if not isinstance(evidence_map, dict):
            evidence_map = {}
        for field, value in metrics.items():
            if value is None or isinstance(value, bool):
                continue
            if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                continue
            total += 1
            ev = evidence_map.get(field)
            if not isinstance(ev, dict):
                continue
            status = str(ev.get("status", "")).upper()
            authenticity = str(ev.get("source_authenticity_status", "")).upper()
            source_ref = ev.get("source_ref")
            period_key = ev.get("period_key")
            period_end = ev.get("period_end") or ev.get("period_end_date")
            if (status in {"VERIFIED", "PASS", "VERIFIED_WITH_EVIDENCE"}
                    and authenticity in {"VERIFIED", "PASS", "ATTESTED"}
                    and isinstance(source_ref, str) and source_ref.strip()
                    and period_key == period.get("period")
                    and isinstance(period_end, str) and period_end):
                verified += 1
    return round(verified / total, 3) if total else 0.0


def _bt_analyze(periods, temporal_valid=None, temporal_result=None):
    """BPT public boundary: retain diagnostic score, expose evidence coverage."""
    result = _bt_analyze_impl(periods, temporal_valid, temporal_result)
    if not isinstance(result, dict):
        return result
    diagnostic_coverage = result.get("metric_coverage", 0.0)
    result["diagnostic_coverage"] = diagnostic_coverage
    result["evidence_coverage"] = _bt_evidence_coverage(periods)
    result["coverage_authority"] = "DIAGNOSTIC_ONLY"
    result["score_authority"] = "DIAGNOSTIC_ONLY"
    result["final_score_influence"] = False
    return result

class ColoredTreeTable(tk.Frame):
    """
    جدول سفارشی با قابلیت:
    - رنگ‌آمیزی سلولی
    - اسکرول موس
    - مرتب‌سازی با کلیک روی هدر
    - تراز صحیح ستون‌ها با استفاده از Grid
    """
    def __init__(self, parent, columns, headers, column_widths=None, row_height=1,
                 header_click_callback=None, row_double_click_callback=None,
                 row_single_click_callback=None,
                 use_uniform=True, flex_columns=None):
        super().__init__(parent, bg='#ffffff')
        self.columns = columns
        self.headers = headers
        self.column_widths = column_widths or {}
        self.use_uniform = use_uniform
        self.flex_columns = flex_columns
        self.row_height = row_height
        self.header_click_callback = header_click_callback
        self.row_double_click_callback = row_double_click_callback
        # app1 (Change 1): single-click callback for row selection
        self.row_single_click_callback = row_single_click_callback
        # P6e-ROBUST: manual double-click detection for Android/touch
        self._last_click_time = {}
        self._double_click_threshold = 0.5  # seconds

        # ----- چیدمان اصلی با Grid -----
        self.main_container = tk.Frame(self, bg='#ffffff')
        self.main_container.pack(fill='both', expand=True)

        self.main_container.rowconfigure(1, weight=1)
        self.main_container.columnconfigure(0, weight=1)

        # هدر
        # app18: header inside a canvas so it scrolls horizontally
        # with body rows. Prevents header/body misalignment when the
        # user scrolls right to see later columns. Prior structure
        # put header_frame outside canvas (grid row 0), so horizontal
        # scroll of body moved rows but not headers.
        self.header_canvas = tk.Canvas(
            self.main_container, bg='#34495e',
            highlightthickness=0, height=30,
        )
        self.header_canvas.grid(row=0, column=0, sticky='ew')
        self.header_frame = tk.Frame(self.header_canvas, bg='#34495e')
        self._header_window = self.header_canvas.create_window(
            (0, 0), window=self.header_frame, anchor='nw'
        )

        # Canvas و Scrollbar
        self.canvas = tk.Canvas(self.main_container, bg='#ffffff', highlightthickness=0)
        self.canvas.grid(row=1, column=0, sticky='nsew')
        self.scrollbar = ttk.Scrollbar(self.main_container, orient='vertical',
                                       command=self.canvas.yview)
        self.scrollbar.grid(row=1, column=1, sticky='ns')
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        # app82: horizontal scrollbar for wide tables
        # app18: sync header_canvas horizontal scroll with main canvas
        self.h_scrollbar = ttk.Scrollbar(self.main_container, orient='horizontal',
                                         command=self._on_h_scrollbar)
        self.h_scrollbar.grid(row=2, column=0, sticky='ew')
        self.canvas.configure(xscrollcommand=self._on_xscroll)

        # قاب ردیف‌ها داخل Canvas
        self.rows_frame = tk.Frame(self.canvas, bg='#ffffff')
        self._rows_window = self.canvas.create_window((0, 0), window=self.rows_frame,
                                                      anchor='nw')

        # ساخت هدر
        self._build_header()

        # اتصال رویدادها
        self.rows_frame.bind("<Configure>", self._on_frame_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

        # اسکرول موس
        self.canvas.bind("<Enter>", lambda e: self._bind_mousewheel())
        self.canvas.bind("<Leave>", lambda e: self._unbind_mousewheel())

    def _build_header(self):
        """ساخت هدر با Grid و وزن یکسان برای ستون‌ها."""
        # app83: track header labels for sort indicator
        self._header_labels = {}
        self._sort_column = None
        self._sort_ascending = True
        for col_idx, col in enumerate(self.columns):
            _hdr_raw = self.headers.get(col, col)
            _w = self.column_widths.get(col, 0)
            # app7c: truncate header text to locked column width
            # in compact (landscape) mode.
            if self.flex_columns is not None and _w > 1 and len(_hdr_raw) > _w:
                _hdr_raw = _hdr_raw[:_w - 1] + '…'
            # app13: use Tahoma 6 in compact mode for visibility
            _hdr_font = ("Tahoma", 6, "bold") if self.flex_columns is not None else ("Tahoma", 4, "bold")  # app18: reverted
            lbl = tk.Label(
                self.header_frame,
                text=fa(_hdr_raw),
                font=("Tahoma", globals().get('COMPARISON_FONT_SIZE_HEADER', 3), "bold"),
                bg='#34495e', fg='white',
                width=_w,
                anchor='center',
                cursor='hand2'
            )
            lbl.grid(row=0, column=col_idx, sticky='nsew', padx=0, pady=1)
            if self.use_uniform:
                self.header_frame.columnconfigure(col_idx, weight=1, uniform='col')
            elif self.flex_columns is not None:
                _w = 1 if col in self.flex_columns else 0
                self.header_frame.columnconfigure(col_idx, weight=_w)
            else:
                self.header_frame.columnconfigure(col_idx, weight=1)
            self._header_labels[col] = lbl
            if self.header_click_callback:
                lbl.bind("<Button-1>", lambda e, c=col: self.header_click_callback(c))

    def set_sort_indicator(self, column, ascending):
        """app83: نمایش نشانگر ▲/▼ روی ستون sort شده."""
        if not hasattr(self, "_header_labels"):
            return
        for col, lbl in self._header_labels.items():
            base = fa(self.headers.get(col, col))
            if col == column:
                suffix = " ▲" if ascending else " ▼"
                try:
                    lbl.config(text=base + suffix)
                except Exception:
                    pass
            else:
                try:
                    lbl.config(text=base)
                except Exception:
                    pass
        self._sort_column = column
        self._sort_ascending = ascending

    def _on_frame_configure(self, event=None):
        """به‌روزرسانی ناحیه اسکرول وقتی ردیف‌ها تغییر می‌کنند."""
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event):
        """هماهنگ‌سازی عرض ردیف‌ها با عرض Canvas."""
        # app82: allow rows to exceed canvas for horizontal scroll
        try:
            req_w = self.rows_frame.winfo_reqwidth()
        except Exception:
            req_w = 0
        width = max(event.width, req_w)
        self.canvas.itemconfig(self._rows_window, width=width)
        # app18: sync header width + scrollregion with body width
        try:
            self.header_canvas.itemconfig(self._header_window, width=width)
            self.header_canvas.configure(
                scrollregion=self.header_canvas.bbox("all")
            )
        except Exception:
            pass

    def _bind_mousewheel(self):
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind_all("<Button-4>", self._on_mousewheel)
        self.canvas.bind_all("<Button-5>", self._on_mousewheel)

    def _unbind_mousewheel(self):
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _on_mousewheel(self, event):
        if event.num == 4 or event.delta > 0:
            self.canvas.yview_scroll(-1, "units")
        elif event.num == 5 or event.delta < 0:
            self.canvas.yview_scroll(1, "units")

    def _on_xscroll(self, *args):
        """app18: sync header horizontal scroll with body."""
        try:
            self.h_scrollbar.set(*args)
        except Exception:
            pass
        try:
            if args:
                self.header_canvas.xview_moveto(args[0])
        except Exception:
            pass

    def _on_h_scrollbar(self, *args):
        """app18: horizontal scrollbar moves both header and body."""
        self.canvas.xview(*args)
        try:
            self.header_canvas.xview(*args)
        except Exception:
            pass

    def insert_row(self, values: dict, tags: dict = None, row_id: str = None,
                   is_selected: bool = False):
        """
        افزودن یک ردیف به جدول.
        values: دیکشنری ستون -> متن
        tags: دیکشنری ستون -> رنگ پس‌زمینه
        row_id: شناسه اختیاری برای single/double-click binding.
        is_selected: اگر True باشد، ردیف با رنگ و حاشیه متمایز نمایش داده می‌شود.
        """
        row_frame = tk.Frame(self.rows_frame, bg='#ffffff')
        # B2.14: increase vertical row spacing (3 -> 5)
        row_frame.pack(fill='x', pady=COMPARISON_ROW_PADY)

        # app1 (Change 1): selection colors
        _SELECTED_BG = '#3498db'
        _SELECTED_FG = '#ffffff'

        for col_idx, col in enumerate(self.columns):
            text = values.get(col, '')
            if is_selected:
                bg = _SELECTED_BG
                fg = _SELECTED_FG
            else:
                bg = tags.get(col, '#ffffff') if tags else '#ffffff'
                fg = '#2c3e50' if bg == '#ffffff' else '#000000'
            _w = self.column_widths.get(col, 0)
            # app7c: truncate row text to locked column width
            # in compact (landscape) mode.
            if self.flex_columns is not None and _w > 1:
                if isinstance(text, str) and len(text) > _w:
                    text = text[:_w - 1] + '…'
            # app13: use Tahoma 6 in compact mode for visibility
            _row_font = ("Tahoma", 6) if self.flex_columns is not None else ("Tahoma", 4)  # app18: reverted
            _relief = 'solid' if is_selected else 'ridge'
            _bd = 2 if is_selected else 1
            lbl = tk.Label(
                row_frame,
                text=text,
                font=("Tahoma", globals().get('COMPARISON_FONT_SIZE_ROW', 3)),
                bg=bg, fg=fg,
                width=_w,
                anchor='center',
                relief=_relief, bd=_bd
            )
            lbl.grid(row=0, column=col_idx, sticky='nsew', padx=0, pady=0)
            if self.use_uniform:
                row_frame.columnconfigure(col_idx, weight=1, uniform='col')
            elif self.flex_columns is not None:
                _w = 1 if col in self.flex_columns else 0
                row_frame.columnconfigure(col_idx, weight=_w)
            else:
                row_frame.columnconfigure(col_idx, weight=1)

            # app2: single-click only. Double-click wiring removed per user request.
            if self.row_single_click_callback and row_id is not None:
                def _on_click(e, rid=row_id):
                    try:
                        self.row_single_click_callback(rid)
                    except Exception as _err:
                        import logging
                        logging.getLogger(__name__).error(
                            f"P6e: single-click callback failed for '{rid}': {_err}",
                            exc_info=True
                        )
                lbl.bind("<Button-1>", _on_click)

    def clear_rows(self):
        for widget in self.rows_frame.winfo_children():
            widget.destroy()

def _apply_temporal_direction_assertion(aggregate_trend, temporal_integrity):
    """Assert score-history direction using the user-defined M axis only.

    Index/benchmark temporal trust is a separate domain and never blocks
    fundamental/score trend chronology.
    """
    if not isinstance(aggregate_trend, dict):
        return aggregate_trend
    out = dict(aggregate_trend)
    labels = []
    for segment in out.get("per_segment") or []:
        if isinstance(segment, dict) and isinstance(segment.get("periods"), list):
            labels.extend(segment["periods"])
    if not labels:
        labels = [out.get("first_period"), out.get("last_period")]
    import re
    ordinals = []
    for label in labels:
        if not isinstance(label, str):
            continue
        if label == "M":
            ordinals = []
            break
        match = re.fullmatch(r"M([1-9][0-9]{0,2})", label)
        if not match:
            ordinals = []
            break
        ordinals.append(int(match.group(1)))
    unique_ordered = (len(ordinals) >= 2 and len(set(ordinals)) == len(ordinals)
                      and ordinals == sorted(ordinals))
    config_uniform = out.get("config_uniform") is True
    if unique_ordered and config_uniform:
        label_gaps = [
            {"from": f"M{a}", "to": f"M{b}",
             "skipped_labels": [f"M{x}" for x in range(a+1,b)]}
            for a,b in zip(ordinals, ordinals[1:]) if b-a > 1
        ]
        n = len(ordinals)
        direction = out.get("direction")
        direction_ok = direction in {"up", "down", "stable", "improving", "weakening", "neutral"}
        confidence = "standard" if n >= 4 else "provisional" if n >= 3 else "preliminary"
        out.update({
            "direction_asserted": direction if direction_ok and n >= 3 else None,
            "direction_status": "ACTIVE_DIAGNOSTIC" if direction_ok and n >= 3 else "PRELIMINARY",
            "direction_confidence": confidence,
            "score_temporal_label_discontinuities_ignored": label_gaps,
            "direction_reason": "user_defined_M_axis_valid; index_alpha_trust_not_applicable",
            "score_temporal_basis": "user_defined_M_axis",
            "score_temporal_observation_count": n,
            "score_temporal_minimum_observations": 2,
            "score_temporal_evidence_sufficiency": "STANDARD" if n >= 4 else "LIMITED" if n >= 3 else "PRELIMINARY",
            "score_temporal_missing_periods": [],
            "score_temporal_coverage": "CONTIGUOUS",
            "index_alpha_temporal_validity": (temporal_integrity.get("temporal_comparison_valid")
                if isinstance(temporal_integrity, dict) else None),
        })
    else:
        out.update({
            "direction_asserted": None,
            "direction_status": "UNKNOWN",
            "direction_confidence": "unknown",
            "direction_reason": "invalid_M_sequence_or_mixed_config",
            "score_temporal_basis": "user_defined_M_axis",
            "score_temporal_observation_count": len(ordinals),
            "score_temporal_missing_periods": [],
            "score_temporal_coverage": "INSUFFICIENT",
            "index_alpha_temporal_validity": (temporal_integrity.get("temporal_comparison_valid")
                if isinstance(temporal_integrity, dict) else None),
        })
    return out


class DisplayMixin:
    """میکسین نمایش نتایج، پاپ‌آپ تحلیلی، مقایسه، نمودار و خروجی AI"""

    # ========================================================================
    # Canonical Access Layer
    # ========================================================================
    @staticmethod
    def _to_number(value):
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            val = float(value)
            return val if math.isfinite(val) else None
        if isinstance(value, dict):
            val = value.get('score')
            if val is None:
                val = value.get('value')
            return DisplayMixin._to_number(val)
        return None

    @staticmethod
    def _normalize_result_for_display(r):
        """app492: convert AnalysisResult to dict, or return dict as-is.
        
        This is called at display entry points (portfolio, trend) where
        the code originally assumed dict but may receive AnalysisResult
        from pipeline.run().
        
        Keeps nested dict access (.get, ['key']) safe across both types.
        """
        if isinstance(r, dict):
            return r
        if r is None:
            return {}
        # AnalysisResult → dict
        d = {}
        for attr in ('symbol', 'final_score', 'final_score_canonical',
                     'recommendation', 'classification', 'confidence',
                     'risk_level', 'risk_score', 'risk_components',
                     'version', 'annual_inflation',
                     'final_stars', 'stars_basis', 'gate_rule',
                     'decision_usable', 'narrative', 'enhanced_narrative',
                     'badges', 'raw_data', 'cleaned_data', 'flags',
                     'module_scores', 'effect_summary', 'determinism_note',
                     'fallbacks', 'trend_state', 'config_hash',
                     'overall_decision_risk_level'):
            if hasattr(r, attr):
                v = getattr(r, attr, None)
                if not callable(v):
                    d[attr] = v
        # Aliases and nested attrs
        if hasattr(r, '_decision_state'):
            d['_decision_state'] = getattr(r, '_decision_state', None)
            if isinstance(d['_decision_state'], dict):
                d['decision_state'] = d['_decision_state']
                # Lift final_score to top-level dict for GUI extraction
                if 'final_score' in d['_decision_state']:
                    d.setdefault('final_score_canonical',
                                  d['_decision_state']['final_score'])
                    d.setdefault('final_score',
                                  d['_decision_state']['final_score'])
        for attr in ('_score_pipeline', '_dynamic_weights',
                     '_industry_resolution', '_decision_confidence',
                     '_decision_trace', '_risk_details', '_calibration',
                     '_breadth', '_derived', '_opportunity_state',
                     '_narrative_dict', '_data_sufficiency'):
            if hasattr(r, attr):
                v = getattr(r, attr, None)
                if v is not None and not callable(v):
                    d[attr.lstrip('_')] = v
                    d[attr] = v
        # Ensure metadata dict exists
        if 'metadata' not in d or not isinstance(d.get('metadata'), dict):
            d['metadata'] = {
                'symbol': getattr(r, 'symbol', None),
                'version': getattr(r, 'version', None),
                'config_hash': getattr(r, 'config_hash', None),
            }
        return d

    @staticmethod
    def _get_canonical_final_score(result):
        """Return only a contract-authorized score; ambiguous inputs fail closed.

        Dict payloads share the exact Mode A / Mode+ validator used by
        comparison projections. Object payloads must expose a canonical score;
        legacy final_score and decision-state fallbacks are not authorities.
        """
        if result is None:
            return None

        if isinstance(result, dict):
            error, score = _comparison_score_error(result)
            return None if error is not None else score

        canonical = getattr(result, "final_score_canonical", None)
        if isinstance(canonical, bool) or not isinstance(canonical, (int, float)):
            return None
        canonical = float(canonical)
        if not math.isfinite(canonical) or not 0.0 <= canonical <= 100.0:
            return None

        # If an object publishes a legacy alias, it must agree with canonical.
        alias = getattr(result, "final_score", None)
        if alias is not None:
            if isinstance(alias, bool) or not isinstance(alias, (int, float)):
                return None
            alias = float(alias)
            if (not math.isfinite(alias) or not 0.0 <= alias <= 100.0
                    or not math.isclose(alias, canonical, rel_tol=0.0, abs_tol=1e-9)):
                return None
        return canonical

    @staticmethod

    @staticmethod
    def _get_stability(result):
        if not isinstance(result, dict):
            return None
        conf = result.get('confidence')
        if not isinstance(conf, dict):
            return None
        breakdown = conf.get('confidence_breakdown')
        if isinstance(breakdown, dict):
            stab = DisplayMixin._to_number(breakdown.get('stability'))
            if stab is not None:
                return stab
        return DisplayMixin._to_number(conf.get('stability'))

    @staticmethod
    def _get_module_score(result, module):
        if not isinstance(result, dict):
            return None
        ms = result.get('module_scores')
        if not isinstance(ms, dict):
            return None
        detail = ms.get(module)
        if isinstance(detail, dict):
            return DisplayMixin._to_number(detail.get('score'))
        return None

    @staticmethod

    @staticmethod
    def _get_grade(result):
        if not isinstance(result, dict):
            return ''
        fd = result.get('final_decision')
        if isinstance(fd, dict):
            grade = fd.get('decision_grade')
            if grade and isinstance(grade, str):
                return grade
        decision = result.get('decision')
        if isinstance(decision, dict):
            grade = decision.get('decision_grade')
            if grade and isinstance(grade, str):
                return grade
        grade = result.get('decision_grade')
        if grade and isinstance(grade, str):
            return grade
        return ''

    @staticmethod

    @staticmethod
    def _get_score_tag(final_score):
        if final_score is None:
            return ''
        if final_score >= 70:
            return 'score_above_70'
        elif final_score >= 65:
            return 'score_65_70'
        elif final_score >= 60:
            return 'score_60_65'
        elif final_score >= 50:
            return 'score_50_60'
        else:
            return 'score_below_50'

    @staticmethod
    def _normalize_period_label(period_str):
        # app_F22e (2026-11-09): _normalize_period_label M-only; O rejected.
        # Returns (normalized_Mnn, trace_dict_or_None).
        #   M1..M999   -> (Mnn, None)              [canonical]
        #   M01..M09   -> rejected (noncanonical)
        #   M0/M00/M001/M1000/W6/O1/etc -> None    [invalid]
        # O-prefix removed per owner directive 2026-11-09. Any O-labeled
        # trend_ai on disk will be rejected with reason='invalid_label'.
        # Confirmed safe: 0 O-labeled files in current CWD.
        if not isinstance(period_str, str):
            return None, {'reason': 'non_string', 'original': repr(period_str)}
        s = period_str
        if not s:
            return None, {'reason': 'empty', 'original': period_str}
        if s != s.strip() or s != s.upper():
            return None, {'reason': 'non_canonical_format', 'original': period_str}
        if s == 'M':
            return 'M', None
        m = re.match(r'^M([1-9]\d{0,2})$', s)
        if m:
            return 'M' + m.group(1), None
        return None, {'reason': 'invalid_label', 'original': period_str}

    @classmethod
    def _classify_and_sort_periods(cls, periods):
        # TAI-01/02: validate + sort + dedupe by Mnn ordinal.
        # Duplicate ordinals (e.g. M5 and O5) are BOTH rejected.
        if not isinstance(periods, list):
            return [], [{'period': None, 'reason': 'input_not_list'}]
        by_ordinal = {}
        rejected = []
        for p in periods:
            if not isinstance(p, dict):
                rejected.append({'period': None, 'reason': 'not_a_dict'})
                continue
            raw = p.get('period')
            norm, trace = cls._normalize_period_label(raw)
            if norm is None:
                rejected.append({
                    'period': raw,
                    'reason': (trace or {}).get('reason', 'invalid'),
                })
                continue
            ordinal = -1 if norm == 'M' else int(norm[1:])
            by_ordinal.setdefault(ordinal, []).append({
                'period': norm, 'ordinal': ordinal, 'data': p, 'raw': raw,
            })
        valid = []
        for ordinal in sorted(by_ordinal.keys()):
            entries = by_ordinal[ordinal]
            if len(entries) > 1:
                raws = [e['raw'] for e in entries]
                for e in entries:
                    rejected.append({
                        'period': e['raw'],
                        'normalized': e['period'],
                        'reason': 'duplicate_ordinal',
                        'ordinal': ordinal,
                        'conflict_with': [r for r in raws if r != e['raw']],
                    })
                continue
            valid.append({
                'period': entries[0]['period'],
                'ordinal': ordinal,
                'data': entries[0]['data'],
            })
        return valid, rejected

    @staticmethod
    def _period_sort_key(period_str):
        # app_F22e (2026-11-09): _period_sort_key M-only; O rejected.
        # Owner directive 2026-11-09: complete O removal. W and other
        # labels pushed to end (sortable for display only). Only M1..M999
        # is canonical; anything else falls to bottom of sort.
        if not isinstance(period_str, str):
            return (999999, 0)
        s = period_str.strip().upper()
        # app_F22f (2026-11-09): regex ^M([1-9]\d{0,2})$ rejects M0,
        # M00, M000, M1000 per ADR-002 (M1..M999 only). Prior F22e
        # left ^M(\d+)$ here, allowing M0 -> (0, 0) sort-first leak.
        if s == 'M':
            return (0, -1)
        m = re.match(r'^M([1-9]\d{0,2})$', s)
        if m:
            return (0, int(m.group(1)))
        return (999999, 0)

    # ========================================================================
    # ✅ FIX-RANK-002/003: Rank trajectory based on PERCENTILE
    # ========================================================================
    @staticmethod
    def _rank_to_percentile(rank, universe_size):
        """
        تبدیل rank خام به percentile در [0, 1].
        1.0 = بهترین، 0.0 = بدترین.
        اگر universe_size <= 1 باشد، 1.0 برگردانده می‌شود.
        """
        try:
            rank = int(rank)
            universe_size = int(universe_size)
        except (TypeError, ValueError):
            return None
        if universe_size <= 1:
            return 1.0
        if rank < 1:
            rank = 1
        if rank > universe_size:
            rank = universe_size
        return (universe_size - rank) / (universe_size - 1)

    @staticmethod
    def _compute_universe_churn(prev_members, curr_members):
        """
        app64: symmetric universe churn between two membership sets.

        churn = max(1 - |intersection|/|prev|, 1 - |intersection|/|curr|)

        Returns 1.0 if either set is empty.
        """
        if not prev_members or not curr_members:
            return 1.0
        intersection = prev_members & curr_members
        churn_prev = 1.0 - len(intersection) / len(prev_members)
        churn_curr = 1.0 - len(intersection) / len(curr_members)
        return max(churn_prev, churn_curr)

    def _compute_rank_trajectory(self, sym):
        """app94: cached wrapper around _compute_rank_trajectory_impl.

        The trajectory depends only on internal state set by
        _show_comparison_page. That state is stable for the lifetime
        of one table render. Caching eliminates redundant 3x
        recomputation per symbol.
        """
        _cache = getattr(self, '_trajectory_cache', None)
        if _cache is None:
            _cache = {}
            self._trajectory_cache = _cache
        # A-10: cache key includes folder so cross-folder runs
        # cannot return stale trajectories.
        # app3: fingerprint also binds the key to the data
        # snapshot that produced this trajectory.
        _folder = getattr(self, '_comparison_folder', '') or ''
        _fingerprint = getattr(
            self, '_trajectory_data_fingerprint', ''
        ) or ''
        _key = (str(sym), str(_folder), str(_fingerprint))
        if _key in _cache:
            return _cache[_key]
        result = self._compute_rank_trajectory_impl(sym)
        _cache[_key] = result
        return result

    def _compute_rank_trajectory_impl(self, sym):
        """
        Rank Trajectory — diagnostic-only (FIX-RANK-002/003).

        از percentile به‌جای rank خام استفاده می‌شود تا مقایسه بین
        snapshotها با universe متفاوت معنادار باشد.

        Returns:
            {'pattern': str, 'score': float|None,
             'n_obs': int, 'interpretation': str}
        """
        ordered_keys = ['prev4', 'prev3', 'prev2', 'prev', 'overall']
        percentiles = []
        used_keys = []  # app64

        universe_map = getattr(self, '_comparison_universe_by_index', {}) or {}
        members_map = getattr(self, '_comparison_universe_members_by_index', {}) or {}  # app64

        for key in ordered_keys:
            _rank_by_index = getattr(self, "_comparison_rank_by_index", {}) or {}
            rmap = _rank_by_index.get(key, {})
            if sym not in rmap:
                continue
            umap = universe_map.get(key, {})
            universe = umap.get(sym)
            # C-04: if universe is unknown for this (sym, key), skip.
            # Do NOT fall back to len(rmap) — that guesses the
            # universe size and produces a misleading percentile.
            if universe is None:
                continue
            pct = self._rank_to_percentile(rmap[sym], universe)
            if pct is None:
                continue
            percentiles.append(pct)
            used_keys.append(key)  # app64

        n = len(percentiles)
        if n < 2:
            return {
                'pattern': '—',
                'score': None,
                'n_obs': n,
                'interpretation': 'insufficient_data',
            }

        # app64: universe churn guard
        _churn_values = []
        _removed_set5 = set()
        _added_set5 = set()
        for _i in range(1, len(used_keys)):
            _prev_m = members_map.get(used_keys[_i - 1], set())
            _curr_m = members_map.get(used_keys[_i], set())
            if not _prev_m or not _curr_m:
                continue
            _churn_values.append(
                self._compute_universe_churn(_prev_m, _curr_m)
            )
            # app5: track which symbols left/joined universe
            _removed_set5 |= (_prev_m - _curr_m)
            _added_set5 |= (_curr_m - _prev_m)

        _max_churn = max(_churn_values) if _churn_values else 0.0
        _churn_warning = _max_churn > _TRAJECTORY_UNIVERSE_CHURN_THRESHOLD

        deltas = [percentiles[i] - percentiles[i - 1] for i in range(1, n)]
        # app52: canonical alignment with relative_trend_engine
        # (simple mean, 50.0 amplitude, no consistency weighting,
        #  strict > / < for pattern)
        mean_d = sum(deltas) / len(deltas)

        direction_score = 50.0 + 50.0 * math.tanh(
            mean_d * _TRAJECTORY_TANH_FACTOR)

        if n == 2:
            interpretation = "direction_only"
        else:
            sign_changes = sum(
                1 for i in range(1, len(deltas))
                if deltas[i] * deltas[i - 1] < 0
            )
            interpretation = (
                "direction_with_hint" if n == 3
                else "direction_and_consistency"
            )

        score = max(0.0, min(100.0, direction_score))

        pattern = ''.join(
            '▲' if d > _TRAJECTORY_FLAT_THRESHOLD
            else ('▼' if d < -_TRAJECTORY_FLAT_THRESHOLD else '━')
            for d in deltas
        )

        return {
            'pattern': pattern,
            'score': round(score, 0),
            'n_obs': n,
            'interpretation': interpretation,
            'universe_churn': round(_max_churn, 4),
            'churn_warning': _churn_warning,
            'churn_threshold': _TRAJECTORY_UNIVERSE_CHURN_THRESHOLD,
            'churn_removed_symbols': sorted(_removed_set5),
            'churn_added_symbols': sorted(_added_set5),
        }

    # ========================================================================
    # Trend Canonical Accessor
    # ========================================================================
    @staticmethod
    def _get_trend_report(period_item):
        if not isinstance(period_item, dict):
            return None
        report = period_item.get('full_report')
        if isinstance(report, dict):
            return report
        if 'final_score' in period_item:
            return period_item
        headline = period_item.get('headline')
        if isinstance(headline, dict) and 'final_score' in headline:
            return period_item
        decision = period_item.get('decision')
        if isinstance(decision, dict) and 'final_score' in decision:
            return period_item
        return None

    def _get_trend_stability(self, period_item):
        report = self._get_trend_report(period_item)
        return self._get_stability(report)

    # ========================================================================
    # AI Summary Builder
    # ========================================================================
    def _build_ai_summary_report(self, result: dict, for_portfolio: bool = False,
                              output_style: str = "single") -> dict:
        """PATCH-60c2: delegate to canonical Mode+ projection.

        app24: `for_portfolio=True` strips single-stock trend/audit keys.
        """
        try:
            from gui_helpers import build_ai_analytical_plus_report
            # app15c (F-127l, Q2=yes, data injection):
            # Resolve trust_level from the comparison layer
            # (FIS_INDEX_COMPARISON_MONTHLY via _get_vs_index_dict)
            # and pass it to build_ai_analytical_plus_report WITHOUT
            # mutating the caller's `result`.
            #
            # Without this injection, headline.selection_rank_trust is
            # always null (see app15b). With this injection, it reflects
            # the actual source trust of the symbol's alpha/rank basis.
            #
            # Safe default: if _get_vs_index_dict is unavailable, fails,
            # or returns available=False, we do NOT inject. Trust stays
            # null (unknown). Never default to 'verified'.
            _result_for_projection = result
            try:
                if isinstance(result, dict) and hasattr(self, "_get_vs_index_dict"):
                    _sym_for_trust = (
                        (result.get("metadata") or {}).get("symbol")
                        or result.get("symbol")
                    )
                    if _sym_for_trust:
                        _vs_for_trust = self._get_vs_index_dict(str(_sym_for_trust))
                        if (isinstance(_vs_for_trust, dict)
                                and _vs_for_trust.get("available")):
                            _trust_for_projection = _vs_for_trust.get("trust_level")
                            if (isinstance(_trust_for_projection, str)
                                    and _trust_for_projection in (
                                        "verified", "suspected", "unverified",
                                    )):
                                _result_for_projection = dict(result)
                                _result_for_projection["_comparison_trust"] = (
                                    _trust_for_projection
                                )
            except Exception:
                _result_for_projection = result
            _rep = build_ai_analytical_plus_report(
                _result_for_projection,
                for_portfolio=for_portfolio,
                output_style=output_style)
            # app18: build_ai_analytical_plus_report (Mode+) does NOT
            # project runtime_manifest or semantic_schema_version (they
            # were stripped by app18a). But _extract_trend_mode_plus
            # (gui_display.py) reads report.get("runtime_manifest") to
            # lift them into trend_ai.metadata. Without this bridge,
            # even freshly regenerated files lack those fields, and
            # comparison_session sees semantic_schema=UNKNOWN and
            # system_build_id=UNKNOWN. Lift them here from the raw L1
            # result so trend_ai always carries them.
            if isinstance(result, dict) and isinstance(_rep, dict):
                _rm18 = result.get("runtime_manifest")
                if not isinstance(_rm18, dict) or not _rm18:
                    _rmd18 = result.get("metadata")
                    if isinstance(_rmd18, dict):
                        _rm18 = _rmd18.get("runtime_manifest")
                if isinstance(_rm18, dict) and _rm18 \
                        and "runtime_manifest" not in _rep:
                    _rep["runtime_manifest"] = _rm18
                _ssv18 = result.get("semantic_schema_version")
                if not isinstance(_ssv18, str) or not _ssv18:
                    if isinstance(_rm18, dict):
                        _ssv18 = _rm18.get("semantic_schema_version")
                if not isinstance(_ssv18, str) or not _ssv18:
                    _rmd18 = result.get("metadata")
                    if isinstance(_rmd18, dict):
                        _ssv18 = _rmd18.get("semantic_schema_version")
                if isinstance(_ssv18, str) and _ssv18 \
                        and "semantic_schema_version" not in _rep:
                    _rep["semantic_schema_version"] = _ssv18
            # PATCH-APP6C: per-period vs_index injection removed.
            # Reason: _build_ai_summary_report runs per trend period;
            # index alphas are static per-symbol, so injecting the
            # same value into every M1..M5 was semantically wrong.
            # Root-level vs_index is emitted once instead (see
            # _build_trend_payload and _render_analysis_summary_text).
            return _rep
        except Exception as e:
            try:
                import logging as _lg
                _lg.getLogger(__name__).error(
                    "_build_ai_summary_report delegation failed: %s", e
                )
            except Exception:
                pass
            return {
                "metadata": {"symbol": (result.get("metadata") or {}).get("symbol", "?")},
                "error": str(e),
                "output_type": "analytical_plus",
                "schema_version": "comparison/2.1",
            }

    # ========================================================================
    # Portfolio Results
    # ========================================================================
    def _build_portfolio_results(self, results):
        self._view_mode = "portfolio"
        def sort_key(r):
            score = self._get_canonical_final_score(r)
            return score if score is not None else -float('inf')
        results = sorted(results, key=sort_key, reverse=True)

        # P32-DIAG: برای سهم‌هایی که score نامعتبر دارند، علت را چاپ کن
        try:
            _n_invalid = 0
            for _r in results:
                if self._get_canonical_final_score(_r) is not None:
                    continue
                _n_invalid += 1
                _sym = (_r.get('metadata') or {}).get(
                    'symbol') or _r.get('symbol') or '?'
                _meta = _r.get('metadata') or {}
                if not isinstance(_meta, dict):
                    _meta = {}
                _err = (_meta.get('error') or _r.get('error')
                        or _r.get('message') or '')
                _stage = _meta.get('failure_stage', '?')
                _status = _r.get('status', '?')
                _errd = _r.get('error_details') or {}
                print()
                print('=' * 60)
                print(f'❌ INVALID SCORE: {_sym}')
                print(f'   status        : {_status!r}')
                print(f'   failure_stage : {_stage!r}')
                print(f'   error         : {_err!r}')
                if _errd:
                    print(f'   error_details :')
                    for _k, _v in _errd.items():
                        print(f'      {_k}: {_v!r}')
                _sp = _r.get('score_pipeline') or {}
                if isinstance(_sp, dict):
                    print(f'   score_pipeline.final_score_canonical: '
                          f'{_sp.get("final_score_canonical")!r}')
                _missing = _r.get('diagnostics', {}).get('ignored_input_fields')
                if _missing:
                    print(f'   ignored_input_fields: {_missing!r}')
                print('=' * 60)
            if _n_invalid:
                print(f'\nP32-DIAG: {_n_invalid} / {len(results)} '
                      f'scores invalid (shown above).\n')
        except Exception as _e:
            print(f'P32-DIAG: logging failed: {_e}')

        if self.entries:
            for i, ed in enumerate(self.entries):
                if i < len(self.data):
                    for k, e in ed.items():
                        try:
                            self.data[i][k] = e.get().strip()
                        except Exception:
                            pass
        self.stocks_data_backup = [dict(d) for d in self.data]
        self._clear()
        self.root.configure(bg="#f5f6fa")
        self.cur_res = results
        try:
            self.root.state('zoomed')
        except Exception:
            pass

        invalid_count = sum(1 for r in results if self._get_canonical_final_score(r) is None)
        tree_font_size = 10 if self._is_landscape else 9
        row_height = 120 if self._is_landscape else 100

        top = tk.Frame(self.root, bg="#2c3e50", pady=5)
        top.pack(fill=tk.X)

        btn_row = tk.Frame(top, bg="#2c3e50")
        btn_row.pack(fill=tk.X, padx=10)

        tk.Button(btn_row, text=fa("بازگشت"), font=("Tahoma", 7, "bold"), bg="#e74c3c", fg="white",
                  command=self._build_input).pack(side=tk.LEFT, padx=5)
        tk.Button(btn_row, text=fa("حذف سهم"), font=("Tahoma", 7, "bold"), bg="#c0392b", fg="white",
                  command=lambda: self._delete_selected_stock(tree)).pack(side=tk.LEFT, padx=5)
        tk.Button(btn_row, text=fa("خروجی تحلیلی ( )"), font=("Tahoma", 7, "bold"), bg="#8e44ad", fg="white",
                  command=self._copy_all_ai_details).pack(side=tk.RIGHT, padx=5)
        # app4: export Audit (Mode A) of selected symbol to file
        tk.Button(btn_row, text=fa("خروجی A به فایل"), font=("Tahoma", 7, "bold"), bg="#16a085", fg="white",
                  command=self._export_selected_audit).pack(side=tk.RIGHT, padx=5)
        lock_text = " " if self._is_landscape else " "
        tk.Button(btn_row, text=fa(lock_text), font=("Tahoma", 7), bg="#607d8b", fg="white",
                  command=self._toggle_orientation_lock).pack(side=tk.RIGHT, padx=5)

        search_row = tk.Frame(top, bg="#34495e", pady=3)
        search_row.pack(fill=tk.X, padx=10)

        tk.Label(search_row, text=fa(" . :"), font=("Tahoma", 8, "bold"),
                 bg="#34495e", fg="#ecf0f1").pack(side=tk.RIGHT, padx=5)
        self.search_var = tk.StringVar()
        search_entry = tk.Entry(search_row, textvariable=self.search_var, font=("Tahoma", 7),
                                width=20, justify="right")
        search_entry.pack(side=tk.RIGHT, padx=5)
        tk.Button(search_row, text=fa("جستجو"), font=("Tahoma", 5, "bold"), bg="#2980b9", fg="white",
                  command=lambda: self._search_in_tree(tree, results)).pack(side=tk.RIGHT, padx=3)
        tk.Button(search_row, text=fa("نمایش همه"), font=("Tahoma", 5), bg="#7f8c8d", fg="white",
                  command=lambda: self._refresh_tree(tree, results)).pack(side=tk.RIGHT, padx=3)

        self.search_status_label = tk.Label(search_row, text="", font=("Tahoma", 6),
                                            bg="#34495e", fg="#ecf0f1")
        self.search_status_label.pack(side=tk.RIGHT, padx=10)

        main = tk.Frame(self.root, bg="#f5f6fa")
        main.pack(fill=tk.BOTH, expand=True, padx=15, pady=10)

        info_header = tk.Frame(main, bg="#f5f6fa")
        info_header.pack(fill=tk.X, pady=(0, 8))
        tk.Label(info_header, text=fa(f"تاریخ تحلیل: {datetime.now().strftime('%Y-%m-%d %H:%M')}"),
                 font=("Tahoma", 7), bg="#f5f6fa", fg="#7f8c8d").pack(side=tk.RIGHT)
        orientation_text = "افقی" if self._is_landscape else "عمودی"
        tk.Label(info_header, text=fa(f"جهت: {orientation_text} | تعداد سهام: {len(results)} | نتایج نامعتبر: {invalid_count}"),
                 font=("Tahoma", 7), bg="#f5f6fa", fg="#7f8c8d").pack(side=tk.LEFT)

        tree_container = tk.Frame(main, bg="#ffffff")
        tree_container.pack(fill=tk.BOTH, expand=True)

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview", background="#ffffff", foreground="#2c3e50",
                        rowheight=row_height, fieldbackground="#ffffff",
                        font=("Tahoma", tree_font_size), borderwidth=0)
        style.configure("Treeview.Heading", background="#34495e", foreground="white",
                        font=("Tahoma", tree_font_size, "bold"), relief="flat", padding=(6, 4))

        columns = ("symbol", "final", "copy", "audit")
        tree = ttk.Treeview(tree_container, columns=columns, show="headings")
        tree.heading("symbol", text=fa("نماد"), anchor="center")
        tree.heading("final", text=fa("امتیاز"), anchor="center")
        tree.heading("copy", text="[+]", anchor="center")
        tree.heading("audit", text="[A]", anchor="center")

        if self._is_landscape:
            tree.column("symbol", anchor="center", width=250, minwidth=180, stretch=True)
            tree.column("final", anchor="center", width=180, minwidth=120, stretch=True)
            tree.column("copy", anchor="center", width=100, minwidth=70, stretch=False)
            tree.column("audit", anchor="center", width=100, minwidth=70, stretch=False)
        else:
            tree.column("symbol", anchor="center", width=280, minwidth=180, stretch=False)
            tree.column("final", anchor="center", width=250, minwidth=150, stretch=False)
            tree.column("copy", anchor="center", width=250, minwidth=100, stretch=False)
            tree.column("audit", anchor="center", width=250, minwidth=100, stretch=False)
            h_scroll = ttk.Scrollbar(tree_container, orient=tk.HORIZONTAL, command=tree.xview)
            tree.configure(xscrollcommand=h_scroll.set)
            h_scroll.grid(row=1, column=0, sticky='ew')

        tree.grid(row=0, column=0, sticky='nsew')
        tree_container.grid_rowconfigure(0, weight=1)
        tree_container.grid_columnconfigure(0, weight=1)

        tree.tag_configure('score_above_70', background='#2ecc71')
        tree.tag_configure('score_65_70', background='#f1c40f')
        tree.tag_configure('score_60_65', background='#f5b041')
        tree.tag_configure('score_50_60', background='#e74c3c')
        tree.tag_configure('score_below_50', background='#9b59b6')

        for r in results:
            r = self._normalize_result_for_display(r)
            sym = r.get('metadata', {}).get('symbol', r.get('symbol', '؟'))
            final = self._get_canonical_final_score(r)
            tag = self._get_score_tag(final)
            final_str = f"{final:.1f}" if final is not None else '؟'
            if tag:
                tree.insert("", tk.END, values=(sym, final_str, "[+]", "[A]"), tags=(tag,))
            else:
                tree.insert("", tk.END, values=(sym, final_str, "[+]", "[A]"))

        def on_tree_click(event):
            region = tree.identify_region(event.x, event.y)
            if region == "cell":
                column = tree.identify_column(event.x)
                item = tree.identify_row(event.y)
                if item:
                    values = tree.item(item, "values")
                    sym = values[0]
                    if column == "#3":
                        self._copy_single_stock_ai(sym)
                    elif column == "#4":
                        self._copy_single_stock_audit(sym)
        tree.bind("<ButtonRelease-1>", on_tree_click)

        def on_select(event):
            item = tree.selection()[0] if tree.selection() else None
            if item:
                values = tree.item(item, "values")
                self.selected_symbol = values[0]
        tree.bind("<<TreeviewSelect>>", on_select)

        # app22: portfolio double-click binding disabled (popup removed)

        def on_mousewheel(event):
            try:
                if hasattr(event, 'delta'):
                    tree.yview_scroll(-1 * (event.delta // 120), "units")
                elif hasattr(event, 'num'):
                    if event.num == 4: tree.yview_scroll(-2, "units")
                    elif event.num == 5: tree.yview_scroll(2, "units")
            except Exception:
                pass
        tree.bind("<MouseWheel>", on_mousewheel)
        tree.bind("<Button-4>", on_mousewheel)
        tree.bind("<Button-5>", on_mousewheel)

        self.portfolio_tree = tree

    # ========================================================================
    # Search / Refresh / Delete
    # ========================================================================
    def _search_in_tree(self, tree, results):
        query = self.search_var.get().strip()
        if not query:
            self._refresh_tree(tree, results)
            return

        for item in tree.get_children():
            tree.delete(item)

        found_items = []
        for r in results:
            sym = r.get('metadata', {}).get('symbol', r.get('symbol', '؟'))
            if query.lower() in str(sym).lower():
                final = self._get_canonical_final_score(r)
                tag = self._get_score_tag(final)
                final_str = f"{final:.1f}" if final is not None else '؟'
                if tag:
                    item = tree.insert("", tk.END, values=(sym, final_str, "[+]", "[A]"), tags=(tag,))
                else:
                    item = tree.insert("", tk.END, values=(sym, final_str, "[+]", "[A]"))
                found_items.append(item)

        if found_items:
            tree.selection_set(found_items[0])
            tree.focus(found_items[0])
            tree.see(found_items[0])
            self.search_status_label.config(text=fa(f"{len(found_items)} سهم یافت شد."))
        else:
            self.search_status_label.config(text=fa("هیچ سهمی یافت نشد."))

    def _refresh_tree(self, tree, results):
        for item in tree.get_children():
            tree.delete(item)
        for r in results:
            final = self._get_canonical_final_score(r)
            sym = r.get('metadata', {}).get('symbol', r.get('symbol', '؟'))
            tag = self._get_score_tag(final)
            final_str = f"{final:.1f}" if final is not None else '؟'
            if tag:
                tree.insert("", tk.END, values=(sym, final_str, "[+]", "[A]"), tags=(tag,))
            else:
                tree.insert("", tk.END, values=(sym, final_str, "[+]", "[A]"))
        self.search_status_label.config(text=fa(f"{len(results)} سهم در سبد."))
        self.search_var.set("")

    def _toggle_orientation_lock(self):
        self._orientation_locked = not self._orientation_locked
        if self.cur_res:
            self._build_portfolio_results(self.cur_res)

    def _delete_selected_stock(self, tree):
        selected = tree.selection()
        if not selected:
            messagebox.showwarning(fa("حذف"), fa("لطفاً یک سهم را انتخاب کنید."))
            return
        item = selected[0]
        values = tree.item(item, "values")
        sym = values[0]
        self.cur_res = [r for r in self.cur_res if (r.get('metadata', {}).get('symbol') != sym) and (r.get('symbol') != sym)]
        self.data = [d for d in self.data if d.get('symbol', '') != sym]
        self.stocks_data_backup = [d for d in self.stocks_data_backup if d.get('symbol', '') != sym]
        self.n_stocks.set(len(self.data))
        self._build_portfolio_results(self.cur_res)

    # ========================================================================
    # Detail Popup
    # ========================================================================
    def _copy_single_stock_ai(self, sym):
        for r in self.cur_res:
            if (r.get('metadata', {}).get('symbol') == sym) or (r.get('symbol') == sym):
                ai_item = self._build_ai_summary_report(r, for_portfolio=True)
                text = json.dumps(ai_item, ensure_ascii=False, indent=2)
                self.root.clipboard_clear()
                self.root.clipboard_append(text)
                try:
                    self._show_toast(fa(f"{sym} کپی شد ({len(text)} کاراکتر)"), kind="success")
                except Exception:
                    pass
                return

    def _export_selected_audit(self):
        """Export Audit (Mode A) of currently selected row.

        Requires: user has clicked a row (self.selected_symbol set by
        the <<TreeviewSelect>> binding in _build_portfolio_results).
        """
        _sym = getattr(self, "selected_symbol", None)
        if not _sym:
            try:
                from tkinter import messagebox as _mb_sel
                _mb_sel.showwarning(
                    fa("خروجی A"),
                    fa("ابتدا یک سهم را از جدول انتخاب کنید."),
                )
            except Exception:
                pass
            return
        self._export_audit_to_file(_sym)

    def _export_audit_to_file(self, sym):
        r"""Export Mode A JSON of selected symbol to out_A_<sym>.json.

        Uses build_ai_audit_report (same content as [A] clipboard copy)
        but writes to file instead of clipboard.

        File name: out_A_<symbol>.json (overwritten on re-export).
        Sanitizes symbol for filesystem (removes <>:"/\|?*).
        """
        import re as _re_export
        for r in self.cur_res:
            if (r.get("metadata", {}).get("symbol") == sym) or (r.get("symbol") == sym):
                try:
                    audit_item = build_ai_audit_report(r, for_portfolio=True)
                except Exception as _e:
                    import logging as _lg_export
                    _lg_export.getLogger(__name__).error(
                        "app4: build_ai_audit_report failed for %s: %s", sym, _e
                    )
                    try:
                        from tkinter import messagebox as _mb_export
                        _mb_export.showerror(
                            fa("خطا"),
                            fa("ساخت خروجی A ناموفق بود: ") + str(_e),
                        )
                    except Exception:
                        pass
                    return
                _safe_sym = _re_export.sub(r'[<>:"/\\|?*]', '_', str(sym))
                _default_fname = "out_A_" + _safe_sym + ".json"
                _initial_dir = (getattr(self, "_comparison_folder", None)
                                or os.getcwd())
                if not os.path.isdir(_initial_dir):
                    _initial_dir = os.getcwd()
                try:
                    _chosen = safe_asksaveasfilename(
                        defaultextension=".json",
                        filetypes=[("JSON", "*.json")],
                        initialfile=_default_fname,
                        initialdir=_initial_dir,
                        title=fa("ذخیره خروجی A"),
                    )
                except Exception as _e_dlg:
                    import logging as _lg_dlg
                    _lg_dlg.getLogger(__name__).error(
                        "appA1: save dialog failed for %s: %s",
                        sym, _e_dlg,
                    )
                    try:
                        from tkinter import messagebox as _mb_dlg
                        _mb_dlg.showerror(
                            fa("خطا"),
                            fa("باز کردن دیالوگ ذخیره ناموفق بود: ")
                            + str(_e_dlg),
                        )
                    except Exception:
                        pass
                    return
                if not _chosen:
                    import logging as _lg_cancel
                    _lg_cancel.getLogger(__name__).info(
                        "appA1: user cancelled audit export for %s", sym,
                    )
                    try:
                        self._show_toast(
                            fa("ذخیره لغو شد"),
                            kind="info", duration_ms=2000,
                        )
                    except Exception:
                        pass
                    return
                _fname = _chosen
                try:
                    with open(_fname, "w", encoding="utf-8") as _f_exp:
                        _json_mod = __import__("json")
                        _json_mod.dump(audit_item, _f_exp, ensure_ascii=False, indent=2)
                    _size = os.path.getsize(_fname)
                    try:
                        self._show_toast(
                            fa("خروجی A ذخیره شد: ") + _fname
                            + " (" + str(_size) + " bytes)",
                            kind="success",
                            duration_ms=3000,
                        )
                    except Exception:
                        pass
                    import logging as _lg_ok
                    _lg_ok.getLogger(__name__).info(
                        "app4: exported %s -> %s (%d bytes)",
                        sym, _fname, _size,
                    )
                except Exception as _e2:
                    import logging as _lg_err
                    _lg_err.getLogger(__name__).error(
                        "app4: write failed for %s: %s", _fname, _e2
                    )
                    try:
                        from tkinter import messagebox as _mb_err
                        _mb_err.showerror(
                            fa("خطا"),
                            fa("ذخیره فایل ناموفق بود: ") + str(_e2),
                        )
                    except Exception:
                        pass
                return

    def _copy_single_stock_audit(self, sym):
        for r in self.cur_res:
            if (r.get('metadata', {}).get('symbol') == sym) or (r.get('symbol') == sym):
                audit_item = build_ai_audit_report(r, for_portfolio=True)
                text = json.dumps(audit_item, ensure_ascii=False, indent=2)
                self.root.clipboard_clear()
                self.root.clipboard_append(text)
                try:
                    self._show_toast(fa(f"ممیزی {sym} کپی شد ({len(text)} کاراکتر)"), kind="success")
                except Exception:
                    pass
                return

    def _copy_all_ai_details(self):
        if not self.cur_res:
            return
        ai_output = [
            self._build_ai_summary_report(
                r, for_portfolio=True, output_style="comparison")
            for r in self.cur_res
        ]
        text = json.dumps(ai_output, ensure_ascii=False, indent=2)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        try:
            n = len(self.cur_res)
            self._show_toast(fa(f"خروجی {n} سهم کپی شد ({len(text)} کاراکتر)"), kind="success")
        except Exception:
            pass

    # ========================================================================
    # Trend Results
    # ========================================================================
    def _show_trend_results(self, sym, results):
        self._view_mode = "trend"
        # PATCH-APP3: load index comparison data (was only in comparison view)
        try:
            self._load_index_comparison_data()
        except Exception:
            pass
        results = sorted(results, key=lambda r: self._period_sort_key(r.get('period', '')))
        self._clear()
        self.root.configure(bg="#f5f5f5")
        try:
            self.root.state('zoomed')
        except Exception:
            pass

        trend_font_size = 7 if self._is_landscape else 6
        top = tk.Frame(self.root, bg="#2c3e50")
        top.pack(fill=tk.X, pady=5, padx=5)
        tk.Label(top, text=fa(f" :. {sym}"), font=("Tahoma", 5, "bold"),
                 bg="#2c3e50", fg="white").pack(side=tk.RIGHT, padx=15)
        tk.Button(top, text=fa("بازگشت"), font=("Tahoma", 5), bg="#e74c3c", fg="white",
                  command=self._build_input).pack(side=tk.LEFT, padx=10)
        tk.Button(top, text=fa("ذخیره AI"), font=("Tahoma", 5), bg="#27ae60", fg="white",
                  command=lambda: self._export_trend_for_ai(sym, results)).pack(side=tk.LEFT, padx=10)
        # app22: manual period label editor (e.g. M1->M4, M2->M5 for
        # a newly added symbol whose periods are actually O4, O5).
        tk.Button(top, text=fa("اصلاح دوره‌ها"), font=("Tahoma", 5), bg="#e67e22", fg="white",
                  command=lambda: self._edit_period_labels(sym, results)).pack(side=tk.LEFT, padx=10)
        tk.Button(top, text=fa("خروجی تحلیلی"), font=("Tahoma", 5), bg="#8e44ad", fg="white",
                  command=lambda: self._copy_trend_ai(sym, results)).pack(side=tk.LEFT, padx=10)

        table_frame = tk.Frame(self.root, bg="#ffffff")
        table_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=(5, 0))

        style = ttk.Style()
        style.configure("Trend.Treeview", rowheight=60, font=("Tahoma", trend_font_size))
        columns = ("period", "evidence", "stability", "final", "grade", "copy", "audit")
        tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=6, style="Trend.Treeview")
        tree.heading("period", text=fa("دوره"), anchor="center")
        tree.heading("evidence", text=fa("شواهد"), anchor="center")
        tree.heading("stability", text=fa("پایداری"), anchor="center")
        tree.heading("final", text=fa("نهایی"), anchor="center")
        tree.heading("grade", text=fa("درجه"), anchor="center")
        tree.heading("copy", text="[+]", anchor="center")
        tree.heading("audit", text="[A]", anchor="center")
        for col in columns:
            tree.column(col, anchor="center", width=65)

        valid_results = []
        for r in results:
            r = self._normalize_result_for_display(r)
            report = self._get_trend_report(r)
            if report is None:
                logger.warning("Trend item missing full_report; skipped: %s", r.get('period'))
                continue
            valid_results.append((r, report))

        for r, report in valid_results:
            final = self._get_canonical_final_score(report)
            evidence = report.get('evidence_score')
            stability = self._get_stability(report)
            grade = self._get_grade(report)

            tree.insert("", tk.END, values=(
                r.get('period', ''),
                f"{evidence:.1f}" if isinstance(evidence, (int, float)) else "?",
                f"{stability:.0f}%" if stability is not None else "?",
                f"{final:.1f}" if final is not None else "?",
                grade or "?",
                "[+]",
                "[A]"
            ))

        table_scroll = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=table_scroll.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        table_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        tree.bind("<ButtonRelease-1>", lambda e: self._on_trend_tree_click(e, sym, results, tree))
        tree.bind("<Double-1>", lambda e: self._on_trend_double_click(e, sym, results, tree))

        chart_frame = tk.Frame(self.root, bg="#ffffff", height=300)
        chart_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=(5, 10))
        chart_frame.pack_propagate(False)

        if MATPLOTLIB_AVAILABLE:
            self._draw_trend_chart(chart_frame, sym, valid_results)
        else:
            tk.Label(chart_frame,
                     text=fa("برای نمایش نمودار، matplotlib را نصب کنید:\npip install matplotlib"),
                     font=("Tahoma", 7), bg="#ffffff", fg="#e74c3c",
                     justify=tk.CENTER).pack(expand=True)

    def _on_trend_tree_click(self, event, sym, results, tree):
        region = tree.identify_region(event.x, event.y)
        if region != "cell":
            return
        column = tree.identify_column(event.x)
        item = tree.identify_row(event.y)
        if not item:
            return
        values = tree.item(item, "values")
        period = values[0]

        result = None
        for r in results:
            if r.get('period') == period:
                result = r
                break
        if result is None:
            return

        report = self._get_trend_report(result)
        if report is None:
            logger.warning("Missing full_report for period %s", period)
            return

        if column == "#6":
            self._copy_single_stock_ai_from_report(report)
        elif column == "#7":
            self._copy_single_stock_audit_from_report(report)

    def _copy_single_stock_ai_from_report(self, report):
        ai_item = self._build_ai_summary_report(report)
        text = json.dumps(ai_item, ensure_ascii=False, indent=2)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        try:
            self._show_toast(fa(f"دوره کپی شد ({len(text)} کاراکتر)"), kind="success")
        except Exception:
            pass

    def _copy_single_stock_audit_from_report(self, report):
        audit_item = build_ai_audit_report(report)
        text = json.dumps(audit_item, ensure_ascii=False, indent=2)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        try:
            self._show_toast(fa(f"ممیزی دوره کپی شد ({len(text)} کاراکتر)"), kind="success")
        except Exception:
            pass

    # ========================================================================
    # Trend Chart & Module Popup
    # ========================================================================
    def _draw_trend_chart(self, parent_frame, sym, valid_results):
        periods = []
        scores = []
        for r, report in valid_results:
            periods.append(r.get('period', ''))
            scores.append(self._get_canonical_final_score(report))

        inner_frame = tk.Frame(parent_frame, bg="#ffffff")
        inner_frame.pack(fill=tk.BOTH, expand=True)

        fig = Figure(figsize=(10, 3), dpi=100)
        ax1 = fig.add_subplot(111)
        ax1.plot(periods, scores, 'o-', color='#2c3e50', linewidth=2.5, markersize=8,
                 label=fa('امتیاز نهایی'))
        ax1.set_xlabel(fa('دوره'), fontsize=9)
        ax1.set_ylabel(fa('امتیاز'), fontsize=9, color='#2c3e50')
        ax1.tick_params(axis='y', labelcolor='#2c3e50')
        ax1.set_ylim(0, 100)
        ax1.grid(True, alpha=0.3)

        for i, (p, s) in enumerate(zip(periods, scores)):
            if s is not None:
                ax1.annotate(f'{s:.1f}', (p, s), textcoords="offset points", xytext=(0, 10),
                             ha='center', fontsize=7, color='#2c3e50')

        ax1.legend(loc='upper left', fontsize=7)
        fig.tight_layout()

        canvas = FigureCanvasTkAgg(fig, master=inner_frame)
        if not hasattr(self, "_trend_chart_resources"):
            self._trend_chart_resources = []
        self._trend_chart_resources.append((canvas, fig))
        canvas.draw()
        canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=(5, 0))

        # app22: module chart rendered inline (no popup)
        self._render_module_chart_inline(inner_frame, sym, valid_results)

    def _render_module_chart_inline(self, parent_frame, sym, valid_results):
        """app22: render module chart inline."""
        if not MATPLOTLIB_AVAILABLE:
            return
        periods = []
        profit, growth, valuation, fin_health, momentum = [], [], [], [], []
        for r, report in valid_results:
            periods.append(r.get('period', ''))
            profit.append(self._get_module_score(report, 'profitability'))
            growth.append(self._get_module_score(report, 'growth'))
            valuation.append(self._get_module_score(report, 'valuation'))
            fin_health.append(self._get_module_score(report, 'financial_health'))
            momentum.append(self._get_module_score(report, 'momentum'))

        fig = Figure(figsize=(10, 2.2), dpi=100)
        ax = fig.add_subplot(111)
        ax.plot(periods, profit, 'o-', color='#27ae60', linewidth=1.5, markersize=5, label=fa('سودآوری'))
        ax.plot(periods, growth, 's-', color='#2980b9', linewidth=1.5, markersize=5, label=fa('رشد'))
        ax.plot(periods, valuation, '^-', color='#8e44ad', linewidth=1.5, markersize=5, label=fa('ارزش‌گذاری'))
        ax.plot(periods, fin_health, 'd-', color='#e74c3c', linewidth=1.5, markersize=5, label=fa('سلامت مالی'))
        ax.plot(periods, momentum, '*-', color='#f39c12', linewidth=1.5, markersize=5, label=fa('مومنتوم'))
        ax.set_xlabel(fa('دوره'), fontsize=9)
        ax.set_ylabel(fa('امتیاز'), fontsize=9)
        ax.set_ylim(0, 100)
        ax.grid(True, alpha=0.3)
        ax.legend(loc='upper left', fontsize=7)
        fig.tight_layout()

        canvas = FigureCanvasTkAgg(fig, master=parent_frame)
        if not hasattr(self, "_trend_chart_resources"):
            self._trend_chart_resources = []
        self._trend_chart_resources.append((canvas, fig))
        canvas.draw()
        canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=(5, 0))

    # ========================================================================
    # Trend Export & Copy
    # ========================================================================
    def _export_trend_for_ai(self, sym, results):
        # DEFECT-29 fix: ensure index comparison data is loaded
        # before building the payload. The normal path
        # (_show_trend_results) loads it, but the "ذخیره AI"
        # shortcut button (export_ai_after=True) bypasses that
        # path. Without this loader call, _get_vs_index_dict
        # receives an uninitialized self._index_comp and
        # raises AttributeError, which is then reported as
        # reason="exception:AttributeError" in the JSON output.
        try:
            self._load_index_comparison_data()
        except Exception:
            pass
        output = self._build_trend_ai_payload(sym, results)
        if output is None:
            return
        # app9: enforce valid status at export boundary
        _meta = output.get("metadata") or {}
        if _meta.get("status") == "invalid":
            _errs = _meta.get("validation_errors") or []
            _lines = "\n".join(
                f"  - {e.get('rule', '?')}: {e.get('detail', '')}"
                for e in _errs[:5]
            )
            logger.error(
                "app9: Trend JSON export refused — status=invalid. Rules: %s",
                [e.get("rule") for e in _errs],
            )
            messagebox.showerror(
                fa("خروجی معتبر نیست"),
                fa(f"Trend JSON به دلیل نقض قرارداد ذخیره نشد:\n\n{_lines}")
            )
            return
        default_name = f"{sym}_trend_ai.json"
        try:
            path = safe_asksaveasfilename(
                parent=self.root,
                defaultextension=".json", filetypes=[("JSON", "*.json")],
                initialfile=default_name, title=fa("ذخیره فایل AI"))
            if not path:
                return
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(output, f, ensure_ascii=False, indent=2)
            try:
                import os as _os
                fname = _os.path.basename(path)
                self._show_toast(fa(f"فایل AI ذخیره شد: {fname}"), kind="success", duration_ms=2800)
            except Exception:
                pass
        except OSError as e:
            messagebox.showerror(fa("خطا"), fa(f"خطا در ذخیره فایل: {e}"))

    def _edit_period_labels(self, sym, results):
        """app22: manual period-label editor.

        The user may discover that a file was labeled M1, M2, M3, M4, M5
        when the actual periods were O1..O5 (or a subset, e.g. a newly
        added symbol with only O4 and O5 stored under labels M1, M2).
        This dialog allows correcting the labels by hand.

        Only result['period'] is modified. Everything downstream
        (period_order, aggregate_trend, pairwise_deltas,
        dominant_drivers_over_time, config_drift, human_readable_summary)
        is regenerated by _build_trend_payload from the new labels.
        After OK, the view is rebuilt; the user then clicks 'ذخیره AI'
        to persist the change to the *_trend_ai.json file.
        """
        if not results:
            messagebox.showwarning(fa("هشدار"),
                                   fa("دوره‌ای برای اصلاح وجود ندارد."))
            return

        win = tk.Toplevel(self.root)
        win.title(fa(f"اصلاح برچسب دوره‌ها — {sym}"))
        win.geometry("420x" + str(160 + len(results) * 42))
        win.transient(self.root)
        try:
            win.grab_set()
        except Exception:
            pass

        tk.Label(
            win,
            text=fa("برچسب جدید هر دوره (مثلاً M4، M5)"),
            font=("Tahoma", 9, "bold"),
        ).pack(pady=(12, 4))

        tk.Label(
            win,
            text=fa("بعد از تایید، دکمه «ذخیره AI» را بزنید تا فایل بازنویسی شود."),
            font=("Tahoma", 7),
            fg="#7f8c8d",
        ).pack(pady=(0, 8))

        frame = tk.Frame(win)
        frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=5)

        entries = []
        for i, r in enumerate(results):
            row = tk.Frame(frame)
            row.pack(fill=tk.X, pady=3)
            tk.Label(
                row,
                text=fa(f"دوره {i + 1}:"),
                font=("Tahoma", 8),
                width=8,
                anchor="e",
            ).pack(side=tk.RIGHT)
            e = tk.Entry(row, font=("Tahoma", 9), justify="center")
            e.insert(0, str(r.get("period", "")))
            e.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=5)
            entries.append((i, e))

        def _on_ok():
            new_labels = []
            for i, e in entries:
                lbl = e.get().strip()
                if not lbl:
                    messagebox.showwarning(
                        fa("خطا"),
                        fa(f"برچسب دوره {i + 1} خالی است."),
                    )
                    return
                new_labels.append(lbl)
            if len(set(new_labels)) != len(new_labels):
                messagebox.showwarning(
                    fa("خطا"),
                    fa("برچسب‌ها نباید تکراری باشند."),
                )
                return
            for (i, _e), lbl in zip(entries, new_labels):
                results[i]["period"] = lbl
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass
            try:
                self._show_trend_results(sym, results)
            except Exception as _err:
                messagebox.showerror(
                    fa("خطا"),
                    fa(f"خطا در بازسازی: {_err}"),
                )
                return
            try:
                self._show_toast(
                    fa("برچسب‌ها اصلاح شد — الان «ذخیره AI» را بزنید"),
                    kind="success",
                    duration_ms=4500,
                )
            except Exception:
                pass

        btn_frame = tk.Frame(win)
        btn_frame.pack(fill=tk.X, pady=12)
        tk.Button(
            btn_frame,
            text=fa("انصراف"),
            font=("Tahoma", 7),
            command=win.destroy,
        ).pack(side=tk.LEFT, padx=15)
        tk.Button(
            btn_frame,
            text=fa("تایید و بازسازی"),
            font=("Tahoma", 7, "bold"),
            bg="#27ae60",
            fg="white",
            command=_on_ok,
        ).pack(side=tk.RIGHT, padx=15)

    def _copy_trend_ai(self, sym, results):
        output = self._build_trend_ai_payload(sym, results)
        if output is None:
            return
        text = json.dumps(output, ensure_ascii=False, indent=2)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        try:
            n = len(output.get('periods', []))
            self._show_toast(fa(f"روند {sym} کپی شد ({n} دوره)"), kind="success")
        except Exception:
            pass

    def _build_trend_ai_payload(self, sym, results):
        """app23: legacy wrapper for file export. Uses canonical builder."""
        if not results:
            messagebox.showwarning(fa("هشدار"), fa("داده‌ای برای خروجی وجود ندارد."))
            return None
        mode_plus = self._extract_trend_mode_plus(results)
        if not mode_plus:
            messagebox.showwarning(fa("هشدار"), fa("هیچ دوره معتبری برای خروجی یافت نشد."))
            return None
        return self._build_trend_payload(sym, mode_plus, source="file_export")

    # ========================================================================
    # Comparison (Multi‑Trend) – Colored Table with Scroll & Sorting
    # ========================================================================
    def _run_multi_trend(self):
        # app81: defensive wrapper — prevent UI crash on I/O errors
        try:
            return self._run_multi_trend_impl()
        except Exception as e:
            logger.error("app81: _run_multi_trend failed: %s", e, exc_info=True)
            try:
                self._show_toast(f"خطا در مقایسه: {e}", kind="error")
            except Exception:
                try:
                    messagebox.showerror(fa("خطا"), fa(f"خطای مقایسه: {e}"))
                except Exception:
                    pass

    def _run_multi_trend_impl(self):
        folder = filedialog.askdirectory(title=fa("پوشه فایل‌های مقایسه را انتخاب کنید"))
        if not folder:
            return
        self._comparison_folder = folder

        all_files = [f for f in os.listdir(folder) if f.endswith('_trend_ai.json')]
        if not all_files:
            messagebox.showwarning(fa("هشدار"), fa("فایل trend_ai در پوشه یافت نشد."))
            return

        trend_data = []
        seen_symbols = set()
        duplicate_symbols = []
        duplicate_periods = []
        skipped_reasons = []
        self._comparison_payloads = {}
        self._comparison_mode_a_payloads = {}

        for fname in all_files:
            try:
                with open(os.path.join(folder, fname), 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if not isinstance(data, dict) or 'symbol' not in data or 'periods' not in data:
                    skipped_reasons.append((fname, "invalid structure (missing symbol/periods)"))
                    continue
                sym = data['symbol']
                if not isinstance(sym, str):
                    skipped_reasons.append((fname, "symbol not string"))
                    continue
                sym = unicodedata.normalize("NFKC", sym)
                sym = " ".join(sym.split())
                if not sym:
                    skipped_reasons.append((fname, "empty symbol"))
                    continue
                sym_key = sym.casefold()
                if sym_key in seen_symbols:
                    logger.warning(f"Duplicate symbol in comparison folder: {sym} – comparison blocked")
                    duplicate_symbols.append(sym)
                    skipped_reasons.append((fname, f"duplicate symbol '{sym}'"))
                    continue
                seen_symbols.add(sym_key)

                periods = data['periods']
                if not isinstance(periods, list):
                    logger.warning(f"Invalid periods for {sym}; skipped")
                    skipped_reasons.append((fname, f"periods not list for '{sym}'"))
                    continue

                valid_periods = []
                for p in periods:
                    if isinstance(p, dict) and self._get_trend_report(p) is not None:
                        valid_periods.append(p)
                if not valid_periods:
                    logger.warning(f"No valid full_reports for {sym}; skipped")
                    skipped_reasons.append((fname, f"no valid periods for '{sym}'"))
                    continue

                _period_labels = [
                    str(p.get('period', '')).strip()
                    for p in valid_periods
                    if isinstance(p.get('period'), str) and p.get('period').strip()
                ]
                _seen_period_labels = set()
                for _label in _period_labels:
                    if _label in _seen_period_labels:
                        duplicate_periods.append((sym, _label))
                    _seen_period_labels.add(_label)
                valid_periods.sort(key=lambda p: self._period_sort_key(p.get('period', '')))
                trend_data.append((sym, valid_periods))
                self._comparison_payloads[sym] = data
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"Failed to load {fname}: {e}")
                skipped_reasons.append((fname, f"load error: {e}"))
                continue

        # B2.11: load Mode-A out_A artifacts independently from trend_ai.
        # Never synthesize missing Mode-A fields from Trend AI; absence remains N/A.
        _mode_a_dirs = [folder, os.path.join(folder, 'out_A'),
                        os.path.join(os.path.dirname(folder), 'out_A')]
        _seen_mode_a_paths = set()
        for _mad in _mode_a_dirs:
            if not os.path.isdir(_mad):
                continue
            try:
                _ma_files = [os.path.join(_mad, _fn) for _fn in os.listdir(_mad)
                             if _fn.lower().endswith('.json')
                             and ('out_a' in _fn.lower() or _mad.endswith('out_A'))]
            except OSError:
                _ma_files = []
            for _mapath in _ma_files:
                if _mapath in _seen_mode_a_paths:
                    continue
                _seen_mode_a_paths.add(_mapath)
                try:
                    with open(_mapath, 'r', encoding='utf-8') as _maf:
                        _ma = json.load(_maf)
                    if not isinstance(_ma, dict):
                        continue
                    _msym = (_ma.get('metadata') or {}).get('symbol') if isinstance(_ma.get('metadata'), dict) else None
                    _msym = _msym or (_ma.get('score_snapshot') or {}).get('symbol')
                    _msym = _msym or _ma.get('symbol')
                    if isinstance(_msym, str) and _msym.strip():
                        _msym = unicodedata.normalize('NFKC', _msym).strip()
                        self._comparison_mode_a_payloads[_msym] = _ma
                except (OSError, ValueError, TypeError) as _ma_err:
                    logger.warning('B2.11: out_A load failed %s: %s', _mapath, _ma_err)

        if duplicate_symbols or duplicate_periods:
            _parts = []
            if duplicate_symbols:
                _parts.append("نمادهای تکراری: " + ", ".join(sorted(set(duplicate_symbols))))
            if duplicate_periods:
                _parts.append("دوره‌های تکراری: " + ", ".join(
                    f"{sym}/{period}" for sym, period in duplicate_periods
                ))
            messagebox.showerror(
                fa("مقایسه متوقف شد"),
                fa("وجود هویت تکراری مانع مقایسه معتبر است. ابتدا داده‌ها را اصلاح کنید.\n\n" + "\n".join(_parts)),
            )
            return

        if not trend_data:
            msg = "داده معتبری یافت نشد."
            if skipped_reasons:
                detail = "\n".join([f"  • {n}: {r}" for n, r in skipped_reasons[:8]])
                msg += f"\n\nدلایل رد شدن:\n{detail}"
                if len(skipped_reasons) > 8:
                    msg += f"\n  ... و {len(skipped_reasons) - 8} مورد دیگر"
            messagebox.showwarning(fa("هشدار"), fa(msg))
            return

        # ✅ FIX-RANK-006: هشدار صریح هنگام skip شدن فایل‌ها
        if skipped_reasons:
            detail = "\n".join([f"  • {n}: {r}" for n, r in skipped_reasons[:6]])
            extra = ""
            if len(skipped_reasons) > 6:
                extra = f"\n  ... و {len(skipped_reasons) - 6} مورد دیگر"
            logger.warning(
                "Multi-trend: %d file(s) skipped:\n%s%s",
                len(skipped_reasons), detail, extra
            )
            try:
                self._show_toast(
                    fa(f"{len(skipped_reasons)} فایل رد شد — جزئیات در لاگ"),
                    kind="warning", duration_ms=3000
                )
            except Exception:
                pass

        self._show_comparison_page(trend_data)

    @staticmethod
    def _compute_industry_percentiles(stock_periods, trend_data):
        """Compute peer percentiles inside exact (M, industry) cohorts.

        M labels are ordinal identities. Missing periods are not compressed and
        samples below five peers are not assigned a numeric percentile.
        """
        try:
            from comparison_period_cohorts import compute_industry_percentiles_by_period
        except Exception:
            return {}
        industry_by_symbol_period = {}
        for sym, periods in trend_data:
            for period in periods or []:
                if not isinstance(period, dict):
                    continue
                pname = period.get('period')
                report = DisplayMixin._get_trend_report(period)
                if not isinstance(report, dict):
                    report = period
                ir = report.get('industry_resolution') or {}
                if isinstance(ir, dict):
                    key = ir.get('industry_key')
                    if isinstance(key, str) and key.strip():
                        industry_by_symbol_period[(sym, pname)] = key.strip()
        all_pct = compute_industry_percentiles_by_period(stock_periods, industry_by_symbol_period)
        latest_by_symbol = {}
        for sym, periods in (stock_periods or {}).items():
            valid = [k for k in periods if isinstance(k, str) and k.startswith('M') and k[1:].isdigit()]
            if valid:
                latest = max(valid, key=lambda x: int(x[1:]))
                item = all_pct.get((sym, latest))
                if item:
                    latest_by_symbol[sym] = item
        return latest_by_symbol

    @staticmethod
    def _format_industry_pct(row):
        """app57b: format industry percentile for Persian RTL display.

        Uses Arabic percent sign ٪ (U+066A) to match utils.format_ratio_pct
        and avoid Latin-% RTL reversal. Low-n (n<5) is indicated by cell
        background color, not by an asterisk (asterisk renders wrong in RTL).
        """
        _pct = row.get("industry_percentile")
        if _pct is None:
            return "—"
        return "{:.1f}٪".format(_pct)

    def _show_comparison_page(self, trend_data):
        self._view_mode = "comparison"
        # PATCH p213_009: load index comparison data
        self._load_index_comparison_data()
        # app11: removed hardcoded `self._is_landscape = True`.
        # Let _on_window_resize (<Configure> events) update it
        # based on actual window dimensions.
        self._clear()
        self.root.configure(bg="#f5f6fa")
        try:
            self.root.state('zoomed')
        except Exception:
            pass

        # app1 (Change 1): reset row selection on fresh render
        self._comparison_selected_symbol = None

        # app94: reset trajectory cache for new data
        self._trajectory_cache = {}

        self._comparison_trend_data = trend_data
        try:
            import hashlib as _hashlib_traj
            _h_traj = _hashlib_traj.sha256()
            for _tsym, _tperiods in trend_data:
                _h_traj.update(str(_tsym).encode('utf-8'))
                _h_traj.update(b'\x00')
                for _tp in (_tperiods or []):
                    if isinstance(_tp, dict):
                        _pname = _tp.get('period', '')
                        _rep = self._get_trend_report(_tp)
                        _sc = (self._get_canonical_final_score(_rep)
                               if _rep else None)
                        _h_traj.update(
                            f'{_pname}|{_sc}'.encode('utf-8')
                        )
                        _h_traj.update(b'\x01')
            self._trajectory_data_fingerprint = _h_traj.hexdigest()[:16]
        except Exception:
            self._trajectory_data_fingerprint = 'unavailable'

        # app61: Cross-Symbol Comparison Session gate
        try:
            from comparison_session import ComparisonSession
            _payloads = getattr(self, "_comparison_payloads", {}) or {}
            _artifacts = list(_payloads.values())
            if not _artifacts:
                _artifacts = [
                    {"metadata": {"symbol": sym}}
                    for sym, _ in trend_data
                ]
            _mode_a_payloads_for_gate = getattr(self, "_comparison_mode_a_payloads", {}) or {}
            _session = ComparisonSession(_artifacts, mode_a_by_symbol=_mode_a_payloads_for_gate)
            _gate = _session.check_comparability()
            self._comparison_session = _session
            self._comparison_gate = _gate
            self._comparison_axis_audit = _gate.get("mode_a_axis_audit") if isinstance(_gate, dict) else None
            # app5: dump gate payload for diagnosis (non-fatal)
            try:
                import json as _json5
                _probe5 = self._find_data_file_static('FIS_INDEX_COMPARISON_MONTHLY.json')
                if _probe5:
                    import os as _os5
                    _dbg5 = _os5.path.join(_os5.path.dirname(_probe5),
                                           'FIS_COMPARISON_GATE_DEBUG.json')
                else:
                    _dbg5 = 'FIS_COMPARISON_GATE_DEBUG.json'
                with open(_dbg5, 'w', encoding='utf-8') as _f5:
                    _json5.dump(_gate, _f5, ensure_ascii=False, indent=2)
                logger.info('app5: gate debug saved to %s', _dbg5)
            except Exception as _e5:
                logger.warning('app5: gate debug save failed: %s', _e5)
            if _gate["status"] == "BLOCKED":
                _crit = [
                    k for k, v in _gate["axes"].items()
                    if v.get("status") == "RESTRICTED"
                ]
                messagebox.showerror(
                    fa("مقایسه نامعتبر"),
                    fa(f"محورهای حیاتی متفاوت: {', '.join(_crit)}"),
                )
                return
            if _gate["status"] == "RESTRICTED":
                _restricted_axes = [
                    k for k, v in _gate["axes"].items()
                    if v.get("status") == "RESTRICTED"
                ]
                logger.warning(
                    "app61: comparison RESTRICTED (axes=%s)",
                    _restricted_axes,
                )
                self._comparison_restricted_axes = _restricted_axes
                try:
                    self._show_toast(
                        fa(f"مقایسه محدود — {len(_restricted_axes)} محور ناسازگار"),
                        kind="warning",
                        duration_ms=4000,
                    )
                except Exception:
                    pass
        except Exception as _e_gate:
            logger.warning("app61: comparison gate failed: %s", _e_gate)
            self._comparison_session = None
            self._comparison_gate = {"status": "UNKNOWN", "error": str(_e_gate)}
            try:
                self._show_toast(
                    fa("دروازه مقایسه ناموفق — نمایش تشخیصی، رتبه‌بندی معتبر نیست"),
                    kind="warning",
                    duration_ms=5000,
                )
            except Exception:
                pass

        all_periods = set()
        for _, periods in trend_data:
            for p in periods:
                if isinstance(p, dict):
                    all_periods.add(p.get('period', ''))
        self._comparison_period_order = sorted(all_periods, key=self._period_sort_key)

        # app60: period-keyed scores with duplicate detection
        stock_periods = {}
        self._comparison_duplicates = []
        for sym, periods in trend_data:
            scores_by_period = {}
            for p in periods:
                if not isinstance(p, dict):
                    continue
                pname = p.get("period")
                if not pname:
                    continue
                report = self._get_trend_report(p)
                score = self._get_canonical_final_score(report)
                if pname in scores_by_period:
                    self._comparison_duplicates.append({
                        "symbol": sym,
                        "period": pname,
                        "old": scores_by_period[pname],
                        "new": score,
                    })
                    logger.warning(
                        "app60: duplicate period '%s' for %s: %s -> %s "
                        "(keeping newest)",
                        pname, sym, scores_by_period[pname], score,
                    )
                scores_by_period[pname] = score
            stock_periods[sym] = scores_by_period
        self._comparison_stock_periods = stock_periods
        if self._comparison_duplicates:
            logger.error(
                "Comparison refused: duplicate active (symbol, period) rows: %s",
                self._comparison_duplicates,
            )
            messagebox.showerror(
                fa("مقایسه متوقف شد"),
                fa("برای یک نماد و دوره بیش از یک رکورد فعال وجود دارد. تحلیل تا رفع تکرار متوقف شد."),
            )
            return

        # B2.13: all ranks are calculated in exact ordinal-M cohorts.
        # No mixing of latest M6 with latest M7 and no gap compression.
        from comparison_period_cohorts import build_period_rankings
        competition_rank = compute_competition_ranks
        period_ranks, period_members = build_period_rankings(stock_periods, competition_rank)
        self._comparison_period_ranks = period_ranks
        self._comparison_period_members = period_members
        _ind_pct_map = self._compute_industry_percentiles(stock_periods, trend_data)

        # Cross-industry comparison score: one frozen module-weight vector,
        # period-cohort ranked, diagnostic-only; never replaces Trend/Mode-A.
        _period_cws_scores = {}
        try:
            from common_weight_scoring import compute_common_weight_score
            for _csym, _cperiods in trend_data:
                for _cp in (_cperiods or []):
                    if not isinstance(_cp, dict):
                        continue
                    _cperiod = _cp.get('period')
                    if _cperiod not in stock_periods.get(_csym, {}):
                        continue
                    _creport = self._get_trend_report(_cp)
                    _cws_result = compute_common_weight_score(_creport)
                    if isinstance(_cws_result, dict) and _cws_result.get('status') == 'COMPUTED':
                        _period_cws_scores.setdefault(_cperiod, {})[_csym] = _cws_result.get('score')
        except Exception as _cws_exc:
            logger.warning('B2.13 Common Weight Score projection unavailable: %s', _cws_exc)
        _period_cws_ranks = {k: competition_rank(v) for k, v in _period_cws_scores.items()}
        _period_cws_members = {k: set(v) for k, v in _period_cws_scores.items()}

        # Backward-compatible maps now expose each symbol's latest valid-M rank.
        new_ranks = {}
        prev_ranks = {}
        prev2_ranks = {}
        prev3_ranks = {}
        prev4_ranks = {}
        _offset_maps = {"overall": new_ranks, "prev": prev_ranks,
                        "prev2": prev2_ranks, "prev3": prev3_ranks,
                        "prev4": prev4_ranks}
        _offset_universes = {k: {} for k in _offset_maps}
        _offset_members = {k: set() for k in _offset_maps}
        for _sym, _sbp in stock_periods.items():
            _valid = [k for k in _sbp if isinstance(k, str) and k.startswith('M') and k[1:].isdigit()]
            if not _valid:
                continue
            _latest_key = max(_valid, key=lambda x: int(x[1:]))
            for _off, _name in enumerate(("overall", "prev", "prev2", "prev3", "prev4")):
                _ordinal = int(_latest_key[1:]) - _off
                if _ordinal < 1:
                    continue
                _period_key = f"M{_ordinal}"
                _rank = period_ranks.get(_period_key, {}).get(_sym)
                if _rank is not None:
                    _offset_maps[_name][_sym] = _rank
                    _offset_universes[_name][_sym] = len(period_members.get(_period_key, set()))
                    _offset_members[_name].add(_sym)
        self._comparison_rank_by_index = {
            "overall": new_ranks, "prev": prev_ranks, "prev2": prev2_ranks,
            "prev3": prev3_ranks, "prev4": prev4_ranks
        }
        self._comparison_universe_by_index = _offset_universes
        self._comparison_universe_members_by_index = _offset_members

        self._comparison_rows_data = []
        for sym, scores_by_period in stock_periods.items():
            # B2.13: offsets are exact M(n-k); missing periods remain absent.
            from comparison_period_cohorts import period_ordinal, period_label, rank_change_is_comparable
            _valid_keys = [k for k in scores_by_period if period_ordinal(k) is not None]
            _latest_key = max(_valid_keys, key=lambda x: period_ordinal(x)) if _valid_keys else None
            _latest_n = period_ordinal(_latest_key) if _latest_key else None
            _offset_keys = [period_label(_latest_n - off) if _latest_n and _latest_n - off >= 1 else None
                            for off in range(5)]
            def _at(_off):
                _key = _offset_keys[_off]
                return scores_by_period.get(_key) if _key else None
            latest, prev, prev2, prev3, prev4 = (_at(i) for i in range(5))
            _rank_at = lambda i: (period_ranks.get(_offset_keys[i], {}).get(sym)
                                  if _offset_keys[i] else None)
            _population_at = lambda i: (len(period_members.get(_offset_keys[i], set()))
                                        if _offset_keys[i] else 0)
            n_rank, p_rank, p2_rank, p3_rank, p4_rank = (_rank_at(i) for i in range(5))

            change = None
            change_meaningful = False
            if n_rank is not None and p_rank is not None:
                change = p_rank - n_rank
                change_meaningful = rank_change_is_comparable(
                    _offset_keys[0], _offset_keys[1], period_members)
            _latest_cws = (_period_cws_scores.get(_offset_keys[0], {}).get(sym)
                           if _offset_keys[0] else None)
            _latest_cws_rank = (_period_cws_ranks.get(_offset_keys[0], {}).get(sym)
                                if _offset_keys[0] else None)
            _latest_cws_n = len(_period_cws_members.get(_offset_keys[0], set())) if _offset_keys[0] else 0

            # Phase 12 app81: extract decision_state_machine from latest period
            # Phase A6 (app109): also extract sector info from peer_diagnostic.sector
            _dec_state = '-'
            _dec_recommendation = None
            _sector_text = '—'
            try:
                if trend_data:
                    for _sym, _periods in trend_data:
                        if _sym == sym and _periods:
                            _last_p = _periods[-1]
                            _rep = self._get_trend_report(_last_p) or {}
                            _hl_dec = _rep.get('headline')
                            if not isinstance(_hl_dec, dict):
                                _hl_dec = {}
                            _rec_dec = _hl_dec.get('recommendation')
                            if isinstance(_rec_dec, str) and _rec_dec.strip():
                                _dec_recommendation = _rec_dec.strip().lower()
                            _dg_dec = _hl_dec.get('decision_grade')
                            _DEC_BUCKETS = {
                                'strong_buy': 'buy',
                                'buy': 'buy',
                                'hold_cautious': 'hold',
                                'hold': 'hold',
                                'reduce': 'sell',
                                'sell': 'sell',
                            }
                            if isinstance(_rec_dec, str) and _rec_dec.strip():
                                _rec_key = _rec_dec.strip().lower()
                                _dec_bucket = _DEC_BUCKETS.get(_rec_key, _rec_key)
                            else:
                                _dec_bucket = 'unknown'
                            _stars_dec = _hl_dec.get('stars')

                            if (isinstance(_stars_dec, int)

                                    and not isinstance(_stars_dec, bool)

                                    and 0 <= _stars_dec <= 5):

                                # app_F22n_v2: stars only (no bucket prefix)

                                _dec_state = '★' * _stars_dec + '☆' * (5 - _stars_dec)

                            else:

                                # unknown / non-int / out-of-range -> dash

                                _dec_state = '—'
                            # Phase G++ (app116): try peer_diagnostic first,
                            # then peer_context (canonical key in trend_ai files).
                            _peer = _rep.get('peer_diagnostic')
                            if not isinstance(_peer, dict) or not _peer:
                                _peer = _rep.get('peer_context') or {}
                            _sector = _peer.get('sector') if isinstance(_peer, dict) else None
                            if isinstance(_sector, dict) and _sector.get('available'):
                                _so = _sector.get('overall') or {}
                                _sr = _so.get('rank_in_session') if _so.get('rank_in_session') is not None else _so.get('rank')
                                _st = _sector.get('universe_size')
                                if isinstance(_sr, int) and isinstance(_st, int) and _st > 0:
                                    _srt = _rep.get('sector_rank_trajectory') or {}
                                    _srt_pat = ''
                                    if (isinstance(_srt, dict)
                                            and _srt.get('status') == 'computed'):
                                        _srt_pat = _srt.get('pattern', '')
                                    _sector_text = f"{_sr}/{_st}"
                                    if _srt_pat:
                                        _sector_text += f" {_srt_pat}"
                            # Fallback: if no sector rank, show industry name
                            if _sector_text == '—':
                                _ind = _rep.get('industry_resolution') or {}
                                if isinstance(_ind, dict):
                                    _key = _ind.get('industry_key')
                                    _src = _ind.get('source')
                                    if isinstance(_key, str) and _key.strip():
                                        if _src == 'industry':
                                            _sector_text = _key
                                        else:
                                            _sector_text = f"{_key}*"
                            break
            except Exception:
                _dec_state = '-'
                _sector_text = '—'

            # app91: use em dash '—' for missing values (consistent with other cells)
            _ind_ctx = _ind_pct_map.get(sym, {}) or {}
            self._comparison_rows_data.append({
                'symbol': sym,
                'sector': _sector_text,
                'industry_percentile': _ind_ctx.get('percentile'),
                'industry_n': _ind_ctx.get('n'),
                'decision': _dec_state,
                'decision_recommendation': _dec_recommendation,
                'latest': (f"{latest:.1f} {n_rank}/{_population_at(0)} {_offset_keys[0]}†"
                           if latest is not None and n_rank is not None else (f"{latest:.1f} (بدون M)" if latest is not None else '—')),
                'prev': (f"{prev:.1f} {p_rank}/{_population_at(1)} {_offset_keys[1]}†" if prev is not None and p_rank is not None else '—'),
                'prev2': (f"{prev2:.1f} {p2_rank}/{_population_at(2)} {_offset_keys[2]}†" if prev2 is not None and p2_rank is not None else '—'),
                'prev3': (f"{prev3:.1f} {p3_rank}/{_population_at(3)} {_offset_keys[3]}†" if prev3 is not None and p3_rank is not None else '—'),
                'prev4': (f"{prev4:.1f} {p4_rank}/{_population_at(4)} {_offset_keys[4]}†" if prev4 is not None and p4_rank is not None else '—'),
                'latest_period_key': _offset_keys[0],
                'rank_authority': 'DIAGNOSTIC_ONLY',
                'common_weight_score': _latest_cws,
                'common_weight_rank': _latest_cws_rank,
                'common_weight_universe': _latest_cws_n,
                'rank_change': change,
                'rank_change_meaningful': change_meaningful,
                **self._bt_compute_row_meta(sym),
                **self._bt_v32_compute_row_meta(sym),
                **self._comparison_mode_a_meta(sym),
                **self._comparison_trend_meta(sym),
            })

        self._comparison_sort_column = None
        self._comparison_sort_ascending = True

        columns = list(COMPARISON_COLUMNS)
        headers = {
            'symbol': 'نماد',
            'sector': 'صنعت',
            'industry_pct': 'صدک صنعت/M',
            'decision': 'ستاره AI',
            'common_weight_score': 'CWS†',
            'common_weight_rank': 'رتبه CWS†',
            'out_score': 'امتیاز A*',
            'out_risk': 'ریسک A',
            'out_conf': 'اعتماد',
            'out_gate': 'Gate A',
            'out_decision': 'تصمیم A',
            'critical_flags': 'Flag D/A',
            'conviction': 'Conviction',
            'out_profit': 'سودآوری',
            'out_growth': 'رشد',
            'out_valuation': 'ارزش‌گذاری',
            'out_finhealth': 'سلامت مالی',
            'out_momentum': 'مومنتوم',
            'weight_regime_status': 'رژیم وزن',
            'industry_profile_status': 'پروفایل صنعت',
            'value_integrity_status': 'سلامت داده',
            'trend_dir': 'جهت روند',
            'trend_delta': 'تغییر روند',
            'trend_quality': 'اعتبار زمانی',
            'rank_traj': 'مسیر رتبه AI',
            'latest': 'جدیدترین',
            'prev': 'قبلی',
            'prev2': 'قبل‌تر',
            'prev3': 'قبل‌تر تر',
            'prev4': 'قدیمی‌ترین',
            'rank_change': 'رتبه',
            'trajectory': 'مسیر رتبه جدول',
            'business_trend': 'روند',
            'v32_trend': 'روند v3.2',
            'vs_index': 'نسبت به شاخص',
            'gold': 'نسبت به طلا',
        }
        # app10: prefer screen dims (track hardware rotation),
        # fall back to window dims. update_idletasks ensures
        # state('zoomed') has been applied when available.
        try:
            self.root.update()
        except Exception:
            try:
                self.root.update_idletasks()
            except Exception:
                pass
        try:
            _rw = self.root.winfo_width()
            _rh = self.root.winfo_height()
            _sw = self.root.winfo_screenwidth()
            _sh = self.root.winfo_screenheight()
            _inst = getattr(self, '_is_landscape', None)
            # app12: honor FORCE_ORIENTATION override first.
            _force = globals().get('FORCE_ORIENTATION')
            if _force == 'landscape':
                _real_wide = True
                _src = 'forced_landscape'
            elif _force == 'portrait':
                _real_wide = False
                _src = 'forced_portrait'
            elif _rw > 10 and _rh > 10 and abs(_rw - _rh) > 50:
                _real_wide = _rw > _rh
                _src = 'window'
            elif _inst is not None:
                _real_wide = bool(_inst)
                _src = 'instance'
            elif abs(_sw - _sh) > 50:
                _real_wide = _sw > _sh
                _src = 'screen'
            else:
                _real_wide = True
                _src = 'default'
            print('=' * 70)
            print('[APP13] ORIENTATION: force={} window={}x{} screen={}x{} inst={}'.format(
                  _force, _rw, _rh, _sw, _sh, _inst))
            print('[APP13] -> real_wide={} (source={})'.format(_real_wide, _src))
            print('=' * 70)
        except Exception as _e12:
            print('[app12] detect failed: {}'.format(_e12))
            _real_wide = True
        if _real_wide:
            # app9: col widths read from COMPARISON_COL_WIDTHS_LANDSCAPE
            # (top of file). Copy to avoid mutating the config.
            # app18: restored × 2 scale (app13 behavior)
            col_widths = {
                k: max(2, int(v * 2) + 2) if isinstance(v, (int, float)) else v
                for k, v in COMPARISON_COL_WIDTHS_LANDSCAPE.items()
            }
            print('[APP13] LANDSCAPE scaled col_widths={}'.format(col_widths))
        else:
            # app9: col widths read from COMPARISON_COL_WIDTHS_PORTRAIT
            # (top of file). Copy to avoid mutating the config.
            col_widths = dict(COMPARISON_COL_WIDTHS_PORTRAIT)
            print('[APP13] PORTRAIT col_widths={}'.format(col_widths))
        col_widths['v32_trend'] = 9
        for _c in ('out_score','out_risk','out_conf','out_gate','out_decision','critical_flags','conviction','out_profit','out_growth','out_valuation','out_finhealth','out_momentum','weight_regime_status','industry_profile_status','value_integrity_status','trend_dir','trend_delta','trend_quality','rank_traj'):
            col_widths.setdefault(_c, 3)

        top = tk.Frame(self.root, bg="#2c3e50", pady=5)
        top.pack(fill=tk.X)

        btn_row = tk.Frame(top, bg="#2c3e50")
        btn_row.pack(fill=tk.X, padx=10)
        tk.Button(btn_row, text=fa("بازگشت"), font=("Tahoma", 4, "bold"), bg="#e74c3c", fg="white",
                  command=self._build_input).pack(side=tk.LEFT, padx=10)
        tk.Label(btn_row, text=fa("مقایسه روند چند سهم"), font=("Tahoma", 4, "bold"),
                 bg="#2c3e50", fg="white").pack(side=tk.RIGHT, padx=20)
        tk.Button(btn_row, text=fa(" کپی همه"), font=("Tahoma", 4, "bold"), bg="#27ae60", fg="white",
                  command=self._copy_comparison_summary).pack(side=tk.RIGHT, padx=10)
        # app1 (Change 2): "کپی تک" button — copies only the selected row
        tk.Button(btn_row, text=fa("کپی تک"), font=("Tahoma", 4, "bold"), bg="#2980b9", fg="white",
                  command=self._copy_single_stock_from_selection).pack(side=tk.RIGHT, padx=10)
        # bt_06: button removed; business trend shown as inline column
        # app2: "روند سهم" button — opens trend INPUT page for selected symbol
        tk.Button(btn_row, text=fa("روند سهم"), font=("Tahoma", 4, "bold"), bg="#8e44ad", fg="white",
                  command=self._on_comparison_trend_button).pack(side=tk.RIGHT, padx=10)

        search_row = tk.Frame(top, bg="#34495e", pady=3)
        search_row.pack(fill=tk.X, padx=10)
        tk.Label(search_row, text=fa("  :"), font=("Tahoma", 4, "bold"),
                 bg="#34495e", fg="#ecf0f1").pack(side=tk.RIGHT, padx=5)
        self.comparison_search_var = tk.StringVar()
        search_entry = tk.Entry(search_row, textvariable=self.comparison_search_var, font=("Tahoma", 4),
                                width=20, justify="right")
        search_entry.pack(side=tk.RIGHT, padx=5)
        tk.Button(search_row, text=fa("جستجو"), font=("Tahoma", 4, "bold"), bg="#2980b9", fg="white",
                  command=self._search_in_comparison_table).pack(side=tk.RIGHT, padx=3)
        tk.Button(search_row, text=fa("نمایش همه"), font=("Tahoma", 4), bg="#7f8c8d", fg="white",
                  command=self._populate_comparison_table).pack(side=tk.RIGHT, padx=3)
        tk.Label(
            search_row, text=fa("راهنما: دو بار کلیک روی سهم = کپی Summary"),
            font=("Tahoma", 4), bg="#34495e", fg="#f1c40f"
        ).pack(side=tk.RIGHT, padx=10)
        self.comparison_status_label = tk.Label(search_row, text="", font=("Tahoma", 4),
                                                bg="#34495e", fg="#ecf0f1")
        self.comparison_status_label.pack(side=tk.RIGHT, padx=10)

        # app84: legend for '*' fallback + trajectory colors
        legend_row = tk.Frame(top, bg="#2c3e50")
        legend_row.pack(fill=tk.X, padx=10, pady=(2, 0))
        # app_F12 (2026-11-08): accurate legend for all symbols.
        # Before: legend said "* = صنعت fallback" only. It did not
        # mention "*" also appeared in rank_change (ambiguous), and
        # did not mention "⚠" at all (user asked what it meant).
        # Now: 4 symbols clearly documented.
        tk.Label(
            legend_row,
            text=fa("راهنما: * = صنعت fallback  |  "
                    "† = تغییر اندازه جامعه  |  "
                    "⚠ = مقایسه محدود یا نامشخص  |  "
                    "trajectory: سبز≥65، زرد≥45، قرمز<45  |  "
                    "▲▼▲ = الگوی رتبه  |  "
                    "پس‌زمینه زرد در صدک = نمونه کم (n<5)"),
            font=("Tahoma", 4),
            bg="#2c3e50", fg="#bdc3c7",
        ).pack(side=tk.RIGHT)

        if _real_wide:
            # app18: restored _spacer (app4 behavior)
            columns = list(columns) + ['_spacer']
            headers['_spacer'] = ''
            col_widths['_spacer'] = 1
            _flex_cols = {'_spacer'}
            print('[APP4] Landscape: compact + spacer active')
        else:
            _flex_cols = None
            print('[APP4] Portrait: uniform columns (no spacer)')
        # app2: double-click disabled. Only single-click + "روند سهم" button.
        self.comparison_table = ColoredTreeTable(
            self.root, columns, headers, col_widths,
            use_uniform=not _real_wide,
            flex_columns=_flex_cols,
            header_click_callback=self._on_comparison_header_click,
            row_single_click_callback=self._on_comparison_row_clicked,
        )
        self.comparison_table.pack(fill='both', expand=True, padx=10, pady=5)

        self._populate_comparison_table()

    @staticmethod
    def _find_data_file_static(filename):
        """app10: locate a data file in CWD or immediate subfolder."""
        import os as _os10
        cwd = _os10.getcwd()
        direct = _os10.path.join(cwd, filename)
        if _os10.path.isfile(direct):
            return direct
        try:
            for entry in sorted(_os10.listdir(cwd)):
                if entry.startswith('.'):
                    continue
                d = _os10.path.join(cwd, entry)
                if not _os10.path.isdir(d):
                    continue
                candidate = _os10.path.join(d, filename)
                if _os10.path.isfile(candidate):
                    return candidate
        except OSError:
            pass
        return None

    def _load_index_comparison_data(self):
        """A-06/B-05: load index comparison data with config-driven path.

        B-05: path resolved from config key 'index_comparison.file_path';
        falls back to FIS_INDEX_COMPARISON_MONTHLY.json.

        A-06: accepts both month-labeled and M-labeled windows in the
        source file. The results block (alpha_1m/3m/5m) is already
        M-agnostic; no per-period remapping is needed here.
        """
        import json as _json
        try:
            self._load_gold_data()
        except Exception:
            pass
        self._index_comp = {}
        _path = None
        try:
            _cfg_obj = getattr(self, "config", None)
            _cfg = getattr(_cfg_obj, "config", {}) if _cfg_obj else {}
            if isinstance(_cfg, dict):
                _ic = _cfg.get("index_comparison", {})
                if isinstance(_ic, dict):
                    _p = _ic.get("file_path")
                    if isinstance(_p, str) and _p.strip():
                        _path = _p.strip()
        except Exception:
            _path = None
        if not _path:
            # app10-fix: search CWD then subfolders (same as
            # gui_core._find_data_file pattern). Previously only
            # CWD was checked, so subfolder placement broke the
            # vs_index column silently.
            _resolved = None
            try:
                _resolved = self._find_data_file_static(
                    'FIS_INDEX_COMPARISON_MONTHLY.json'
                )
            except Exception:
                _resolved = None
            _path = _resolved or 'FIS_INDEX_COMPARISON_MONTHLY.json'
        try:
            if not os.path.isfile(_path):
                return
            with open(_path, 'r', encoding='utf-8') as _f:
                _d = _json.load(_f)
            for _r in _d.get('results', []):
                _sym = str(_r.get('symbol', '')).strip().upper()
                if _sym:
                    self._index_comp[_sym] = _r
            # PATCH-APP11: expanded source metadata (no invention)
            _bench = (_d.get('benchmark')
                      or _d.get('index')
                      or _d.get('reference_index'))
            _method = (_d.get('method')
                       or _d.get('calculation_method'))
            _basis = (_d.get('basis')
                      or _d.get('return_basis'))
            _wdefs = (_d.get('window_definitions')
                      or _d.get('windows'))
            _missing_meta = []
            if not _bench:
                _missing_meta.append('benchmark')
            if not _method:
                _missing_meta.append('method')
            if not _basis:
                _missing_meta.append('basis')
            if not _wdefs:
                _missing_meta.append('window_definitions')
            # app32 (Stage 2b): propagate nominal flag from file header.
            # When TRUE, header windows.* are NOMINAL for 5-period
            # symbols only. Per-symbol windows live in
            # result[].window_metadata (app31) and are surfaced via
            # _get_vs_index_dict().source_meta.window_definitions_per_symbol.
            self._index_comp_source = {
                "file": _path,
                "schema": _d.get('schema_version'),
                "generated_at": (_d.get('generated_at_utc')
                                 or _d.get('generated_at')),
                "benchmark": _bench if _bench else "unknown",
                "method": _method if _method else "unknown",
                "basis": _basis if _basis else "unknown",
                "window_definitions": (_wdefs if _wdefs
                                        else "unknown"),
                "windows_nominal_for_5_period_only": bool(
                    _d.get('_windows_nominal_for_5_period_only', False)),
                "windows_nominal_note": _d.get('_windows_nominal_note'),
                "metadata_incomplete": bool(_missing_meta),
                "missing_metadata_fields": _missing_meta,
            }
        except Exception:
            self._index_comp = {}

    def _get_vs_index_dict(self, symbol):
        """PATCH-APP6C: structured vs_index dict for a symbol.

        Replaces the flat string with a labeled, sourced object.
        Alphas apply to windows ending at the index file's
        snapshot date, not at individual trend periods.
        """
        result = {
            "available": False,
            "symbol": str(symbol),
            "alpha_1m": None,
            "alpha_3m": None,
            "alpha_5m": None,
            "source": None,
            "source_meta": None,
            "reason": None,
            # app14 (TB-03 + TB-05/06, Phase 2c + 2e): 3-field trust model.
            "calculation_valid": False,
            "source_trusted": False,
            "eligible_for_ranking": False,
        }
        try:
            if not hasattr(self, '_index_comp') or self._index_comp is None:
                self._index_comp = {}
            _r = self._index_comp.get(str(symbol).strip().upper())
            if not _r:
                result["reason"] = "symbol_not_in_index_file"
                try:
                    result["validation"] = self._validate_vs_index_dict(result)
                except Exception:
                    result["validation"] = {"passed": False, "warnings": [], "errors": ["validator_exception"], "checks": {}}
                return result

            def _get_alpha(*keys):
                for k in keys:
                    v = _r.get(k)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        return float(v)
                return None

            def _fmt(v):
                if v is None:
                    return None
                try:
                    return "{:+.1f}%".format(float(v) * 100.0)
                except Exception:
                    return None

            a1 = _get_alpha('alpha_1m', 'alpha_1', 'alpha_1M')
            a3 = _get_alpha('alpha_3m', 'alpha_3', 'alpha_3M')
            a5 = _get_alpha('alpha_5m', 'alpha_5', 'alpha_5M')

            # app6-fix: do NOT early-return on all-null alphas.
            # Continue to set source_meta / warning / trust_level
            # so consumers see WHY alphas are null (usually
            # SUSPECTED_PRICE_JUMP, not missing data).
            result["available"] = True
            result["usable"] = (
                a1 is not None or a3 is not None or a5 is not None
            )
            result["alpha_1m"] = _fmt(a1)
            result["alpha_3m"] = _fmt(a3)
            result["alpha_5m"] = _fmt(a5)

            _src = getattr(self, '_index_comp_source', None) or {}
            _src_file = _src.get('file') or 'FIS_INDEX_COMPARISON_MONTHLY.json'
            _src_schema = _src.get('schema')
            if _src_schema:
                result["source"] = _src_file + " (schema: " + str(_src_schema) + ")"
            else:
                result["source"] = _src_file
            # PATCH-APP11: full source_meta including optional fields
            # app32 (Stage 2b): attach per-symbol windows from app31
            # persisted metadata. Fallback = 'unknown' when file
            # predates app31 (schema backward-compat, no coercion).
            _per_symbol_wd = (
                _r.get("window_metadata")
                if isinstance(_r, dict) else None
            )
            result["source_meta"] = {
                "file": _src_file,
                "schema": _src_schema,
                "generated_at": _src.get('generated_at'),
                "benchmark": _src.get('benchmark', 'unknown'),
                "method": _src.get('method', 'unknown'),
                "basis": _src.get('basis', 'unknown'),
                "window_definitions": _src.get('window_definitions', 'unknown'),
                "window_definitions_per_symbol": _per_symbol_wd,
                "windows_nominal_for_5_period_only": bool(
                    _src.get('windows_nominal_for_5_period_only', False)),
                "windows_nominal_note": _src.get('windows_nominal_note'),
                "metadata_incomplete": bool(_src.get('metadata_incomplete', False)),
                "missing_metadata_fields": list(_src.get('missing_metadata_fields') or []),
            }
            # app32 (Stage 2b): expose window_metadata at top level so
            # consumers can read it without digging into source_meta.
            # Preserves None for older files (no silent {} fallback).
            result["window_metadata"] = (
                _r.get("window_metadata")
                if isinstance(_r, dict) else None
            )

            # PATCH-APP11B: compute metadata completeness at runtime
            _miss_fields = []
            for _fname, _fkey in (
                ('benchmark', 'benchmark'),
                ('method', 'method'),
                ('basis', 'basis'),
                ('window_definitions', 'window_definitions'),
            ):
                _fv = result['source_meta'].get(_fkey)
                if _fv in (None, 'unknown', ''):
                    _miss_fields.append(_fname)
            if _miss_fields:
                result['source_meta']['metadata_incomplete'] = True
                result['source_meta']['missing_metadata_fields'] = _miss_fields
                result['metadata_warning'] = (
                    'metadata_incomplete: ' + ','.join(_miss_fields)
                )
            else:
                result['source_meta']['metadata_incomplete'] = False
                result['source_meta']['missing_metadata_fields'] = []
            result["note"] = (
                "alphas are relative to market index; windows end at "
                "the latest index-comparison snapshot, not at each "
                "individual trend period"
            )
            _warn_val = _r.get('warning_overall') or _r.get('warning')
            if _warn_val:
                result["warning"] = _warn_val
            # app1-fix: read *_overall fields (actual schema) with fallback
            # app_F03 (2026-11-08): read new trust_status from index if
            # present. Fallback to legacy alpha_status. See ADR-026.
            _trust_new = _r.get('trust_status')
            _TRUST_V2_MAP = {
                'VERIFIED': 'verified',
                'REVIEW_REQUIRED': 'unverified',
                'SUSPECTED': 'suspected',
                'INVALID': 'invalid',
            }
            if isinstance(_trust_new, str) and _trust_new in _TRUST_V2_MAP:
                result["trust_status_v2"] = _trust_new
                result["trust_level"] = _TRUST_V2_MAP[_trust_new]
                result["return_pattern"] = _r.get('return_pattern')
                result["trust_reason"] = _r.get('trust_reason')
                result["max_abs_jump"] = _r.get('max_abs_jump')
                result["median_abs_jump"] = _r.get('median_abs_jump')
                result["isolation_ratio"] = _r.get('isolation_ratio')
                result["calculation_valid"] = bool(result.get("usable"))
                result["source_trusted"] = (_trust_new == 'VERIFIED')
                result["eligible_for_ranking"] = bool(
                    _r.get('eligible_for_ranking', False))
            else:
                _as6 = _r.get('alpha_status_overall') or _r.get('alpha_status')
                if isinstance(_as6, str) and _as6 in (
                    'verified', 'suspected', 'unverified'
                ):
                    result["trust_level"] = _as6
                elif (_r.get('warning_overall') or _r.get('warning')) == 'SUSPECTED_PRICE_JUMP':
                    result["trust_level"] = 'suspected'
                else:
                    result["trust_level"] = 'unverified'
                result["trust_status_v2"] = None
                result["return_pattern"] = None
                result["trust_reason"] = None
                result["max_abs_jump"] = None
                result["median_abs_jump"] = None
                result["isolation_ratio"] = None
                # app14 (TB-03 + TB-05/06, Phase 2c + 2e)
                result["calculation_valid"] = bool(result.get("usable"))
                result["source_trusted"] = (result["trust_level"] == "verified")
                result["eligible_for_ranking"] = (
                    result["calculation_valid"] and result["source_trusted"])
            # app6-fix: distinguish usable vs null alphas in reason
            if result.get("usable"):
                result["reason"] = "computed"
            elif result.get("warning") == "SUSPECTED_PRICE_JUMP":
                result["reason"] = "all_alphas_suspected"
            else:
                result["reason"] = "no_alpha_values_in_file"
            # Separate raw diagnostic computation from display/decision use.
            # Legacy `usable` is retained for compatibility; it means a
            # calculation payload exists, not that a masked alpha is safe
            # to display or rank.
            result["diagnostic_calculation_available"] = bool(result.get("calculation_valid"))
            result["display_usable"] = any(
                result.get(k) is not None for k in ("alpha_1m", "alpha_3m", "alpha_5m")
            )
            result["decision_usable"] = bool(result.get("eligible_for_ranking"))
            result["diagnostic_only"] = bool(
                result.get("diagnostic_calculation_available")
                and not result.get("decision_usable")
            )
            result["usability_semantics"] = {
                "legacy_usable": "calculation payload availability only",
                "display_usable": "at least one trust-approved alpha is exposed",
                "decision_usable": "eligible_for_ranking is true",
            }
            # PATCH-APP12: attach contract validation (informational)
            try:
                result["validation"] = self._validate_vs_index_dict(result)
            except Exception:
                result["validation"] = {
                    "passed": False,
                    "warnings": [],
                    "errors": ["validator_exception"],
                    "checks": {},
                }
            return result
        except Exception as e:
            result["reason"] = "exception:" + type(e).__name__
            try:
                result["validation"] = self._validate_vs_index_dict(result)
            except Exception:
                result["validation"] = {"passed": False, "warnings": [], "errors": ["validator_exception"], "checks": {}}
            return result

    def _validate_vs_index_dict(self, d):
        """PATCH-APP12: contract validation for vs_index dict.

        Returns {passed, warnings, errors, checks}. Never raises.
        Warnings are informational; caller MUST NOT stop pipeline.
        """
        out = {"passed": True, "warnings": [], "errors": [], "checks": {}}
        if not isinstance(d, dict):
            out["passed"] = False
            out["errors"].append("not_a_dict")
            return out
        if not d.get("available"):
            out["checks"]["availability"] = "not_available"
            if not d.get("reason"):
                out["warnings"].append("missing_reason_when_unavailable")
            return out
        if not d.get("symbol"):
            out["warnings"].append("missing_symbol")
        for k in ("alpha_1m", "alpha_3m", "alpha_5m"):
            v = d.get(k)
            if v is None:
                continue
            if not isinstance(v, str):
                out["errors"].append("type_error:" + k)
        sm = d.get("source_meta")
        if not isinstance(sm, dict):
            out["warnings"].append("missing_source_meta")
        else:
            for req in ("file", "schema", "benchmark", "method", "basis"):
                v = sm.get(req)
                if v in (None, "", "unknown"):
                    out["warnings"].append("source_meta_incomplete:" + req)
        # app7-fix: accept new valid reasons (post app6)
        _VALID_AVAIL_REASONS = (
            "computed",
            "all_alphas_suspected",
            "no_alpha_values_in_file",
            None,
        )
        if d.get("available") is True and d.get("reason") not in _VALID_AVAIL_REASONS:
            out["warnings"].append("available_true_but_reason_not_computed")

        # app4 (Stage 1.2): independent recomputation check
        try:
            _panel_path = self._find_data_file_static("FIS_PANEL_MONTHLY.json")
            _rc, _rw = _recompute_alpha_check(d, _panel_path)
            out["checks"].update(_rc)
            out["warnings"].extend(_rw)
        except Exception as _e:
            out["checks"]["recompute"] = "error:" + type(_e).__name__

        out["passed"] = len(out["errors"]) == 0
        return out

    # P-42 mitigation (app21): there is another _render_vs_index in
    # analysis_summary_renderer.py (AnalysisSummaryRenderer). That one
    # writes structured lines to self.lines for AI text output; this
    # one returns (txt, bg_color) for comparison-table cells.
    #
    # They read DIFFERENT sources:
    #   - THIS method: DisplayMixin._index_comp (raw dict from file)
    #   - The other:   summary["vs_index"] (structured dict from
    #                  gui_display._get_vs_index_dict, then analysis_summary)
    #
    # If you add a field read here (e.g. new alpha window), check
    # whether the other renderer needs the same field. Otherwise the
    # two views can silently disagree about the same symbol.
    # P-42 mitigation (app21c): there is another _render_vs_index
    # in analysis_summary_renderer.py (AnalysisSummaryRenderer).
    # That one writes structured lines to self.lines for AI text;
    # this one returns (txt, bg_color) for comparison-table cells.
    # Sources differ: THIS reads DisplayMixin._index_comp (raw);
    # the other reads summary['vs_index'] (structured).
    def _render_vs_index(self, sym):
        """A-06 + A-07: build cell text and background for vs_index.

        A-06: accept M-agnostic keys with aliases.
        A-07: color derived from the value actually shown — the primary
              displayed alpha (a1 if present, else a3). When a1 is
              missing, the color correctly refers to a3, matching what
              the user sees in the cell.
        """
        _r = self._index_comp.get(str(sym).strip().upper())
        if not _r:
            return ('—', '#ffffff')

        def _get_alpha(*keys):
            for k in keys:
                v = _r.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return float(v)
            return None

        _a1 = _get_alpha('alpha_1m', 'alpha_1', 'alpha_1M')
        _a3 = _get_alpha('alpha_3m', 'alpha_3', 'alpha_3M')
        # app233 / CMP-04: read alpha_5m as well
        _a5 = _get_alpha('alpha_5m', 'alpha_5', 'alpha_5M')
        # app1-fix: read *_overall fields (actual schema) with fallback
        _warn = _r.get('warning_overall') or _r.get('warning')

        # app7: resolve trust status (alpha_status preferred,
        # warning used as fallback for legacy JSON)
        _trust7 = _r.get('alpha_status_overall') or _r.get('alpha_status')
        if _trust7 not in ('verified', 'suspected', 'unverified'):
            if _warn == 'SUSPECTED_PRICE_JUMP':
                _trust7 = 'suspected'
            else:
                _trust7 = None

        def _p(v):
            if v is None:
                return '—'
            try:
                return f'{float(v)*100:+.1f}%'
            except Exception:
                return '—'

        _txt = _p(_a1) + ' | ' + _p(_a3) + ' | ' + _p(_a5)
        # app_F04 (2026-11-08): 4-state display via trust_status v2.
        # Priority: v2 field (if present) > legacy warn/trust.
        # See ADR-026 display matrix.
        _v2_disp = _r.get('trust_status')
        if isinstance(_v2_disp, str) and _v2_disp in (
                'VERIFIED', 'REVIEW_REQUIRED', 'SUSPECTED', 'INVALID'):
            _o_disp = _gui_trust_override(sym)
            if _v2_disp == 'VERIFIED' or _o_disp:
                _disp_val = _a1 if _a1 is not None else _a3
                if _disp_val is None:
                    return (_txt, '#ffffff')
                if _disp_val >= 0.005:
                    return (_txt, '#d5f5e3')
                if _disp_val <= -0.005:
                    return (_txt, '#fadbd8')
                return (_txt, '#fef9e7')
            if _v2_disp == 'REVIEW_REQUIRED':
                return ('⚠ ' + _txt, '#fef3c7')
            if _v2_disp == 'SUSPECTED':
                return ('⚠ N/A (suspected split)', '#fadbd8')
            if _v2_disp == 'INVALID':
                return ('— [data error]', '#ecf0f1')
        # C-01: explicit allow-list; do NOT treat any truthy value
        # as a warning. Only recognized codes trigger the alert color.
        _ALLOWED_WARNINGS = ("SUSPECTED_PRICE_JUMP",)
        if _warn in _ALLOWED_WARNINGS:
            # M-04 (app9): show N/A instead of a misleading number.
            # Raw value remains in JSON (with trust_level=suspected).
            return ('⚠️ N/A (suspected)', '#fadbd8')
        # app20 (TD-01, Phase 3): unverified must NOT show a number.
        # Prior behavior showed '؟ ' + number, letting the reader
        # believe the alpha was valid but with a small caveat.
        # app20 makes it fully explicit: unverified has no rankable number.
        if _trust7 == 'unverified':
            if _gui_trust_override(sym):
                return ('[!] ' + _txt, '#fef3c7')
            return ('؟ unverified', '#ecf0f1')
        if _a1 is None and _a3 is None and _a5 is None:
            return (_txt, '#ffffff')
        # A-07: color from the displayed primary (a1 preferred)
        _displayed = _a1 if _a1 is not None else _a3
        if _displayed >= 0.005:
            return (_txt, '#d5f5e3')
        if _displayed <= -0.005:
            return (_txt, '#fadbd8')
        return (_txt, '#fef9e7')

    def _load_split_audit_data(self):
        """A2: load split audit transitions for per-window classification."""
        import json as _json
        self._split_audit = {}
        _path = self._find_data_file_static('FIS_SPLIT_ADJUSTMENT_AUDIT.json')
        if not _path:
            return
        try:
            with open(_path, 'r', encoding='utf-8') as _f:
                _d = _json.load(_f)
            for _e in _d.get('per_symbol', []):
                if isinstance(_e, dict):
                    _sym = str(_e.get('symbol', '')).strip().upper()
                    if _sym:
                        self._split_audit[_sym] = _e
        except Exception:
            self._split_audit = {}

    def _load_gold_data(self):
        """app43b: load gold per-period data + index windows."""
        import json as _json
        self._gold_data = {}
        self._index_windows = {}
        _gpath = 'FIS_GOLD_DATA.json'
        if not os.path.isfile(_gpath):
            try:
                _gpath = self._find_data_file_static('FIS_GOLD_DATA.json')
            except Exception:
                _gpath = None
        if _gpath and os.path.isfile(_gpath):
            try:
                with open(_gpath, 'r', encoding='utf-8') as _f:
                    _gd = _json.load(_f)
                if isinstance(_gd, dict):
                    _per = _gd.get('per_period', {})
                    if isinstance(_per, dict):
                        self._gold_data = _per
            except Exception:
                pass
        _ipath = 'FIS_INDEX_COMPARISON_MONTHLY.json'
        if not os.path.isfile(_ipath):
            try:
                _ipath = self._find_data_file_static('FIS_INDEX_COMPARISON_MONTHLY.json')
            except Exception:
                _ipath = None
        if _ipath and os.path.isfile(_ipath):
            try:
                with open(_ipath, 'r', encoding='utf-8') as _f:
                    _idx = _json.load(_f)
                if isinstance(_idx, dict):
                    _w = _idx.get('windows') or _idx.get('window_definitions') or {}
                    if isinstance(_w, dict):
                        self._index_windows = _w
            except Exception:
                pass

    def _gold_return_for_window(self, from_label, to_label):
        """app43b: compute gold return from one period to another."""
        per = getattr(self, '_gold_data', None) or {}
        if not isinstance(per, dict) or not per:
            return None
        def _lookup(label):
            if not isinstance(label, str):
                return None
            v = per.get(label)
            if isinstance(v, (int, float)):
                return float(v)
            if label.startswith('M'):
                v2 = per.get('O' + label[1:])
                if isinstance(v2, (int, float)):
                    return float(v2)
            elif label.startswith('O'):
                v2 = per.get('M' + label[1:])
                if isinstance(v2, (int, float)):
                    return float(v2)
            return None
        a = _lookup(from_label)
        b = _lookup(to_label)
        if a is None or b is None or a == 0:
            return None
        return (b / a) - 1.0

    def _get_gold_alpha(self, symbol):
        """app_F22l: REAL dynamic gold alpha per R-03=A.

        Formula: vs_gold_Xm = (1 + stock_return_Xm) / (1 + gold_return_Xm) - 1
        where stock_return_Xm and gold_return_Xm use the SAME window.

        Windows are dynamic per symbol:
          1m = last-2 of last-5
          3m = last-4 of last-5
          5m = all-5 of last-5

        For 5-period: M4->M5, M2->M5, M1->M5 (same as header)
        For 6+ period: M5->M6, M3->M6, M2->M6 (dynamic)

        Prices from panel directly; header windows NOT used.
        """
        result = {
            'available': False,
            'symbol': str(symbol),
            'alpha_1m': None,
            'alpha_3m': None,
            'alpha_5m': None,
            'reason': None,
            'status': None,
            'eligible_for_ranking': False,
            'calculated_candidate_1m': None,
            'calculated_candidate_3m': None,
            'calculated_candidate_5m': None,
            'trust_level': None,
            'calculation_valid': False,
            'source_trusted': False,
            'window_labels': [],
            'window_source': 'panel_dynamic',
        }
        try:
            if not hasattr(self, '_index_comp') or self._index_comp is None:
                self._index_comp = {}
            if not hasattr(self, '_gold_data'):
                self._gold_data = {}
            if not hasattr(self, '_split_audit') or not self._split_audit:
                try:
                    self._load_split_audit_data()
                except Exception:
                    self._split_audit = {}
            _r = self._index_comp.get(str(symbol).strip().upper())
            if not _r:
                # app06 (2026-11-09): gold is per-period
                # (FIS_GOLD_DATA.json), symbol-independent.
                # Do NOT gate computation on index presence.
                # Fall through to panel-based window below.
                _r = {}
            if not self._gold_data:
                result['reason'] = 'gold_data_not_loaded'
                return result
            _last5 = _r.get('_window_labels') or []
            # Keep Summary/GUI period semantics aligned: when index coverage
            # is absent (<5 observations), prefer the active trend-period
            # labels if they provide at least two observations. This avoids
            # panel-only stale/duplicate labels changing the return window.
            if not isinstance(_last5, list) or len(_last5) < 2:
                try:
                    _trend_period_map = getattr(self, '_comparison_stock_periods', {}) or {}
                    _trend_symbol_periods = {}
                    for _tsym, _tperiods in _trend_period_map.items():
                        if str(_tsym).strip().upper() == str(symbol).strip().upper():
                            _trend_symbol_periods = _tperiods if isinstance(_tperiods, dict) else {}
                            break
                    _trend_labels = list(_trend_symbol_periods.keys())
                    _trend_labels = sorted(
                        [str(x).strip().upper() for x in _trend_labels if isinstance(x, str)],
                        key=lambda x: int(x[1:]) if x.startswith('M') and x[1:].isdigit() else -1)
                    if len(_trend_labels) >= 2:
                        _last5 = _trend_labels[-5:]
                except Exception:
                    _last5 = []
            if not isinstance(_last5, list) or len(_last5) < 2:
                try:
                    import json as _jl
                    _pp = self._find_data_file_static('FIS_PANEL_MONTHLY.json')
                    if _pp:
                        with open(_pp, 'r', encoding='utf-8') as _pf:
                            _pd = _jl.load(_pf)
                        _su = str(symbol).strip().upper()
                        _ord = {}
                        for _rr in _pd.get('panel', []):
                            if (isinstance(_rr, dict)
                                    and str(_rr.get('symbol', '')).strip().upper() == _su):
                                _lbl = str(_rr.get('label', '')).strip().upper()
                                _m = re.match(r'^M([1-9]\d{0,2})$', _lbl)
                                if _m:
                                    _ord[int(_m.group(1))] = _lbl
                        _last5 = [_ord[o] for o in sorted(_ord)][-5:]
                except Exception:
                    _last5 = []
            if not _last5 or len(_last5) < 2:
                result['reason'] = 'window_labels_unresolvable'
                return result
            _ord_last5 = [int(x[1:]) for x in _last5
                          if isinstance(x, str) and x.startswith('M') and x[1:].isdigit()]
            _w1 = ((_last5[-2], _last5[-1])
                   if len(_last5) >= 2 and _ord_last5[-1] - _ord_last5[-2] == 1
                   else (None, None))
            _w3 = ((_last5[-4], _last5[-1])
                   if len(_last5) >= 4 and _ord_last5[-1] - _ord_last5[-4] == 3
                   and all(b - a == 1 for a, b in zip(_ord_last5[-4:-1], _ord_last5[-3:]))
                   else (None, None))
            # 5m requires five consecutive monthly period keys.
            _w5 = ((_last5[0], _last5[-1])
                   if len(_last5) >= 5 and _ord_last5[-1] - _ord_last5[0] == 4
                   and all(b - a == 1 for a, b in zip(_ord_last5[:-1], _ord_last5[1:]))
                   else (None, None))
            result['window_labels'] = list(_last5)
            _prices = {}
            try:
                import json as _jp
                _ppath = self._find_data_file_static('FIS_PANEL_MONTHLY.json')
                if _ppath:
                    with open(_ppath, 'r', encoding='utf-8') as _pfile:
                        _pdata = _jp.load(_pfile)
                    _su2 = str(symbol).strip().upper()
                    for _pr in _pdata.get('panel', []):
                        if (isinstance(_pr, dict)
                                and str(_pr.get('symbol', '')).strip().upper() == _su2):
                            _pl = str(_pr.get('label', '')).strip().upper()
                            _pv = _pr.get('price')
                            if (isinstance(_pv, (int, float)) and not isinstance(_pv, bool)
                                    and math.isfinite(float(_pv)) and _pv > 0):
                                _prices[_pl] = float(_pv)
            except Exception:
                _prices = {}

            def _sret(_a, _b):
                if not _a or not _b:
                    return None
                _pa = _prices.get(_a)
                _pb = _prices.get(_b)
                if _pa and _pb and _pa > 0:
                    return (_pb / _pa) - 1.0
                return None

            def _gret(_a, _b):
                if not _a or not _b:
                    return None

                def _lk(_l):
                    _v = self._gold_data.get(_l)
                    if (isinstance(_v, (int, float)) and not isinstance(_v, bool)
                            and math.isfinite(float(_v)) and _v > 0):
                        return float(_v)
                    if _l.startswith('M'):
                        _v2 = self._gold_data.get('O' + _l[1:])
                        if (isinstance(_v2, (int, float)) and not isinstance(_v2, bool)
                                and math.isfinite(float(_v2)) and _v2 > 0):
                            return float(_v2)
                    return None
                _ga = _lk(_a)
                _gb = _lk(_b)
                if _ga and _gb and _ga > 0:
                    return (_gb / _ga) - 1.0
                return None

            def _cvg(_a, _b):
                _s = _sret(_a, _b)
                _g = _gret(_a, _b)
                if _s is None or _g is None:
                    return None
                try:
                    return round((1.0 + _s) / (1.0 + _g) - 1.0, 6)
                except Exception:
                    return None
            result['available'] = True
            _t_new = _r.get('trust_status')
            _T_V2 = {
                'VERIFIED': 'verified',
                'REVIEW_REQUIRED': 'unverified',
                'SUSPECTED': 'suspected',
                'INVALID': 'suspected',
            }
            if isinstance(_t_new, str) and _t_new in _T_V2:
                _as = _T_V2[_t_new]
                result['trust_status_v2'] = _t_new
                result['return_pattern'] = _r.get('return_pattern')
                result['trust_reason'] = _r.get('trust_reason')
            else:
                _as = (_r.get('alpha_status_overall') or _r.get('alpha_status'))
                result['trust_status_v2'] = None
                result['return_pattern'] = None
                result['trust_reason'] = None

            _sym_audit = (getattr(self, '_split_audit', {}) or {}).get(str(symbol).strip().upper()) or {}
            _audit_status = _sym_audit.get('status')
            result['split_audit_status'] = _audit_status
            result['index_record_present'] = bool(_r)
            _price_alignment = {}
            try:
                from comparison_price_alignment import load_price_alignment_map
                _price_alignment = load_price_alignment_map().get(str(symbol).strip().upper()) or {}
            except Exception:
                _price_alignment = {}
            _price_alignment_status = _price_alignment.get('status')
            _alignment_bad_labels = set(_price_alignment.get('mismatch_periods') or []) | set(
                _price_alignment.get('trend_only_periods') or [])
            result['price_alignment_status'] = _price_alignment_status
            result['price_alignment_mismatch_periods'] = sorted(
                set(_price_alignment.get('mismatch_periods') or []))
            if _audit_status == 'SUSPECTED':
                _as = 'suspected'
            elif _audit_status == 'VERIFIED' and not _r:
                # Symbols with fewer than five periods are legitimately absent
                # from the index comparison file. A verified split audit is
                # independent trust evidence for the gold calculation.
                _as = 'verified'
                result['trust_reason'] = 'split_audit_verified_index_record_absent'
            _selected_labels_for_alignment = set(_last5)
            if ((_price_alignment_status in ('MISMATCH', 'PARTIAL', 'AMBIGUOUS')
                 or _selected_labels_for_alignment.intersection(_alignment_bad_labels))
                    and _as != 'suspected'):
                _as = 'unverified'
                result['trust_reason'] = ('trend_panel_price_mismatch'
                                          if _price_alignment_status in ('MISMATCH', 'PARTIAL')
                                          else 'trend_panel_price_alignment_unverified')
            if _as not in ('verified', 'suspected', 'unverified'):
                _as = 'unverified'
            result['trust_level'] = _as
            result['calculation_valid'] = True
            result['source_trusted'] = (_as == 'verified')

            def _window_split_clean(_wk):
                _wd = {'1m': _w1, '3m': _w3, '5m': _w5}.get(_wk)
                if not _wd or not _wd[0] or not _wd[1]:
                    return False
                try:
                    _lo_align = int(_wd[0][1:]); _hi_align = int(_wd[1][1:])
                    if any(label.startswith('M') and label[1:].isdigit()
                           and _lo_align <= int(label[1:]) <= _hi_align
                           for label in _alignment_bad_labels):
                        return False
                except Exception:
                    return False
                if _audit_status == 'VERIFIED':
                    return True
                if _audit_status != 'SUSPECTED':
                    return False
                try:
                    from gold_validation import _transitions_in_window
                    _rel = _transitions_in_window(
                        _sym_audit.get('transitions') or [],
                        {'from': _wd[0], 'to': _wd[1]})
                    if not _rel:
                        return False
                    return not any(
                        isinstance(t, dict) and t.get('flag') in ('SUSPECT', 'EXTREME')
                        for t in _rel)
                except Exception:
                    return False

            _ga1 = _cvg(*_w1)
            _ga3 = _cvg(*_w3)
            _ga5 = _cvg(*_w5)
            _candidates = {'1m': _ga1, '3m': _ga3, '5m': _ga5}
            _any_displayable = False
            _any_computed = False
            for _wk, _val in _candidates.items():
                _displayable = False
                _eligible = False
                _window_status = 'unavailable'
                _window_reason = 'no_gold_alpha_computable'
                if _val is not None:
                    _any_computed = True
                    _window_clean = _window_split_clean(_wk)
                    if _as == 'suspected' and not _window_clean:
                        _window_status = 'suspected'
                        _window_reason = 'SUSPECTED_PRICE_JUMP'
                    elif abs(float(_val)) > 0.9:
                        _window_status = 'pending_validation'
                        _window_reason = 'extreme_relative_return'
                    elif _as == 'verified':
                        _displayable = True
                        _eligible = True
                        _window_status = 'computed'
                        _window_reason = 'computed'
                    elif _window_clean:
                        _displayable = True
                        _window_status = 'computed_with_caveat'
                        _window_reason = 'clean_window_unverified_symbol'
                    elif _as == 'suspected':
                        _window_status = 'suspected'
                        _window_reason = 'SUSPECTED_PRICE_JUMP'
                    else:
                        _window_status = 'pending_validation'
                        _window_reason = ('trend_panel_price_mismatch'
                                          if _price_alignment_status in ('MISMATCH', 'PARTIAL', 'AMBIGUOUS')
                                          or _alignment_bad_labels.intersection(set(_last5))
                                          else 'split_audit_missing_or_inconclusive')
                result['calculated_candidate_' + _wk] = _val
                result['displayable_' + _wk] = _displayable
                result['eligible_for_ranking_' + _wk] = _eligible
                result['status_' + _wk] = _window_status
                result['reason_' + _wk] = _window_reason
                result['alpha_' + _wk] = _val if _displayable else None
                _any_displayable = _any_displayable or _displayable

            result['eligible_for_ranking'] = any(
                result.get('eligible_for_ranking_' + _wk, False)
                for _wk in ('1m', '3m', '5m'))
            result['calculation_valid'] = _any_computed
            if _as == 'verified' and result['eligible_for_ranking']:
                result['status'] = 'computed'
                result['reason'] = 'computed'
            elif _any_displayable:
                result['status'] = 'unverified_with_split_evidence'
                result['reason'] = 'some_windows_split_clean_but_symbol_not_fully_verified'
            elif _as == 'suspected':
                result['status'] = 'suspected'
                result['reason'] = 'SUSPECTED_PRICE_JUMP'
            elif _any_computed:
                result['status'] = 'pending_validation'
                result['reason'] = 'split_audit_missing_or_inconclusive'
            else:
                result['status'] = 'computed_but_empty'
                result['reason'] = 'no_gold_alpha_computable'
            return result
        except Exception as e:
            result['reason'] = 'exception:' + type(e).__name__
            return result

    def _render_gold(self, sym):
        """app43b: render (txt, bg) for gold column.

        P-42 GOLD BOUNDARY (app3, 2026-10-24):
        This method is one of TWO independent gold-data consumers.
        Do NOT unify field names with the other path.

        Path A (THIS):    gui_display._render_gold
            - reads:      _get_gold_alpha -> alpha_1m/3m/5m
            - consumer:   comparison-table cell (fast, raw)
            - schema:     optimized for single-cell display

        Path B:           analysis_summary_renderer._render_vs_gold
            - reads:      summary['vs_gold'] (from _build_vs_gold_block)
            - consumer:   AI-readable double-click report
            - schema:     gold_relative_return_*m + per-window status

        Shared formula:   (1 + stock_return) / (1 + gold_return) - 1
        Calculation source: FIS_GOLD_DATA.json + panel stock prices
        Trust evidence: index comparison + split adjustment audit
        Divergent names:  INTENTIONAL (see _app1_gold_audit.json for proof)
        """
        d = self._get_gold_alpha(sym)
        # app_F22l: no more multi-window mask
        if not d.get('available'):
            return ('\u2014', '#ffffff')
        # app_F04 (2026-11-08): INVALID takes priority over all states.
        _v2g = d.get('trust_status_v2')
        if _v2g == 'INVALID':
            return ('\u2014 [\u062e\u0637\u0627\u06cc \u062f\u0627\u062f\u0647]', '#ecf0f1')
        # P2-2: trust override — show calculated values with warning
        if _gui_trust_override(sym) and d.get('calculation_valid'):
            _a1o = d.get('calculated_candidate_1m')
            _a3o = d.get('calculated_candidate_3m')
            _a5o = d.get('calculated_candidate_5m')
            def _po(v):
                if v is None:
                    return '\u2014'
                try:
                    return '{:+.1f}%'.format(float(v) * 100.0)
                except Exception:
                    return '\u2014'
            return ('[!] ' + _po(_a1o) + ' | ' + _po(_a3o) + ' | ' + _po(_a5o), '#fef3c7')
        # app20 (TD-02/03/04, Phase 3): differentiated messages.
        # Before: suspected and pending_validation both returned
        # '⚠ N/A' — visually identical. Reader could not distinguish
        # a confirmed problem (suspected) from an unproven source.
        _st = d.get('status')
        if _st == 'suspected':
            return ('\u26a0 suspected', '#fadbd8')
        if _st == 'pending_validation':
            _reason20 = d.get('reason') or ''
            if _reason20 == 'unverified_source':
                return ('\u061F unverified', '#fef3c7')
            if _reason20 == 'extreme_relative_return':
                return ('\u26a0 threshold', '#fef3c7')
            return ('\u26a0 pending', '#fef3c7')
        if _st == 'unverified_with_split_evidence':
            # B2b1 (D1=C): symbol-level unverified, but per-window
            # split audit marks some windows clean. Show those.
            _parts_b2b = []
            _any_b2b = False
            for _wk_b2b in ('1m', '3m', '5m'):
                _d_b2b = d.get('displayable_' + _wk_b2b, False)
                _v_b2b = d.get('alpha_' + _wk_b2b)
                if _d_b2b and _v_b2b is not None:
                    try:
                        _parts_b2b.append('{:+.1f}%'.format(
                            float(_v_b2b) * 100.0))
                        _any_b2b = True
                    except (TypeError, ValueError):
                        _parts_b2b.append('\u2014')
                else:
                    _parts_b2b.append('\u2014')
            if _any_b2b:
                return ('\u061F ' + ' | '.join(_parts_b2b), '#fef3c7')
            return ('\u061F unverified', '#fef3c7')
        # app36 (F-150): explicit branches for previously-unmatched
        # statuses. Before app36, these 4 fell through to 'N/A',
        # which means "unable to judge" — semantically wrong:
        #   - computed               : all 3 windows OK → render below
        #   - computed_but_empty     : index available, no alpha
        #   - partial                : some windows OK, some missing
        #   - unavailable            : no gold data at all
        if _st == 'computed':
            # All windows eligible; the block below handles rendering.
            pass
        elif _st == 'computed_but_empty':
            return ('\u2014 (no data)', '#ffffff')
        elif _st == 'partial':
            _parts_partial = []
            for _wk_partial in ('1m', '3m', '5m'):
                _v_partial = d.get('alpha_' + _wk_partial)
                if _v_partial is None:
                    _parts_partial.append('\u2014')
                else:
                    try:
                        _parts_partial.append('{:+.1f}%'.format(float(_v_partial) * 100.0))
                    except (TypeError, ValueError):
                        _parts_partial.append('\u2014')
            return ('partial ' + ' | '.join(_parts_partial), '#fef9e7')
        elif _st == 'unavailable':
            return ('\u2014', '#ffffff')

        # app12 (TB-02, Phase 2b): default must be False.
        # Any caller omitting the field is treated as NOT eligible,
        # not as eligible-by-default. Field presence is required
        # for ranking; absence is a contract violation, not consent.
        if not d.get('eligible_for_ranking', False):
            return ('N/A', '#ffffff')
        def _p(v):
            if v is None:
                return '\u2014'
            try:
                return '{:+.1f}%'.format(float(v) * 100.0)
            except Exception:
                return '\u2014'
        a1 = d.get('alpha_1m')
        a3 = d.get('alpha_3m')
        a5 = d.get('alpha_5m')
        _txt = _p(a1) + ' | ' + _p(a3) + ' | ' + _p(a5)
        if a1 is None and a3 is None and a5 is None:
            return (_txt, '#ffffff')
        _displayed = a1 if a1 is not None else a3
        if _displayed is None:
            return (_txt, '#ffffff')
        if _displayed >= 0.005:
            return (_txt, '#d5f5e3')
        if _displayed <= -0.005:
            return (_txt, '#fadbd8')
        return (_txt, '#fef9e7')

    def _on_comparison_header_click(self, column):
        if self._comparison_sort_column == column:
            self._comparison_sort_ascending = not self._comparison_sort_ascending
        else:
            self._comparison_sort_column = column
            self._comparison_sort_ascending = True
        # app83: visual sort indicator on header
        try:
            if getattr(self, "comparison_table", None) is not None:
                self.comparison_table.set_sort_indicator(
                    column, self._comparison_sort_ascending
                )
        except Exception:
            pass
        self._populate_comparison_table()

    def _render_extended_cell(self, sym):
        """Stage E (app45): render extended_8 cell per app30 design."""
        try:
            payloads = getattr(self, '_comparison_payloads', {}) or {}
            p = payloads.get(sym) or {}
            if not isinstance(p, dict):
                return ("—", "#ffffff")
            aw = p.get("analysis_windows")
            if not isinstance(aw, dict):
                return ("—", "#ffffff")
            ext = aw.get("extended")
            if not isinstance(ext, dict):
                return ("—", "#ffffff")
            st = ext.get("status")
            n = ext.get("n_obs")
            ws = ext.get("window_size", 8)
            slope = ext.get("score_slope")
            cov = ext.get("period_coverage")
            if st == "insufficient_data":
                return ("— (n=%s)" % n, "#ecf0f1")
            if not isinstance(n, int) or n < ws:
                cpct = int(round((cov or 0) * 100)) if isinstance(cov, (int, float)) else 0
                return ("partial (%d%%)" % cpct, "#fef9e7")
            if st == "error":
                return ("ERR", "#f5b7b1")
            if st == "computed" and isinstance(slope, (int, float)):
                if slope > 0.5:
                    return ("▲ %.1f" % slope, "#d5f5e3")
                elif slope < -0.5:
                    return ("▼ %.1f" % abs(slope), "#fadbd8")
                else:
                    return ("► %.1f" % slope, "#fef9e7")
            return ("—", "#ffffff")
        except Exception:
            return ("—", "#ffffff")

    def _populate_comparison_table(self):
        table = self.comparison_table
        table.clear_rows()
        try:
            _cols = list(getattr(table, 'columns', []))
            print('[bt_06] columns({}): {}'.format(len(_cols), _cols))
            print('[bt_06] business_trend in columns: {}'.format('business_trend' in _cols))
            if self._comparison_rows_data:
                _r0 = self._comparison_rows_data[0]
                print('[bt_06] first row bt_text: {}'.format(_r0.get('business_trend_text', 'MISSING')))
        except Exception as _e:
            print('[bt_06] diag error:', _e)

        rows = list(self._comparison_rows_data)
        sort_col = self._comparison_sort_column
        ascending = self._comparison_sort_ascending

        # ─── Phase A: pre-compute trajectory for ALL rows ───
        for row in rows:
            sym = row['symbol']
            # app89: per-row defensive guard — one bad symbol must not
            # break the entire table render.
            try:
                traj = self._compute_rank_trajectory(sym)
            except Exception as e:
                logger.warning(
                    "app89: trajectory failed for %s: %s", sym, e,
                    exc_info=True,
                )
                traj = {
                    'score': None, 'pattern': '—', 'n_obs': 0,
                    'interpretation': 'error', 'churn_warning': False,
                }
            row['_trajectory_score'] = traj.get('score')
            row['_trajectory_pattern'] = traj.get('pattern', '—')
            row['_trajectory_n_obs'] = traj.get('n_obs', 0)
            row['_trajectory_interpretation'] = traj.get('interpretation', '')
            # app87: surface churn_warning visually in the symbol cell
            row['_churn_warning'] = bool(traj.get('churn_warning', False))

        # ─── Phase B: sort ──────────────────────────────────
        if sort_col == 'trajectory':
            if ascending:
                rows = sorted(
                    rows,
                    key=lambda r: (
                        r.get('_trajectory_score') is None,
                        r.get('_trajectory_score') or 0.0,
                    ),
                )
            else:
                rows = sorted(
                    rows,
                    key=lambda r: (
                        r.get('_trajectory_score') is None,
                        -(r.get('_trajectory_score') or 0.0),
                    ),
                )
        elif sort_col == 'business_trend':
            def _bt_sort_key(row):
                r = row.get('_bt_result')
                if not r:
                    return (1, 0)
                a = r.get('analysis') or {}
                s = a.get('score')
                if s is None:
                    return (1, 0)
                return (0, s)
            rows = sorted(rows, key=_bt_sort_key, reverse=not ascending)
        elif sort_col:
            def sort_key(row):
                # app232 / CMP-03: explicit branch for columns whose
                # row key differs from the column name, or whose value
                # is a display string rather than a number.
                if sort_col in ('latest', 'prev', 'prev2', 'prev3', 'prev4'):
                    _v = row.get(sort_col)
                    _m = re.match(r"^([\-\d.]+)\s*\((\d+)\)",
                                   str(_v).strip())
                    if _m:
                        try:
                            return (0, float(_m.group(1)))
                        except ValueError:
                            pass
                    return (1, str(_v) if _v is not None else '')
                if sort_col == 'industry_pct':
                    _p = row.get('industry_percentile')
                    if _p is None:
                        return (1, 0)
                    return (0, _p)
                if sort_col == 'common_weight_score':
                    _c = row.get('common_weight_score')
                    return (1, 0) if _c is None else (0, _c)
                if sort_col == 'common_weight_rank':
                    _r = row.get('common_weight_rank')
                    return (1, 0) if _r is None else (0, _r)
                val = row.get(sort_col)
                if isinstance(val, (int, float)) and val is not None:
                    return (0, val)
                else:
                    return (1, str(val) if val is not None else '')
            rows = sorted(rows, key=sort_key, reverse=not ascending)

        # ─── Phase C: populate table ────────────────────────
        for row in rows:
            sym = row['symbol']
            latest = row['latest']
            prev = row['prev']
            prev2 = row['prev2']
            prev3 = row['prev3']
            prev4 = row['prev4']
            change = row['rank_change']
            change_meaningful = row.get('rank_change_meaningful', True)

            traj_score = row.get('_trajectory_score')
            traj_pattern = row.get('_trajectory_pattern', '—')

            if traj_score is not None:
                traj_text = f"{traj_pattern}"
                if traj_score >= 65:
                    traj_bg = '#d5f5e3'
                elif traj_score >= 45:
                    traj_bg = '#fef9e7'
                else:
                    traj_bg = '#fadbd8'
            else:
                traj_text = '—'
                traj_bg = '#ffffff'

            # Phase 12 app82: color-code decision cell
            _dec_for_color = (row.get('decision_recommendation')
                              or row.get('decision', ''))
            _dec_colors = {
                'strong_buy': '#a5d6a7',
                'buy': '#c8e6c9',
                'hold_cautious': '#fff9c4',
                'hold': '#e0e0e0',
                'reduce': '#ffcc80',
                'sell': '#ef9a9a',
            }
            _dec_bg = _dec_colors.get(_dec_for_color, '#ffffff')

            _vs_txt, _vs_bg = self._render_vs_index(sym)
            _gold_txt, _gold_bg = self._render_gold(sym)
            _ext_txt, _ext_bg = self._render_extended_cell(sym)
            # app57b: dynamic background for industry_pct
            # yellow = low sample size (n<5), normal = light blue
            _pct_n = row.get('industry_n')
            if isinstance(_pct_n, int) and _pct_n < 5:
                _pct_bg = '#fef3c7'  # unavailable sample
            elif isinstance(_pct_n, int) and _pct_n < 10:
                _pct_bg = '#fff7e0'  # descriptive low sample
            else:
                _pct_bg = '#f0f4ff'  # normal blue

            colors = {
                'symbol': '#ffffff',
                'sector': '#f0f4ff',
                'industry_pct': _pct_bg,
                'decision': _dec_bg,
                'common_weight_score': '#e8f5e9',
                'common_weight_rank': '#eaf2f8',
                'vs_index': _vs_bg,
                'gold': _gold_bg,
                'rank_change': '#ffffff',
                'latest': '#e8f5e9',
                'prev': '#e3f2fd',
                'prev2': '#fff3e0',
                'prev3': '#f3e5f5',
                'prev4': '#fce4ec',
                'trajectory': traj_bg,
                'business_trend': row.get('business_trend_bg', '#ffffff'),
                'v32_trend': row.get('v32_bg', '#ffffff'),
                'out_score': '#e8f5e9',
                'out_risk': {'LOW':'#d5f5e3','MEDIUM':'#fef9e7','HIGH':'#fadbd8','CRITICAL':'#f5b7b1'}.get(str(row.get('out_risk','')).upper(), '#ffffff'),
                'out_conf': '#eaf2f8',
                'out_gate': '#f4ecf7',
                'critical_flags': '#fce4ec' if (row.get('critical_flags') or 0) > 0 else '#ffffff',
                'conviction': '#eaf2f8',
                'out_profit': '#f4f6f7',
                'out_growth': '#f4f6f7',
                'out_valuation': '#f4f6f7',
                'out_finhealth': '#f4f6f7',
                'out_momentum': '#f4f6f7',
                'trend_dir': {'UP':'#d5f5e3','DOWN':'#fadbd8','STABLE':'#fef9e7'}.get(str(row.get('trend_dir','')).upper(), '#ffffff'),
                'trend_delta': '#f4ecf7',
                'trend_quality': '#eaf2f8',
                'rank_traj': '#eaf2f8',
                'extended_8': _ext_bg,
            }

            # app87: ⚠ prefix on symbol when churn_warning is set
            _sym_display = f"⚠ {sym}" if row.get('_churn_warning') else sym

            values = {
                'symbol': _sym_display,
                'sector': row.get('sector', '—'),
                'industry_pct': self._format_industry_pct(row),
                'decision': row.get('decision', '-'),
                'common_weight_score': ('%.1f' % row['common_weight_score']) if isinstance(row.get('common_weight_score'), (int, float)) else '—',
                'common_weight_rank': (f"{row.get('common_weight_rank')}/{row.get('common_weight_universe')}†" if row.get('common_weight_rank') is not None else '—'),
                'out_score': (('%.1f†' % row['out_score']) if isinstance(row.get('out_score'), (int, float)) else '—'),
                'out_risk': row.get('out_risk', '—'),
                'out_conf': ('%.0f' % row['out_conf']) if isinstance(row.get('out_conf'), (int, float)) else '—',
                'out_gate': row.get('out_gate', '—'),
                'out_decision': row.get('out_decision', '—'),
                'critical_flags': (f"D{row.get('critical_flags', 0)}/A{row.get('active_flag_count', 0)}" if row.get('critical_flags') is not None or row.get('active_flag_count') is not None else '—'),
                'weight_regime_status': row.get('weight_regime_status', 'N/A'),
                'industry_profile_status': row.get('industry_profile_status', 'N/A'),
                'value_integrity_status': row.get('value_integrity_status', 'N/A'),
                'conviction': ('%.2f' % row['conviction']) if isinstance(row.get('conviction'), (int, float)) else '—',
                'out_profit': ('%.1f' % row['out_profit']) if isinstance(row.get('out_profit'), (int, float)) else '—',
                'out_growth': ('%.1f' % row['out_growth']) if isinstance(row.get('out_growth'), (int, float)) else '—',
                'out_valuation': ('%.1f' % row['out_valuation']) if isinstance(row.get('out_valuation'), (int, float)) else '—',
                'out_finhealth': ('%.1f' % row['out_finhealth']) if isinstance(row.get('out_finhealth'), (int, float)) else '—',
                'out_momentum': ('%.1f' % row['out_momentum']) if isinstance(row.get('out_momentum'), (int, float)) else '—',
                'trend_dir': row.get('trend_dir', '—'),
                'trend_delta': ('%+.1f' % row['trend_delta']) if isinstance(row.get('trend_delta'), (int, float)) else '—',
                'trend_quality': row.get('trend_quality', '—'),
                'rank_traj': row.get('rank_traj', '—'),
                'vs_index': _vs_txt,
                'gold': _gold_txt,
                'latest': latest,
                'prev': prev,
                'prev2': prev2,
                'prev3': prev3,
                'prev4': prev4,
                'trajectory': traj_text,
                'business_trend': row.get('business_trend_text', '—'),
                'v32_trend': row.get('v32_text', '—'),
                'extended_8': _ext_txt,
            }

            # app14: detect restricted gate for rank_change marking
            _gate14 = getattr(self, '_comparison_gate', None)
            _gate14_status = ((_gate14 or {}).get('status')
                              if isinstance(_gate14, dict) else None)
            _restricted14 = _gate14_status in ('RESTRICTED', 'UNKNOWN')

            if change is not None:
                if change > 0:
                    values['rank_change'] = f"▲ {change}"
                elif change < 0:
                    values['rank_change'] = f"▼ {abs(change)}"
                else:
                    values['rank_change'] = "► 0"
                if not change_meaningful:
                    # app_F12: use dagger (U+2020) to disambiguate
                    # from sector "*" (industry fallback).
                    values['rank_change'] += " \u2020"
                    colors['rank_change'] = '#fdebd0'
                if _restricted14:
                    values['rank_change'] += " \u26a0"
                    colors['rank_change'] = '#f5b7b1'
            else:
                values['rank_change'] = '-'

            _selected_sym = getattr(self, '_comparison_selected_symbol', None)
            _is_selected = (sym == _selected_sym)
            table.insert_row(values, tags=colors, row_id=sym, is_selected=_is_selected)

        self.comparison_status_label.config(text=fa(f"{len(rows)} سهم | † رتبه تشخیصی هم‌دوره؛ A* امتیاز مستقل Mode-A و خارج از رتبه Trend AI؛ Flag D/A = تشخیصی/فعال"))

    def _search_in_comparison_table(self):
        query = self.comparison_search_var.get().strip()
        if not query:
            self._populate_comparison_table()
            return

        # app95: search across symbol + sector + decision
        q = query.lower()
        original_rows = self._comparison_rows_data
        filtered_rows = [
            row for row in original_rows
            if q in row.get('symbol', '').lower()
            or q in (row.get('sector') or '').lower()
            or q in (row.get('decision') or '').lower()
        ]
        self._comparison_rows_data = filtered_rows
        self._populate_comparison_table()
        self._comparison_rows_data = original_rows

        if filtered_rows:
            self.comparison_status_label.config(text=fa(f"{len(filtered_rows)} سهم یافت شد."))
        else:
            self.comparison_status_label.config(text=fa("هیچ سهمی یافت نشد."))

    # P6h-BMP: emoji 4-byte → BMP-safe
    def _build_period_summary(self, period_item: dict) -> dict:
        """
        خلاصه یک دوره — projection سبک از Mode+.
        """
        report = self._get_trend_report(period_item)
        if not isinstance(report, dict):
            return {}

        head = report.get('headline') or {}
        risk = report.get('risk') or {}
        ms_raw = report.get('module_scores') or {}

        ms_lean = {}
        for mod in ('profitability', 'growth', 'valuation',
                    'financial_health', 'momentum'):
            m = ms_raw.get(mod)
            if isinstance(m, dict):
                ms_lean[mod] = {
                    'score': m.get('score'),
                    'coverage': m.get('coverage'),
                }

        tp_raw = report.get('top_positive_drivers') or []
        tn_raw = report.get('top_negative_drivers') or []
        qual = report.get('qualitative') or {}

        def _lean_driver(d, limit=3):
            if not isinstance(d, dict):
                return None
            return {
                'module': d.get('module'),
                'id': d.get('id'),
                'impact': d.get('impact'),
            }

        tp_lean = [x for x in (_lean_driver(d) for d in tp_raw[:3]) if x]
        tn_lean = [x for x in (_lean_driver(d) for d in tn_raw[:3]) if x]

        peer_lean = None
        reserved = report.get('_reserved') or {}
        # app3: peer_context is now top-level (app2). Read top-level
        # first; fall back to _reserved for backward compat with older
        # saved Mode+ files.
        pc = report.get('peer_context') or reserved.get('peer_context') or {}
        if isinstance(pc, dict) and pc.get('status') == 'computed':
            overall = pc.get('overall') or {}
            by_mod_ranks = {}
            for mk, mv in (pc.get('by_module') or {}).items():
                if isinstance(mv, dict) and mv.get('available'):
                    by_mod_ranks[mk] = mv.get('rank_in_session') if mv.get('rank_in_session') is not None else mv.get('rank')
            by_risk = pc.get('by_risk') or {}
            peer_lean = {
                'rank_in_session': (overall.get('rank_in_session') if overall.get('rank_in_session') is not None else overall.get('rank')),
                'percentile': overall.get('percentile'),
                'universe_size': pc.get('universe_size'),
                'by_module': by_mod_ranks,
                'by_risk_rank': (by_risk.get('rank_in_session') if by_risk.get('rank_in_session') is not None else by_risk.get('rank')) if by_risk.get('available') else None,
            }

        re_src = report.get('real_economics') or {}
        real_econ = {
            'roe_real': re_src.get('roe_real'),
            'real_roa': re_src.get('real_roa'),
            'real_revenue_growth_3m': re_src.get('real_revenue_growth_3m'),
            'real_revenue_growth_9m': re_src.get('real_revenue_growth_9m'),
            'real_dividend_yield': re_src.get('real_dividend_yield'),
            'inflation_regime': re_src.get('inflation_regime'),
        }

        inv_src = report.get('investment_profile') or {}
        inv_profile = {
            'fundamental_quality': inv_src.get('fundamental_quality'),
            'growth_quality': inv_src.get('growth_quality'),
            'valuation_attractiveness': inv_src.get('valuation_attractiveness'),
            'financial_strength': inv_src.get('financial_strength'),
            'momentum_strength': inv_src.get('momentum_strength'),
            'risk_quality': inv_src.get('risk_quality'),
            'data_quality': inv_src.get('data_quality'),
        }

        br_src = report.get('breadth') or {}
        breadth = {
            'score': br_src.get('score'),
            'modules_above_60': br_src.get('modules_above_60'),
            'description': br_src.get('description'),
        }

        ss_src = report.get('score_summary') or {}
        score_sum = {
            'weighted_module_score': ss_src.get('weighted_module_score'),
            'policy_delta': ss_src.get('policy_delta'),
            'risk_delta': ss_src.get('risk_delta'),
            'growth_recovery_delta': ss_src.get('growth_recovery_delta'),
            'opportunity_delta': ss_src.get('opportunity_delta'),
            'final_score': ss_src.get('final_score'),
        }

        dec_src = report.get('decision') or {}
        dec_details = {
            'decision_grade': dec_src.get('decision_grade'),
            'limiting_reasons': dec_src.get('limiting_reasons') or [],
            'recommendation_qualifier': dec_src.get('recommendation_qualifier'),
        }

        fc = report.get('flag_counts') or {}
        flags_sum = {
            'total': fc.get('total', 0),
            'critical': fc.get('critical', 0),
            'major': fc.get('major', 0),
            'minor': fc.get('minor', 0),
            'diagnostic': fc.get('diagnostic', 0),
        }

        dq_src = report.get('data_quality') or {}
        dq = {
            'trust': dq_src.get('trust'),
            'anomaly_count': dq_src.get('anomaly_count'),
        }

        return {
            'score': head.get('final_score'),
            'stars': head.get('stars'),
            'recommendation': head.get('recommendation'),
            'gate': head.get('confidence_gate'),
            'decision_usable': head.get('decision_usable'),
            'decision_grade': head.get('decision_grade'),
            'classification': head.get('classification'),
            'input_validation': report.get('input_validation'),
            'risk_level': risk.get('level'),
            'risk_score': risk.get('score'),
            'key_metrics': report.get('key_metrics') or {},
            'module_scores': ms_lean,
            'derived_metrics': report.get('derived_metrics') or {},
            'top_positive_drivers': tp_lean,
            'top_negative_drivers': tn_lean,
            'key_risks': (qual.get('key_risks') or [])[:3],
            'key_opportunities': (qual.get('key_opportunities') or [])[:3],
            'strengths': (qual.get('strengths') or [])[:5],
            'weaknesses': (qual.get('weaknesses') or [])[:5],
            'peer_context': peer_lean,
            'real_economics': real_econ,
            'investment_profile': inv_profile,
            'breadth': breadth,
            'score_summary': score_sum,
            'decision_details': dec_details,
            'flags_summary': flags_sum,
            'data_quality': dq,
        }

    def _build_single_stock_comparison_snapshot(self, symbol: str) -> dict:
        """Phase B (D1): self-contained snapshot for copy-single path.

        Read-only. Does not modify any state. Safe to call from
        _copy_single_stock_summary. Returns:
            {schema, generated_at, symbol, comparison_size,
             metadata, table_columns, competitive_position,
             market_relative, historical_trend, fundamental_analysis,
             risks_and_warnings,
             _errors, _warnings, _unavailable [, _error]}
        """
        import logging as _log
        from datetime import datetime
        _logger = _log.getLogger(__name__)

        _base = {
            "_schema": "single_stock_comparison_snapshot/v1",
            "_generated_at": datetime.now().isoformat(),
            "_symbol": str(symbol),
            "_errors": [],
            "_unavailable": [],
            "_warnings": [],
        }

        rows_data = getattr(self, "_comparison_rows_data", None) or []
        if not rows_data:
            return dict(_base, _error="no_comparison_data",
                        _comparison_size=0)

        _base["_comparison_size"] = len(rows_data)

        row = None
        _dup = 0
        for r in rows_data:
            if isinstance(r, dict) and r.get("symbol") == symbol:
                if row is None:
                    row = r
                _dup += 1
        if row is None:
            return dict(_base, _error="symbol_not_found_in_rows")
        if _dup > 1:
            _base["_warnings"].append(
                "duplicate_symbol_in_rows:" + str(_dup))
        if row.get("symbol") != symbol:
            return dict(_base, _error="symbol_mismatch")

        payloads = getattr(self, "_comparison_payloads", {}) or {}
        payload = payloads.get(symbol)
        _payload_missing = not isinstance(payload, dict)
        if _payload_missing:
            _base["_warnings"].append(
                "payload_missing:dependent_sections_not_available")

        def _safe(section_name, fn, default=None):
            try:
                return fn()
            except Exception as e:
                _base["_errors"].append({
                    "section": section_name,
                    "reason": type(e).__name__,
                    "impact": "isolated",
                })
                return default

        def _field(value, status="computed", source=None, reason=None,
                   period=None, trust_level=None, **extra):
            f = {"value": value, "status": status}
            if source:
                f["source"] = source
            if reason:
                f["reason"] = reason
            if period:
                f["period"] = period
            if trust_level is not None:
                f["trust_level"] = trust_level
            f.update(extra)
            return f

        # ===== METADATA =====
        metadata = {}
        sector_raw = row.get("sector", "—")
        had_asterisk = (isinstance(sector_raw, str)
                        and sector_raw.endswith("*"))
        sector_display = (sector_raw.rstrip("*")
                          if isinstance(sector_raw, str) else "—")

        metadata["symbol"] = _field(symbol)
        metadata["sector_raw"] = _field(sector_raw, had_asterisk=had_asterisk)
        metadata["sector_display"] = _field(sector_display)

        if payload:
            _meta = payload.get("metadata") or {}
            _po = _meta.get("period_order") or []
            _tw = _meta.get("trend_window_periods") or (
                _po[-5:] if _po else [])
            _periods = payload.get("periods") or []
            _lp = _periods[-1] if _periods else None
            # F23a-A: metadata.analysis_date removed from display snapshot.
            _basis = _po[-1] if _po else None
            metadata["period_basis"] = _field(
                _basis,
                status="computed" if _basis else "missing")
            metadata["full_period_order"] = list(_po)
            metadata["trend_window_periods"] = list(_tw)
            metadata["n_valid_periods"] = len(_po)
        else:
            metadata["period_basis"] = _field(
                None, status="not_available", reason="payload_missing")
            metadata["full_period_order"] = []
            metadata["trend_window_periods"] = []
            metadata["n_valid_periods"] = 0

        metadata["contract_version"] = _field(
            "single_stock_comparison/v1")

        # ===== TABLE COLUMNS =====
        tc = {}
        tc["symbol"] = _field(symbol)
        tc["sector"] = _field(sector_raw, had_asterisk=had_asterisk)

        _ip = row.get("industry_percentile")
        _ipn = row.get("industry_n")
        if _ip is None:
            tc["industry_pct"] = _field(
                None, status="missing",
                reason="industry_percentile_absent", n=_ipn)
        else:
            tc["industry_pct"] = _field(
                _ip, n=_ipn, source="row.industry_percentile")

        _dec = row.get("decision", "-")
        _dec_rec = row.get("decision_recommendation")
        _stars = None
        if payload and payload.get("periods"):
            _lp0 = payload["periods"][-1]
            _stars = ((_lp0.get("headline") or {})
                      .get("stars"))
        if _dec == "-":
            tc["decision"] = _field(
                None, status="missing", stars=None, recommendation=None)
        else:
            tc["decision"] = _field(
                _dec, stars=_stars, recommendation=_dec_rec)

        _bt_res = row.get("_bt_result")
        if not isinstance(_bt_res, dict):
            tc["business_trend"] = _field(
                None, status="not_available", reason="bt_result_absent")
        else:
            _bta = _bt_res.get("analysis") or {}
            tc["business_trend"] = _field(
                row.get("business_trend_text", "—"),
                bg=row.get("business_trend_bg", "#ffffff"),
                status=_bta.get("status") or "computed",
                temporal_valid=_bt_res.get("temporal_valid"))

        _v32 = row.get("_v32_result")
        if not isinstance(_v32, dict):
            tc["v32_trend"] = _field(
                None, status="not_available", reason="v32_result_absent")
        else:
            tc["v32_trend"] = _field(
                row.get("v32_text", "—"),
                bg=row.get("v32_bg", "#ffffff"),
                status=_v32.get("status") or "computed")

        # vs_index (structural source: _get_vs_index_dict)
        _vs = _safe("tc.vs_index", lambda: self._get_vs_index_dict(symbol), {})
        if not isinstance(_vs, dict):
            _vs = {}
        _vs_avail = _vs.get("available", False)
        _vs_trust = _vs.get("trust_level")
        if not _vs_avail:
            _vs_st = "not_available"
            _vs_reason = _vs.get("reason") or "vs_index_unavailable"
        elif _vs_trust == "unverified":
            _vs_st = "unverified"
            _vs_reason = "source_trust_unverified"
        elif _vs_trust == "suspected":
            _vs_st = "invalid"
            _vs_reason = "source_trust_suspected"
        else:
            _vs_st = "computed"
            _vs_reason = None
        _vs_txt, _vs_bg = _safe(
            "tc.vs_index.renderer",
            lambda: self._render_vs_index(symbol), ("—", "#ffffff"))
        tc["vs_index"] = {
            "value": _vs_txt, "bg": _vs_bg,
            "status": _vs_st, "reason": _vs_reason,
            "alpha_1m": _vs.get("alpha_1m"),
            "alpha_3m": _vs.get("alpha_3m"),
            "alpha_5m": _vs.get("alpha_5m"),
            "trust_level": _vs_trust,
            "source_meta": _vs.get("source_meta"),
            "raw_dict": _vs,
        }

        # gold (structural: _get_gold_alpha)
        _g = _safe("tc.gold", lambda: self._get_gold_alpha(symbol), {})
        if not isinstance(_g, dict):
            _g = {}
        _g_avail = _g.get("available", False)
        _g_st_raw = _g.get("status")
        _g_trust = _g.get("trust_level")
        # app_F22l: no multi_window_unsupported
        if not _g_avail:
            _g_st = "not_available"
            _g_reason = _g.get("reason") or "gold_unavailable"
        elif _g_st_raw == "suspected":
            _g_st = "invalid"
            _g_reason = "gold_suspected"
        elif _g_st_raw == "unverified_with_split_evidence":
            _g_st = "unverified"
            _g_reason = "gold_unverified_split_evidence"
        elif _g_trust == "unverified":
            _g_st = "unverified"
            _g_reason = "source_trust_unverified"
        elif _g_st_raw == "unavailable":
            _g_st = "missing"
            _g_reason = _g.get("reason") or "no_values"
        else:
            _g_st = "computed"
            _g_reason = None
        _g_txt, _g_bg = _safe(
            "tc.gold.renderer",
            lambda: self._render_gold(symbol), ("—", "#ffffff"))
        tc["gold"] = {
            "value": _g_txt, "bg": _g_bg,
            "status": _g_st, "reason": _g_reason,
            "alpha_1m": _g.get("alpha_1m"),
            "alpha_3m": _g.get("alpha_3m"),
            "alpha_5m": _g.get("alpha_5m"),
            "trust_level": _g_trust,
            "raw_dict": _g,
        }

        # latest..prev4 from payload['periods'] indexed by period_order
        _slots = ["latest", "prev", "prev2", "prev3", "prev4"]
        _rkeys = ["overall", "prev", "prev2", "prev3", "prev4"]
        _ri = getattr(self, "_comparison_rank_by_index", {}) or {}
        _po = metadata.get("full_period_order") or []
        _pbn = {}
        if payload and payload.get("periods"):
            for p in payload["periods"]:
                if isinstance(p, dict) and p.get("period"):
                    _pbn[p["period"]] = p
        for i, (sn, rk) in enumerate(zip(_slots, _rkeys)):
            idx = len(_po) - 1 - i
            if idx < 0:
                tc[sn] = _field(None, status="missing",
                                reason="insufficient_periods", rank=None)
                continue
            pname = _po[idx]
            pd = _pbn.get(pname)
            if pd is None:
                tc[sn] = _field(None, status="missing",
                                reason="period_data_absent",
                                period=pname, rank=None)
                continue
            score = pd.get("final_score_canonical")
            if score is None:
                score = (pd.get("headline") or {}).get("final_score")
            rank = (_ri.get(rk) or {}).get(symbol)
            if score is None:
                tc[sn] = _field(None, status="missing",
                                period=pname, rank=rank,
                                reason="score_absent")
            else:
                tc[sn] = _field(score, period=pname, rank=rank,
                                source="payload.periods")

        # rank_change — 3 independent subfields
        _rd_val = row.get("rank_change")
        _rd_meaningful = row.get("rank_change_meaningful", True)
        _rank_delta = {
            "value": _rd_val,
            "meaningful": _rd_meaningful,
            "sign_convention": "positive_means_rank_improved",
            "sign_note": ("rank_delta = prev_rank - current_rank; "
                          "positive = improvement"),
            "periods_compared": [
                _po[-2] if len(_po) >= 2 else None,
                _po[-1] if _po else None,
            ],
            "status": ("computed" if _rd_val is not None else "missing"),
        }
        if not _rd_meaningful:
            _rank_delta["gate_note"] = "universe_churn_detected"

        _agg = (payload or {}).get("aggregate_trend") or {}
        _sd_val = _agg.get("delta_full")
        _sd_st = "computed"
        _sd_reason = None
        if _sd_val is None:
            _cfg_d = ((payload or {}).get("metadata") or {}).get(
                "config_drift") or {}
            if _cfg_d.get("drift_detected"):
                _sd_st = "invalid"
                _sd_reason = "config_drift"
            elif _agg.get("n_obs", 0) < 2:
                _sd_st = "missing"
                _sd_reason = "insufficient_periods"
            else:
                _sd_st = "missing"
                _sd_reason = "delta_full_absent"
        _score_delta = {
            "value": _sd_val,
            "direction_asserted": _agg.get("direction_asserted"),
            "periods_compared": [
                _agg.get("first_period"), _agg.get("last_period"),
            ],
            "source": "aggregate_trend.delta_full",
            "status": _sd_st,
            "reason": _sd_reason,
        }

        _gate = getattr(self, "_comparison_gate", None) or {}
        _gs = _gate.get("status")
        if _gs in ("RESTRICTED", "UNKNOWN"):
            _gate_flag = _field(_gs, source="self._comparison_gate")
        elif _gs:
            _gate_flag = _field(None, status="computed",
                                source="self._comparison_gate",
                                note="gate_ok")
        else:
            _gate_flag = _field(None, status="not_available",
                                reason="gate_absent")

        tc["rank_change"] = {
            "rank_delta": _rank_delta,
            "score_delta": _score_delta,
            "gate_flag": _gate_flag,
        }

        # trajectory
        _traj = _safe("tc.trajectory",
                      lambda: self._compute_rank_trajectory(symbol), {})
        if not isinstance(_traj, dict):
            _traj = {}
        _tj_st = ("computed" if _traj.get("score") is not None
                  else "insufficient_data")
        _tw = metadata.get("trend_window_periods") or []
        _n = _traj.get("n_obs", 0)
        if _n > 0 and _tw:
            if _n == len(_tw):
                _cov = (f"n_obs={_n} rank snapshots from trend window "
                        f"({_tw[0]}..{_tw[-1]})")
            else:
                _cov = (f"n_obs={_n} from {len(_tw)} trend-window periods "
                        f"({_tw[0]}..{_tw[-1]})")
        else:
            _cov = f"n_obs={_n} (trend window metadata unavailable)"

        tc["trajectory"] = {
            "pattern": _traj.get("pattern", "—"),
            "score": _traj.get("score"),
            "n_obs": _n,
            "interpretation": _traj.get("interpretation"),
            "churn_warning": bool(_traj.get("churn_warning", False)),
            "universe_churn": _traj.get("universe_churn"),
            "coverage_note": _cov,
            "status": _tj_st,
        }

        # extended_8 — structural from analysis_windows.extended
        _ext = {}
        if payload:
            _ext = (payload.get("analysis_windows") or {}).get(
                "extended") or {}
        _ext_st = _ext.get("status", "not_available")
        _ext_txt, _ext_bg = _safe(
            "tc.extended_8.renderer",
            lambda: self._render_extended_cell(symbol), ("—", "#ffffff"))
        tc["extended_8"] = {
            "value": _ext_txt, "bg": _ext_bg,
            "score_slope": _ext.get("score_slope"),
            "n_obs": _ext.get("n_obs"),
            "window_size": _ext.get("window_size"),
            "period_coverage": _ext.get("period_coverage"),
            "status": _ext_st,
            "source": "payload.analysis_windows.extended",
        }

        # ===== COMPETITIVE POSITION =====
        cp = {}
        _orr = _ri.get("overall", {}) or {}
        _orank = _orr.get(symbol)
        _ototal = len(_orr) if _orr else 0
        cp["session_rank"] = _field(_orank, total=_ototal) if _orank \
            else _field(None, status="missing", total=_ototal)
        if _orank and _ototal:
            _pct = self._rank_to_percentile(_orank, _ototal)
            cp["session_percentile"] = _field(_pct)
        else:
            cp["session_percentile"] = _field(None, status="missing")

        # F-X6 fix (2026-11-14): populate sector_rank from session_peer_context
        # instead of hardcoding not_available. The comparison-table path
        # already computes this (via _build_session_peer_context); this
        # single-stock snapshot path now surfaces it. READ-ONLY with respect
        # to the engine — reuses an existing computation, does not recompute.
        try:
            _spc_fx6 = self._build_session_peer_context(symbol)
            if (isinstance(_spc_fx6, dict)
                    and _spc_fx6.get("available")
                    and isinstance(_spc_fx6.get("context"), dict)):
                _ctx_fx6 = _spc_fx6["context"]
                _sec_fx6 = _ctx_fx6.get("sector") or {}
                if isinstance(_sec_fx6, dict) and _sec_fx6.get("available"):
                    _sov_fx6 = _sec_fx6.get("overall") or {}
                    _sr_val = _sov_fx6.get("rank_in_session")
                    if _sr_val is None:
                        _sr_val = _sov_fx6.get("rank")
                    cp["sector_rank"] = _field(
                        _sr_val,
                        total=_sec_fx6.get("universe_size"),
                        industry=_sec_fx6.get("industry_key"),
                        source="session_peer_context.sector")
                else:
                    cp["sector_rank"] = _field(
                        None, status="not_available",
                        reason=(_sec_fx6.get("reason")
                                or "sector_unavailable"))
            else:
                _r_fx6 = (_spc_fx6.get("reason")
                          if isinstance(_spc_fx6, dict)
                          else "session_peer_context_failed")
                cp["sector_rank"] = _field(
                    None, status="not_available", reason=_r_fx6)
        except Exception as _e_fx6:
            cp["sector_rank"] = _field(
                None, status="error",
                reason="spc_exception:" + type(_e_fx6).__name__)

        _uni = getattr(self, "_comparison_universe_by_index", {}) or {}
        _uni_val = (_uni.get("overall") or {}).get(symbol)
        cp["session_universe_size"] = (
            _field(_uni_val,
                   note="session comparison size, not whole market")
            if _uni_val else _field(None, status="missing"))

        _churn = _traj.get("universe_churn")
        if _churn is not None:
            cp["universe_churn"] = _field(
                _churn,
                warning=bool(_traj.get("churn_warning", False)),
                threshold=0.3)
        else:
            cp["universe_churn"] = _field(
                None, status="not_available")

        cp["comparison_gate"] = {
            "status": _gs or "UNKNOWN",
            "restricted_axes": _gate.get("restricted_axes", []),
            "source": "self._comparison_gate",
        }

        # ===== MARKET RELATIVE =====
        mr = {}
        mr["vs_index"] = {
            "_source": "_get_vs_index_dict",
            "available": _vs_avail,
            "alpha_1m": _field(_vs.get("alpha_1m"),
                               status=_vs_st
                               if _vs.get("alpha_1m") is not None
                               else "missing"),
            "alpha_3m": _field(_vs.get("alpha_3m"),
                               status=_vs_st
                               if _vs.get("alpha_3m") is not None
                               else "missing"),
            "alpha_5m": _field(_vs.get("alpha_5m"),
                               status=_vs_st
                               if _vs.get("alpha_5m") is not None
                               else "missing"),
            "reason": _vs.get("reason"),
            "trust_level": _vs_trust,
            "calculation_valid": _vs.get("calculation_valid", False),
            "source_trusted": _vs.get("source_trusted", False),
            "eligible_for_ranking": _vs.get("eligible_for_ranking", False),
            "source_meta": _vs.get("source_meta"),
        }

        def _gold_alpha_field(k):
            _val = _g.get(k)
            _dk = "displayable_" + k[-2:]
            _disp_explicit = _g.get(_dk, None)
            if _disp_explicit is None:
                _wk_status = _g.get("status_" + k[-2:])
                _disp = (_val is not None
                         and _wk_status not in
                             ("pending_validation", "unavailable"))
            else:
                _disp = bool(_disp_explicit)
            if _val is None:
                _st = "missing"
                _rs = (_g.get("reason_" + k[-2:])
                       or _g_reason or "no_value")
            elif not _disp:
                _st = "unverified"
                _rs = (_g.get("reason_" + k[-2:])
                       or "not_displayable")
            else:
                _st = "computed"
                _rs = None
            return _field(_val, status=_st,
                          displayable=_disp, reason=_rs)

        mr["vs_gold"] = {
            "_source": "_get_gold_alpha",
            "available": _g_avail,
            "alpha_1m": _gold_alpha_field("alpha_1m"),
            "alpha_3m": _gold_alpha_field("alpha_3m"),
            "alpha_5m": _gold_alpha_field("alpha_5m"),
            "status_overall": _g_st_raw,
            "reason": _g_reason,
            "trust_level": _g_trust,
            "window_split_clean_1m": _g.get("window_split_clean_1m"),
            "window_split_clean_3m": _g.get("window_split_clean_3m"),
            "window_split_clean_5m": _g.get("window_split_clean_5m"),
            "source": _g.get("source") or "FIS_GOLD_DATA.json",
            "formula": "(1 + stock_return) / (1 + gold_return) - 1",
        }

        # ===== HISTORICAL TREND =====
        ht = {}
        if payload:
            ht["aggregate_trend"] = payload.get("aggregate_trend") or {}
            ht["business_performance_trend"] = (
                payload.get("business_performance_trend")
                or {"status": "not_available"})
            ht["business_performance_trend_v32"] = (
                payload.get("business_performance_trend_v32")
                or {"status": "not_available"})
        else:
            ht["aggregate_trend"] = {"status": "not_available",
                                     "reason": "payload_missing"}
            ht["business_performance_trend"] = {"status": "not_available",
                                                "reason": "payload_missing"}
            ht["business_performance_trend_v32"] = {"status": "not_available",
                                                    "reason": "payload_missing"}
        ht["rank_trajectory"] = dict(tc["trajectory"])

        # ===== FUNDAMENTAL ANALYSIS =====
        fa = {
            "modules": {}, "real_economics": {}, "derived_metrics": {},
            "top_positive_drivers": [], "top_negative_drivers": [],
            "real_vs_nominal_alerts": [],
        }
        if payload and payload.get("periods"):
            _lp1 = payload["periods"][-1]
            _ms = _lp1.get("module_scores") or {}
            for mod in ("profitability", "growth", "valuation",
                        "financial_health", "momentum"):
                _md = _ms.get(mod) or {}
                _sc = _md.get("score")
                _cov = _md.get("coverage")
                if _sc is None:
                    fa["modules"][mod] = _field(
                        None, status="missing", coverage=_cov)
                else:
                    fa["modules"][mod] = _field(_sc, coverage=_cov)
            fa["real_economics"] = dict(_lp1.get("real_economics") or {})
            fa["derived_metrics"] = dict(_lp1.get("derived_metrics") or {})
            _tp = _lp1.get("top_positive_drivers") or []
            fa["top_positive_drivers"] = [
                {"module": d.get("module"), "id": d.get("id"),
                 "impact": d.get("impact")}
                for d in _tp[:5] if isinstance(d, dict)]
            _tn = _lp1.get("top_negative_drivers") or []
            fa["top_negative_drivers"] = [
                {"module": d.get("module"), "id": d.get("id"),
                 "impact": d.get("impact")}
                for d in _tn[:5] if isinstance(d, dict)]
            fa["real_vs_nominal_alerts"] = list(
                (_lp1.get("headline") or {})
                .get("real_vs_nominal_alerts") or [])
        else:
            for mod in ("profitability", "growth", "valuation",
                        "financial_health", "momentum"):
                fa["modules"][mod] = _field(
                    None, status="not_available", reason="payload_missing")

        # ===== RISKS AND WARNINGS =====
        rw = {}
        if payload and payload.get("periods"):
            _lp2 = payload["periods"][-1]
            _risk = _lp2.get("risk") or {}
            _hl = _lp2.get("headline") or {}
            rw["risk_level"] = _field(_risk.get("level"))
            rw["risk_score"] = _field(_risk.get("score"))
            rw["gate"] = _field(_hl.get("confidence_gate"))
            rw["decision_usable"] = _field(_hl.get("decision_usable"))
            rw["flag_counts"] = dict(_lp2.get("flag_counts") or {})
            rw["limiting_reasons"] = list(
                _hl.get("limiting_reasons") or [])
            rw["data_quality"] = dict(_lp2.get("data_quality") or {})
            rw["temporal_integrity"] = dict(
                payload.get("temporal_integrity") or {})
        else:
            for k in ("risk_level", "risk_score", "gate",
                      "decision_usable"):
                rw[k] = _field(None, status="not_available",
                               reason="payload_missing")
            rw["flag_counts"] = {}
            rw["limiting_reasons"] = []
            rw["data_quality"] = {}
            rw["temporal_integrity"] = {"temporal_comparison_valid": None,
                                        "status": "not_available"}
        rw["comparison_gate"] = dict(cp["comparison_gate"])

        # ===== _unavailable (recursive walk) =====
        def _collect_unav(obj, prefix=""):
            if not isinstance(obj, dict):
                return
            if "status" in obj and obj["status"] != "computed":
                _base["_unavailable"].append({
                    "path": prefix or "<root>",
                    "status": obj["status"],
                    "reason": obj.get("reason"),
                    "period": obj.get("period"),
                    "trust_level": obj.get("trust_level"),
                })
                return
            for k, v in obj.items():
                if k.startswith("_"):
                    continue
                if k == "raw_dict":
                    continue
                _collect_unav(v,
                              f"{prefix}.{k}" if prefix else k)

        _collect_unav(tc, "table_columns")
        _collect_unav(cp, "competitive_position")
        _collect_unav(fa["modules"], "fundamental_analysis.modules")
        _collect_unav(rw, "risks_and_warnings")

        return dict(_base,
                    metadata=metadata,
                    table_columns=tc,
                    competitive_position=cp,
                    market_relative=mr,
                    historical_trend=ht,
                    fundamental_analysis=fa,
                    risks_and_warnings=rw)


    @staticmethod
    def _is_official_rank_eligible(report):
        """Fail-closed eligibility for official cross-symbol ranking.

        Weak/provisional and blocked/no-verdict observations may still be
        represented by diagnostic ranks, but cannot enter the official rank.
        Conditional/full gates require an explicit decision_usable=True.
        """
        if not isinstance(report, dict):
            return False
        head = report.get('headline') if isinstance(report.get('headline'), dict) else {}
        gate = str(head.get('confidence_gate') or '').strip().lower()
        grade = str(head.get('decision_grade') or '').strip().upper()
        classification = str(head.get('classification') or '').strip().lower()
        return bool(head.get('decision_usable') is True
                    and gate in ('full', 'conditional')
                    and grade not in ('NO_VERDICT', 'بدون تصمیم')
                    and classification != 'no_verdict')

    def _build_comparison_summary(self, target_symbol=None) -> dict:
        """
        Comparison Summary — Schema: comparison_summary/1.1

        - FIX-RANK-001: افزودن rank_universe به هر period و به latest
        - نمایش دقیق rank / universe به‌جای rank / comparison_size
        - FIX-RANK-002: attach trajectory به هر سهم
        - B-07: target_symbol (optional) builds only that stock's
          block; ranks are still computed over the full universe.
        """
        trend_data = getattr(self, '_comparison_trend_data', None) or []
        period_order = getattr(self, '_comparison_period_order', []) or []

        if not trend_data:
            return {}

        # B2.10: cross-industry comparable score uses one frozen common
        # module-weight vector. Industry-adjusted final_score remains intact
        # for single-stock decisions and within-industry analysis.
        _SELECTION_WEIGHTS_B210 = {
            "score": 0.40, "peer": 0.25, "risk": 0.20, "conviction": 0.15,
        }

        def _common_weight_score(_report):
            if _compute_common_weight_score_b210 is None:
                return None
            _result = _compute_common_weight_score_b210(_report)
            return _result.get("score") if isinstance(_result, dict) and _result.get("status") == "COMPUTED" else None

        def _global_selection_score(_report, _common_score, _peer_percentile):
            if _common_score is None or _peer_percentile is None:
                return None
            _risk = _report.get("risk") if isinstance(_report, dict) else None
            _risk_score = _risk.get("score") if isinstance(_risk, dict) else None
            _head = _report.get("headline") if isinstance(_report, dict) else None
            _conv = _head.get("confidence_conviction") if isinstance(_head, dict) else None
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v))
                   for v in (_risk_score, _conv)):
                return None
            _dims = {
                "score": max(0.0, min(100.0, float(_common_score))),
                "peer": max(0.0, min(100.0, float(_peer_percentile) * 100.0)),
                "risk": max(0.0, min(100.0, 100.0 - float(_risk_score))),
                "conviction": max(0.0, min(100.0, float(_conv) * 100.0)),
            }
            return sum(_dims[k] * _SELECTION_WEIGHTS_B210[k] for k in _SELECTION_WEIGHTS_B210)

        # B-07: validate target if provided
        if target_symbol is not None:
            _ts = str(target_symbol)
            if not any(s == _ts for s, _ in trend_data):
                return {}

        # --- فاز ۱: rank per-period ---
        # Diagnostic ranks retain all finite scores. Official ranks include
        # only full/conditional records with explicit decision_usable=True.
        _period_score_map = {}
        _period_official_score_map = {}
        _period_common_score_map = {}
        peer_universe_sizes = set()

        for sym, periods in trend_data:
            if not isinstance(periods, list):
                continue
            for p in periods:
                if not isinstance(p, dict):
                    continue
                report = self._get_trend_report(p)
                if not isinstance(report, dict):
                    continue
                pname = p.get('period')
                s = self._get_canonical_final_score(report)
                if pname and isinstance(s, (int, float)) and not isinstance(s, bool):
                    _period_score_map.setdefault(pname, {})[sym] = s
                    if self._is_official_rank_eligible(report):
                        _period_official_score_map.setdefault(pname, {})[sym] = s
                _cws = _common_weight_score(report)
                if pname and _cws is not None:
                    _period_common_score_map.setdefault(pname, {})[sym] = _cws

                reserved = report.get('_reserved') or {}
                pc = report.get('peer_context') or reserved.get('peer_context') or {}
                us = pc.get('universe_size')
                if isinstance(us, int):
                    peer_universe_sizes.add(us)

        period_scores = {pname: list(m.items()) for pname, m in _period_score_map.items()}
        period_diagnostic_universe_sizes = {
            pname: len(entries) for pname, entries in period_scores.items()
        }
        period_universe_sizes = {
            pname: len(entries) for pname, entries in _period_official_score_map.items()
        }
        period_diagnostic_ranks = {
            pname: compute_competition_ranks(dict(entries))
            for pname, entries in period_scores.items()
        }
        period_ranks = {
            pname: compute_competition_ranks(scores_map)
            for pname, scores_map in _period_official_score_map.items()
        }
        period_common_ranks = {
            pname: compute_competition_ranks(scores_map)
            for pname, scores_map in _period_common_score_map.items()
        }
        period_selection_score_map = {}
        for _pname, _scores_map in _period_common_score_map.items():
            _rank_map = period_common_ranks.get(_pname, {})
            _n = len(_scores_map)
            if _n < 3:
                # Peer percentile is not meaningful below the peer engine's
                # minimum universe size; retain common-weight score rank only.
                _pct_map = {}
            elif _n == 3:
                _pct_map = {s: (_n - _rank_map[s]) / (_n - 1)
                            for s in _scores_map if s in _rank_map}
            else:
                _pct_map = {s: (_n - _rank_map[s]) / (_n - 1)
                            for s in _scores_map if s in _rank_map}
            _selection = {}
            for _sym, _periods in trend_data:
                if _sym not in _scores_map:
                    continue
                for _period_item in (_periods if isinstance(_periods, list) else []):
                    if not isinstance(_period_item, dict) or _period_item.get("period") != _pname:
                        continue
                    _report = self._get_trend_report(_period_item)
                    _sel = _global_selection_score(_report, _scores_map.get(_sym), _pct_map.get(_sym))
                    if _sel is not None:
                        _selection[_sym] = _sel
                    break
            period_selection_score_map[_pname] = _selection
        period_selection_ranks = {
            pname: compute_competition_ranks(scores_map)
            for pname, scores_map in period_selection_score_map.items()
        }

        # --- فاز ۲: ساخت stocks ---
        # B-07: when target_symbol given, only its block is built.
        stocks_out = []
        _target = str(target_symbol) if target_symbol is not None else None
        for sym, periods in trend_data:
            if _target is not None and sym != _target:
                continue
            if not isinstance(periods, list):
                continue

            periods_dict = {}
            scores_seq = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                pname = p.get('period')
                if not pname:
                    continue
                ps = self._build_period_summary(p)
                if not ps:
                    continue
                ps['rank_in_session'] = period_ranks.get(pname, {}).get(sym)
                ps['rank_universe'] = period_universe_sizes.get(pname, 0)
                ps['diagnostic_rank_in_session'] = period_diagnostic_ranks.get(pname, {}).get(sym)
                ps['diagnostic_rank_universe'] = period_diagnostic_universe_sizes.get(pname, 0)
                _common_rank = period_common_ranks.get(pname, {}).get(sym)
                _common_n = len(_period_common_score_map.get(pname, {}))
                ps['common_weight_score'] = _period_common_score_map.get(pname, {}).get(sym)
                ps['common_weight_rank'] = _common_rank
                ps['common_weight_rank_universe'] = _common_n
                ps['common_weight_percentile'] = (
                    round((_common_n - _common_rank) / (_common_n - 1), 4)
                    if _common_rank is not None and _common_n > 1 else
                    (1.0 if _common_rank == 1 and _common_n == 1 else None)
                )
                ps['global_selection_score'] = period_selection_score_map.get(pname, {}).get(sym)
                ps['global_selection_rank'] = period_selection_ranks.get(pname, {}).get(sym)
                ps['global_selection_rank_universe'] = len(period_selection_score_map.get(pname, {}))
                ps['global_selection_scope'] = 'all_loaded_symbols_common_module_weights'
                ps['global_selection_authority'] = 'DIAGNOSTIC_ONLY'
                ps['rank_context'] = {
                    'period_key': pname,
                    'rank_scope': 'common_period_group',
                    'peer_universe_size': _common_n,
                    'score_basis': 'global_comparable_score_common_weights',
                    'selection_rank': ps['global_selection_rank'],
                    'selection_score': ps['global_selection_score'],
                    'authority': 'DIAGNOSTIC_ONLY',
                }
                ps['official_rank_eligible'] = ps['rank_in_session'] is not None
                periods_dict[pname] = ps
                s = ps.get('score')
                if isinstance(s, (int, float)):
                    scores_seq.append((pname, s))

            latest_score = None
            latest_score_period = None
            latest_rank = None
            latest_rank_universe = 0
            latest_diagnostic_rank = None
            latest_diagnostic_universe = 0
            latest_common_score = None
            latest_common_rank = None
            latest_common_universe = 0
            latest_common_percentile = None
            latest_global_selection_score = None
            latest_global_selection_rank = None
            latest_global_selection_universe = 0
            latest_stars = None
            latest_rec = None
            latest_gate = None
            latest_decision_usable = None
            for pname in reversed(period_order):
                if pname in periods_dict:
                    last_p = periods_dict[pname]
                    latest_score = last_p.get('score')
                    latest_score_period = pname
                    latest_stars = last_p.get('stars')
                    latest_rec = last_p.get('recommendation')
                    latest_gate = last_p.get('gate')
                    latest_decision_usable = last_p.get('decision_usable')
                    break

            # All official ranks must refer to the same latest M period.
            _common_rank_period = period_order[-1] if period_order else None
            _common_rank_item = periods_dict.get(_common_rank_period) if _common_rank_period else None
            _rank_reason = 'eligible'
            if _common_rank_item is None:
                _rank_reason = 'missing_common_latest_period'
            else:
                latest_rank = _common_rank_item.get('rank_in_session')
                latest_rank_universe = _common_rank_item.get('rank_universe') or 0
                latest_diagnostic_rank = _common_rank_item.get('diagnostic_rank_in_session')
                latest_diagnostic_universe = _common_rank_item.get('diagnostic_rank_universe') or 0
                latest_common_score = _common_rank_item.get('common_weight_score')
                latest_common_rank = _common_rank_item.get('common_weight_rank')
                latest_common_universe = _common_rank_item.get('common_weight_rank_universe') or 0
                latest_common_percentile = _common_rank_item.get('common_weight_percentile')
                latest_global_selection_score = _common_rank_item.get('global_selection_score')
                latest_global_selection_rank = _common_rank_item.get('global_selection_rank')
                latest_global_selection_universe = _common_rank_item.get('global_selection_rank_universe') or 0
                if latest_rank is None:
                    _gate_norm = str(_common_rank_item.get('gate') or '').strip().lower()
                    if _common_rank_item.get('decision_usable') is not True:
                        _rank_reason = 'decision_not_usable'
                    elif _gate_norm not in ('full', 'conditional'):
                        _rank_reason = 'provisional_gate'
                    else:
                        _rank_reason = 'not_official_rank_eligible'

            if len(scores_seq) >= 2:
                from_score = scores_seq[0][1]
                to_score = scores_seq[-1][1]
                delta = round(to_score - from_score, 2)
                direction = 'up' if delta > 1.0 else ('down' if delta < -1.0 else 'stable')
                trend = {
                    'direction': direction,
                    'delta': delta,
                    'from': from_score,
                    'to': to_score,
                }
            elif len(scores_seq) == 1:
                trend = {
                    'direction': 'single_period',
                    'delta': None,
                    'from': None,
                    'to': scores_seq[0][1],
                }
            else:
                trend = {
                    'direction': 'unknown',
                    'delta': None,
                    'from': None,
                    'to': None,
                }

            stocks_out.append({
                'symbol': sym,
                'latest': {
                    'score': latest_score,
                    'score_period_key': latest_score_period,
                    'rank_in_session': latest_rank,
                    'rank_universe': latest_rank_universe,
                    'diagnostic_rank_in_session': latest_diagnostic_rank,
                    'diagnostic_rank_universe': latest_diagnostic_universe,
                    'common_weight_score': latest_common_score,
                    'common_weight_rank': latest_common_rank,
                    'common_weight_rank_universe': latest_common_universe,
                    'common_weight_percentile': latest_common_percentile,
                    'global_selection_score': latest_global_selection_score,
                    'global_selection_rank': latest_global_selection_rank,
                    'global_selection_rank_universe': latest_global_selection_universe,
                    'global_selection_scope': 'all_loaded_symbols_common_module_weights',
                    'global_selection_authority': 'DIAGNOSTIC_ONLY',
                    'rank_context': {
                        'period_key': _common_rank_period,
                        'rank_scope': 'common_period_group',
                        'peer_universe_size': latest_common_universe,
                        'score_basis': 'global_comparable_score_common_weights',
                        'selection_rank': latest_global_selection_rank,
                        'selection_score': latest_global_selection_score,
                        'authority': 'DIAGNOSTIC_ONLY',
                    },
                    'rank_period_key': _common_rank_period,
                    'rank_scope': 'common_latest_period_official_eligible',
                    'rank_comparable': latest_rank is not None,
                    'rank_reason': _rank_reason,
                    'decision_usable': latest_decision_usable,
                    'stars': latest_stars,
                    'recommendation': latest_rec,
                    'gate': latest_gate,
                },
                'trend': trend,
                'periods': periods_dict,
            })

            # ✅ FIX-RANK-002 + app96: attach trajectory with full audit fields
            try:
                traj = self._compute_rank_trajectory(sym)
                if traj.get('score') is not None:
                    stocks_out[-1]['rank_trajectory'] = {
                        'pattern': traj['pattern'],
                        'score': traj['score'],
                        'n_obs': traj['n_obs'],
                        'interpretation': traj['interpretation'],
                        # app96: churn fields for downstream consumers
                        'churn_warning': bool(traj.get('churn_warning', False)),
                        'universe_churn': traj.get('universe_churn'),
                        'churn_threshold': traj.get('churn_threshold'),
                    }
            except Exception as _e:
                # app96: surface attach failure (was debug-only, silent)
                logger.warning("trajectory attach failed for %s: %s", sym, _e)

        peer_universe_size = max(peer_universe_sizes) if peer_universe_sizes else None
        if peer_universe_size is None and len(stocks_out) >= 5:
            peer_universe_size = len(stocks_out)

        # app97: attach per-symbol comparison_integrity from payload
        # app99: fallback to last period if top-level CI absent
        _payloads = getattr(self, '_comparison_payloads', {}) or {}
        for _stock in stocks_out:
            _sym = _stock.get('symbol')
            _payload = _payloads.get(_sym) or {}
            if not isinstance(_payload, dict):
                continue
            _ci = _payload.get('comparison_integrity')
            if not (isinstance(_ci, dict) and _ci):
                # app99: fallback — scan periods newest-first
                _periods = _payload.get('periods') or []
                for _p in reversed(_periods):
                    if not isinstance(_p, dict):
                        continue
                    _cand = _p.get('comparison_integrity')
                    if isinstance(_cand, dict) and _cand:
                        _ci = _cand
                        break
            if isinstance(_ci, dict) and _ci:
                _stock['comparison_integrity'] = _ci

        # app15a (F-127b, Q1=yes): propagate comparison_gate so AI
        # consumers can distinguish verified ranking from RESTRICTED.
        # Source: self._comparison_gate set by _show_comparison_page
        # via ComparisonSession.check_comparability(). This is a
        # PROJECTION, not a recomputation.
        _gate_for_summary = getattr(self, '_comparison_gate', None)
        if not isinstance(_gate_for_summary, dict):
            _gate_for_summary = {
                "status": "UNKNOWN",
                "axes": {},
                "note": "comparison_gate missing on self (called outside _show_comparison_page?)",
            }
        _restricted_axes = sorted([
            k for k, v in (_gate_for_summary.get("axes") or {}).items()
            if isinstance(v, dict) and v.get("status") in ("RESTRICTED", "UNKNOWN")
        ])

        return {
            'schema_version': _COMPARISON_SUMMARY_SCHEMA_VERSION,
            'report_type': 'comparison_summary',
            'generated_at': datetime.now().isoformat(),
            'overview': {
                'comparison_size': len(stocks_out),
                'total_comparison_size': len(trend_data),
                'peer_universe_size': peer_universe_size,
                'period_count': len(period_order),
                'period_order': list(period_order),
            },
            'comparison_gate': {
                'status': _gate_for_summary.get('status', 'UNKNOWN'),
                'restricted_axes': _restricted_axes,
                'all_axes': _gate_for_summary.get('axes', {}),
                'source': 'comparison_session.check_comparability',
                'note': (
                    'app15a (F-127b): status=RESTRICTED means the ranking '
                    'is diagnostic only. Do NOT treat as verified. '
                    'status=BLOCKED would have prevented reaching this '
                    'function (guard in _show_comparison_page).'
                ),
            },
            'stocks': stocks_out,
        }

    def _format_single_stock_comparison_text(self, snapshot: dict) -> str:
        """Phase B (D4): render snapshot as Persian text. Never raises."""
        if not isinstance(snapshot, dict):
            return "\u26a0 snapshot \u0646\u0627\u0645\u0639\u062a\u0628\u0631\n"
        if snapshot.get("_error"):
            return ("\u26a0 \u06af\u0632\u0627\u0631\u0634 \u06a9\u067e\u06cc "
                    "\u062a\u06a9 \u062a\u0648\u0644\u06cc\u062f "
                    "\u0646\u0634\u062f\n\u0639\u0644\u062a: "
                    + str(snapshot.get("_error")) + "\n")

        lines = []

        def _fmt(v, spec=".1f"):
            if v is None:
                return "\u2014"
            if isinstance(v, bool):
                return "True" if v else "False"
            if isinstance(v, (int, float)):
                try:
                    return format(v, spec)
                except Exception:
                    return str(v)
            return str(v)

        def _tag(status, reason=None):
            if status == "computed":
                return ""
            labels = {
                "missing": " [\u0646\u0627\u0645\u0648\u062c\u0648\u062f]",
                "not_available": " [\u062f\u0631 \u062f\u0633\u062a\u0631\u0633 \u0646\u06cc\u0633\u062a]",
                "not_applicable": " [\u0646\u0627\u0645\u0631\u062a\u0628\u0637]",
                "invalid": " [\u0646\u0627\u0645\u0639\u062a\u0628\u0631]",
                "unverified": " [\u062a\u0623\u06cc\u06cc\u062f\u0646\u0634\u062f\u0647]",
            }
            tag = labels.get(status, " [" + str(status) + "]")
            if reason:
                tag = tag[:-1] + ": " + str(reason) + "]"
            return tag

        def _rf(field, spec=".1f"):
            if not isinstance(field, dict):
                return _fmt(field, spec)
            return (_fmt(field.get("value"), spec)
                    + _tag(field.get("status", "missing"),
                           field.get("reason")))

        def _pct(v):
            if v is None:
                return "\u2014"
            if isinstance(v, (int, float)):
                return "{:+.1f}%".format(v * 100.0)
            return str(v)

        # HEADER
        sym = snapshot.get("_symbol", "?")
        lines.append("\u2550" * 67)
        lines.append("FIS \u2014 \u06a9\u067e\u06cc \u062a\u06a9 "
                     "\u0633\u0647\u0645  |  " + sym)
        lines.append("\u2550" * 67)
        lines.append("")

        # 1. METADATA
        meta = snapshot.get("metadata", {}) or {}
        lines.append("\u258c \u0645\u0634\u062e\u0635\u0627\u062a "
                     "\u06af\u0632\u0627\u0631\u0634")
        lines.append("\u2500" * 58)
        lines.append("schema:                     "
                     "single_stock_comparison/v1")
        lines.append("symbol:                     "
                     + _rf(meta.get("symbol", {})))
        _sec_r = meta.get("sector_raw") or {}
        _sec_ast = (_sec_r.get("had_asterisk")
                    if isinstance(_sec_r, dict) else False)
        _sec_v = (_sec_r.get("value")
                  if isinstance(_sec_r, dict) else _sec_r)
        lines.append("sector (raw):               "
                     + str(_sec_v or "\u2014")
                     + (" (industry fallback)" if _sec_ast else ""))
        lines.append("sector (display):           "
                     + _rf(meta.get("sector_display", {})))
        lines.append("period_basis:               "
                     + _rf(meta.get("period_basis", {})))
        lines.append("comparison_size:            "
                     + str(snapshot.get("_comparison_size", 0)))
        _po = meta.get("full_period_order") or []
        if _po:
            lines.append("periods_available:          " + ", ".join(_po))
        _tw = meta.get("trend_window_periods") or []
        if _tw and _tw != _po:
            lines.append("trend_window (last 5):      " + ", ".join(_tw))
        lines.append("")

        # 2. SIXTEEN COLUMNS
        tc = snapshot.get("table_columns", {}) or {}
        lines.append("\u258c \u0633\u062a\u0648\u0646\u200c\u0647\u0627\u06cc "
                     "\u062c\u062f\u0648\u0644 \u0645\u0642\u0627\u06cc\u0633\u0647 "
                     "\u2014 \u06f1\u06f6 \u0633\u062a\u0648\u0646")
        lines.append("\u2500" * 58)
        lines.append(" 1. symbol:                  "
                     + _rf(tc.get("symbol", {})))
        lines.append(" 2. sector:                  "
                     + _rf(tc.get("sector", {})))
        _ip = tc.get("industry_pct") or {}
        _ip_v = _ip.get("value") if isinstance(_ip, dict) else None
        _ip_n = _ip.get("n") if isinstance(_ip, dict) else None
        if _ip_v is not None:
            lines.append(" 3. industry_pct:            "
                         "{:.1f}% [n={}]".format(_ip_v, _ip_n))
        else:
            lines.append(" 3. industry_pct:            \u2014"
                         + _tag((_ip.get("status") if isinstance(_ip, dict)
                                 else "missing"),
                                (_ip.get("reason")
                                 if isinstance(_ip, dict) else None)))
        _dec = tc.get("decision") or {}
        _dec_v = _dec.get("value") if isinstance(_dec, dict) else None
        _dec_st = (_dec.get("stars")
                   if isinstance(_dec, dict) else None)
        _dec_rc = (_dec.get("recommendation")
                   if isinstance(_dec, dict) else None)
        _stars = ("\u2605" * _dec_st
                  + "\u2606" * (5 - _dec_st)) \
            if isinstance(_dec_st, int) else ""
        _dec_disp = ""
        if _dec_v and _dec_v != "-":
            _dec_disp = str(_dec_v)
        elif _dec_rc:
            _dec_disp = str(_dec_rc)
            if _stars:
                _dec_disp += " " + _stars
        if not _dec_disp:
            _dec_disp = "\u2014"
        lines.append(" 4. decision:                " + _dec_disp)
        _bt = tc.get("business_trend") or {}
        lines.append(" 5. business_trend:          "
                     + str((_bt.get("value") if isinstance(_bt, dict)
                            else None) or "\u2014")
                     + _tag((_bt.get("status")
                             if isinstance(_bt, dict) else "missing")))
        _v32 = tc.get("v32_trend") or {}
        lines.append(" 6. v32_trend (ACTIVE DIAGNOSTIC): "
                     + str((_v32.get("value") if isinstance(_v32, dict)
                            else None) or "\u2014")
                     + _tag((_v32.get("status")
                             if isinstance(_v32, dict) else "missing")))
        _vs = tc.get("vs_index") or {}
        # app_F22h (2026-11-09): use masked/rendered value (respects F04 trust matrix)
        # Prior: displayed raw alpha_1m even when trust=suspected (e.g. TELISE
        # showed "-107.9% | -132.8% | -178.3%" for a suspected-split symbol).
        # Now: `value` is the output of _render_vs_index, which already
        # returns "⚠ N/A (suspected)", "؟ unverified", or verified numbers.
        _vs_display = _vs.get("value") if isinstance(_vs, dict) else None
        _vs_disp_str = (str(_vs_display).strip()
                        if _vs_display is not None
                        and str(_vs_display).strip() else "\u2014")
        _vs_status = (_vs.get("status")
                      if isinstance(_vs, dict) else "missing")
        _vs_reason = (_vs.get("reason")
                      if isinstance(_vs, dict) else None)
        _vs_line = " 7. vs_index:                " + _vs_disp_str
        # Only add status tag when value is plain (no mask char already present)
        if not any(_sym_m in _vs_disp_str
                   for _sym_m in ("\u26a0", "\u061F", "N/A", "unverified",
                                  "suspected")):
            if _vs_status and _vs_status != "computed":
                _vs_line += _tag(_vs_status, _vs_reason)
        lines.append(_vs_line)
        _g = tc.get("gold") or {}
        # app_F22h: same fix for gold (previously displayed raw alpha_*m)
        _g_display = _g.get("value") if isinstance(_g, dict) else None
        _g_disp_str = (str(_g_display).strip()
                       if _g_display is not None
                       and str(_g_display).strip() else "\u2014")
        _g_status = (_g.get("status")
                     if isinstance(_g, dict) else "missing")
        _g_reason = (_g.get("reason")
                     if isinstance(_g, dict) else None)
        _g_line = " 8. vs_gold:                 " + _g_disp_str
        if not any(_sym_g in _g_disp_str
                   for _sym_g in ("\u26a0", "\u061F", "N/A", "unverified",
                                  "suspected")):
            if _g_status and _g_status != "computed":
                _g_line += _tag(_g_status, _g_reason)
        lines.append(_g_line)
        for i, slot in enumerate(["latest", "prev", "prev2",
                                  "prev3", "prev4"]):
            s = tc.get(slot) or {}
            pname = s.get("period", "\u2014")
            val = s.get("value")
            rank = s.get("rank")
            status = s.get("status", "computed")
            prefix = "{:2d}. {}:".format(i + 9, pname)
            if val is not None:
                rank_str = (" (rank {})".format(rank)
                            if rank is not None else "")
                lines.append(prefix + " " * (30 - len(prefix))
                             + "{:.1f}{}".format(val, rank_str))
            else:
                lines.append(prefix + " " * (30 - len(prefix))
                             + "\u2014"
                             + _tag(status, s.get("reason")))
        _rc = tc.get("rank_change") or {}
        _rd = _rc.get("rank_delta") or {}
        _sd = _rc.get("score_delta") or {}
        _rd_v = _rd.get("value") if isinstance(_rd, dict) else None
        _rd_ok = _rd.get("meaningful", True) if isinstance(_rd, dict) else True
        _sd_v = _sd.get("value") if isinstance(_sd, dict) else None
        _sd_ok = (_sd.get("direction_asserted")
                  if isinstance(_sd, dict) else None)
        if _rd_v is None:
            _rd_s = "\u2014"
        elif _rd_v > 0:
            _rd_s = "\u25b2 " + str(_rd_v)
        elif _rd_v < 0:
            _rd_s = "\u25bc " + str(abs(_rd_v))
        else:
            _rd_s = "\u25ba 0"
        if not _rd_ok:
            _rd_s += " [churn]"
        _sd_s = ("{:+.2f}".format(_sd_v)
                 if isinstance(_sd_v, (int, float)) else "\u2014")
        if _sd_ok is False:
            _sd_s += " [not asserted]"
        lines.append("14. rank_change:             "
                     + _rd_s + "  [\u0394score: " + _sd_s + "]")
        _gf = _rc.get("gate_flag") or {}
        _gf_v = _gf.get("value") if isinstance(_gf, dict) else None
        if _gf_v in ("RESTRICTED", "UNKNOWN"):
            lines.append("    gate_flag:               \u26a0 " + _gf_v)
        _tj = tc.get("trajectory") or {}
        _tj_pat = _tj.get("pattern", "\u2014") if isinstance(_tj, dict) else "\u2014"
        _tj_sc = _tj.get("score") if isinstance(_tj, dict) else None
        _tj_n = _tj.get("n_obs", 0) if isinstance(_tj, dict) else 0
        _tj_cov = _tj.get("coverage_note", "") if isinstance(_tj, dict) else ""
        _tj_st = _tj.get("status", "missing") if isinstance(_tj, dict) else "missing"
        _tj_sc_s = "{:.0f}".format(_tj_sc) if isinstance(_tj_sc, (int, float)) else "\u2014"
        lines.append("15. trajectory:              "
                     + str(_tj_pat) + " | " + _tj_sc_s
                     + _tag(_tj_st))
        if _tj_cov:
            lines.append("    (" + _tj_cov + ")")
        _e8 = tc.get("extended_8") or {}
        lines.append("16. extended_8:              "
                     + str((_e8.get("value") if isinstance(_e8, dict)
                            else None) or "\u2014")
                     + _tag((_e8.get("status")
                             if isinstance(_e8, dict) else "missing")))
        lines.append("")

        # 3. COMPETITIVE
        cp = snapshot.get("competitive_position", {}) or {}
        lines.append("\u258c \u062c\u0627\u06cc\u06af\u0627\u0647 "
                     "\u0631\u0642\u0627\u0628\u062a\u06cc")
        lines.append("\u2500" * 58)
        _sr = cp.get("session_rank") or {}
        lines.append("session_rank:               "
                     + str((_sr.get("value") if isinstance(_sr, dict)
                            else None) or "\u2014")
                     + " / "
                     + str((_sr.get("total") if isinstance(_sr, dict)
                            else None) or "\u2014"))
        _sp = cp.get("session_percentile", {})
        _sp_v = _sp.get("value") if isinstance(_sp, dict) else None
        _sp_st = _sp.get("status") if isinstance(_sp, dict) else "missing"
        if _sp_v is not None:
            lines.append(
                "session_percentile:         {:.1f}%".format(
                    _sp_v * 100.0))
        else:
            lines.append("session_percentile:         \u2014"
                         + _tag(_sp_st))
        # sector_rank (cosmetic): show "N / M" for rank fields,
        # not "N.0". Rank is integer, total is integer; _fmt uses
        # .1f which makes 3 look like "3.0" (misleading).
        _sr_fx = cp.get("sector_rank") or {}
        if isinstance(_sr_fx, dict) and _sr_fx.get("value") is not None:
            try:
                _sr_v = int(_sr_fx["value"])
                _sr_t = _sr_fx.get("total")
                if isinstance(_sr_t, (int, float)) and not isinstance(_sr_t, bool):
                    lines.append("sector_rank:                {} / {}".format(_sr_v, int(_sr_t)))
                else:
                    lines.append("sector_rank:                {}".format(_sr_v))
            except (TypeError, ValueError):
                lines.append("sector_rank:                "
                             + _rf(cp.get("sector_rank", {})))
        else:
            lines.append("sector_rank:                "
                         + _rf(cp.get("sector_rank", {})))
        _us = cp.get("session_universe_size") or {}
        lines.append("session_universe_size:      "
                     + str((_us.get("value") if isinstance(_us, dict)
                            else None) or "\u2014"))
        _uch = cp.get("universe_churn") or {}
        if isinstance(_uch, dict) and _uch.get("value") is not None:
            _uch_s = "{:.2f}".format(_uch["value"])
            if _uch.get("warning"):
                _uch_s += " \u26a0 > {}".format(
                    _uch.get("threshold", 0.3))
            lines.append("universe_churn:             " + _uch_s)
        _cg = cp.get("comparison_gate") or {}
        lines.append("comparison_gate:            gate="
                     + str(_cg.get("status", "UNKNOWN")))
        if _cg.get("restricted_axes"):
            lines.append("restricted_axes:            "
                         + ", ".join(_cg["restricted_axes"]))
        lines.append("")

        # 4. MARKET RELATIVE
        mr = snapshot.get("market_relative", {}) or {}
        vs = mr.get("vs_index", {}) or {}
        g = mr.get("vs_gold", {}) or {}
        lines.append("\u258c \u0639\u0645\u0644\u06a9\u0631\u062f "
                     "\u0646\u0633\u0628\u062a \u0628\u0647 "
                     "\u0628\u0627\u0632\u0627\u0631")
        lines.append("\u2500" * 58)
        lines.append("vs_index (TEDPIX):")
        for k in ("alpha_1m", "alpha_3m", "alpha_5m"):
            lines.append("  " + k + ":                "
                         + _rf(vs.get(k, {})))
        _sm = vs.get("source_meta") or {}
        if isinstance(_sm, dict):
            for mk in ("benchmark", "method", "basis"):
                if _sm.get(mk):
                    lines.append("  " + mk + ": " + str(_sm[mk]))
        lines.append("  trust_level:         "
                     + str(vs.get("trust_level") or "\u2014"))
        lines.append("")
        lines.append("vs_gold:")
        for k in ("alpha_1m", "alpha_3m", "alpha_5m"):
            _fk = g.get(k, {}) or {}
            _fv = _fk.get("value") if isinstance(_fk, dict) else None
            _fd = _fk.get("displayable") if isinstance(_fk, dict) else False
            _fst = _fk.get("status", "missing") if isinstance(_fk, dict) else "missing"
            disp = _pct(_fv) if _fd else "\u2014"
            lines.append("  " + k + ":                "
                         + disp + _tag(_fst))
        lines.append("  formula: "
                     + str(g.get("formula") or "\u2014"))
        lines.append("")

        # 5. HISTORICAL TREND
        ht = snapshot.get("historical_trend", {}) or {}
        _agg = ht.get("aggregate_trend") or {}
        lines.append("\u258c \u0631\u0648\u0646\u062f "
                     "\u062a\u0627\u0631\u06cc\u062e\u06cc")
        lines.append("\u2500" * 58)
        lines.append("aggregate_trend ({} \u2192 {}):".format(
            _agg.get("first_period", "\u2014"),
            _agg.get("last_period", "\u2014")))
        lines.append("  first_score:          "
                     + _fmt(_agg.get("first_score")))
        lines.append("  last_score:           "
                     + _fmt(_agg.get("last_score")))
        lines.append("  delta_full:           "
                     + _fmt(_agg.get("delta_full"), "+.2f"))
        lines.append("  direction:            "
                     + str(_agg.get("direction", "\u2014")))
        if _agg.get("direction_asserted") is False:
            lines.append("  direction_asserted:   \u26a0 False ("
                         + str(_agg.get("direction_reason", "unknown"))
                         + ")")
        elif _agg.get("direction_asserted") is None:
            lines.append("  direction_asserted:   UNKNOWN (temporal validity unavailable)")
        lines.append("  n_obs:                "
                     + str(_agg.get("n_obs", 0)))
        lines.append("")
        _bpt = ht.get("business_performance_trend") or {}
        lines.append("business_performance_trend (ACTIVE COMPATIBILITY DIAGNOSTIC):")
        lines.append("  status:               "
                     + str(_bpt.get("status", "\u2014")))
        lines.append("  score:                "
                     + _fmt(_bpt.get("score")))
        lines.append("  direction:            "
                     + str(_bpt.get("direction", "\u2014")))
        lines.append("")
        _v32b = ht.get("business_performance_trend_v32") or {}
        lines.append("business_performance_trend_v32 (ACTIVE DIAGNOSTIC):")
        lines.append("  status:               "
                     + str(_v32b.get("status", "\u2014")))
        lines.append("  score:                "
                     + _fmt(_v32b.get("score")))
        lines.append("")
        _rt = ht.get("rank_trajectory") or {}
        lines.append("rank_trajectory:")
        lines.append("  pattern:              "
                     + str(_rt.get("pattern", "\u2014")))
        lines.append("  n_obs:                "
                     + str(_rt.get("n_obs", 0)))
        if _rt.get("coverage_note"):
            lines.append("  coverage:             "
                         + str(_rt["coverage_note"]))
        lines.append("")

        # 6. FUNDAMENTAL
        fa = snapshot.get("fundamental_analysis", {}) or {}
        mods = fa.get("modules") or {}
        lines.append("\u258c \u062a\u062d\u0644\u06cc\u0644 "
                     "\u0628\u0646\u06cc\u0627\u062f\u06cc")
        lines.append("\u2500" * 58)
        for mod in ("profitability", "growth", "valuation",
                    "financial_health", "momentum"):
            m = mods.get(mod, {}) or {}
            _v = m.get("value")
            _cov = m.get("coverage")
            _st = m.get("status", "missing")
            cov_s = (" [coverage {:.0%}]".format(_cov)
                     if isinstance(_cov, (int, float)) else "")
            val_s = (_fmt(_v) if _v is not None else "\u2014")
            lines.append("  {:22s} {}{}".format(
                mod + ":", val_s, cov_s) + _tag(_st))
        lines.append("")
        _re_ = fa.get("real_economics") or {}
        if _re_:
            lines.append("real_economics:")
            for k, lbl in (("roe_real", "ROE"),
                           ("real_roa", "ROA"),
                           ("real_revenue_growth_3m", "Rev 3m"),
                           ("real_revenue_growth_9m", "Rev 9m")):
                if _re_.get(k) is not None:
                    lines.append("  {:22s} {:+.4f}".format(
                        lbl + ":", _re_[k]))
            lines.append("")
        _tp = fa.get("top_positive_drivers") or []
        if _tp:
            lines.append("top_positive_drivers:")
            for i, d in enumerate(_tp, 1):
                if isinstance(d, dict):
                    lines.append("  {}. {}.{}: {:+.2f}".format(
                        i, d.get("module"), d.get("id"),
                        d.get("impact", 0)))
            lines.append("")
        _tn = fa.get("top_negative_drivers") or []
        if _tn:
            lines.append("top_negative_drivers:")
            for i, d in enumerate(_tn, 1):
                if isinstance(d, dict):
                    lines.append("  {}. {}.{}: {:+.2f}".format(
                        i, d.get("module"), d.get("id"),
                        d.get("impact", 0)))
            lines.append("")
        _al = fa.get("real_vs_nominal_alerts") or []
        if _al:
            lines.append("\u26a0 real_vs_nominal_alerts:")
            for a in _al[:5]:
                if isinstance(a, dict):
                    lines.append("  \u2022 " + str(a.get("message", "")))
            lines.append("")

        # 7. RISKS
        rw = snapshot.get("risks_and_warnings", {}) or {}
        lines.append("\u258c \u0631\u06cc\u0633\u06a9\u200c\u0647\u0627 "
                     "\u0648 \u0647\u0634\u062f\u0627\u0631\u0647\u0627")
        lines.append("\u2500" * 58)
        lines.append("risk_level:                 "
                     + _rf(rw.get("risk_level", {})))
        lines.append("risk_score:                 "
                     + _rf(rw.get("risk_score", {}), ".2f"))
        lines.append("gate:                       "
                     + _rf(rw.get("gate", {})))
        lines.append("decision_usable:            "
                     + _rf(rw.get("decision_usable", {})))
        _fc = rw.get("flag_counts") or {}
        if _fc:
            lines.append(
                "flag_counts:                "
                "critical={} major={} minor={} diag={} dec_aff={}"
                .format(_fc.get("critical", 0),
                        _fc.get("major", 0),
                        _fc.get("minor", 0),
                        _fc.get("diagnostic", 0),
                        _fc.get("decision_affecting", 0)))
        _lr = rw.get("limiting_reasons") or []
        if _lr:
            lines.append("limiting_reasons:")
            for r in _lr:
                lines.append("  - " + str(r))
        _dq = rw.get("data_quality") or {}
        if _dq:
            lines.append("data_quality:               trust="
                         + _fmt(_dq.get("trust"), ".1f")
                         + " anomaly=" + str(_dq.get("anomaly_count", 0))
                         + " risk=" + str(_dq.get("data_risk_level", "\u2014")))
        _ti = rw.get("temporal_integrity") or {}
        lines.append("temporal_integrity:         valid="
                     + str(_ti.get("temporal_comparison_valid"))
                     + " trust="
                     + str(_ti.get("trust_level") or "\u2014"))
        lines.append("")

        # 8. SUMMARY (projective only, from existing data)
        lines.append("\u258c \u062c\u0645\u0639\u200c\u0628\u0646\u062f\u06cc "
                     "\u062a\u062d\u0644\u06cc\u0644\u06cc "
                     "(\u067e\u0631\u0648\u0698\u06a9\u0634\u0646)")
        lines.append("\u2500" * 58)
        _val_mods = []
        for mod, m in mods.items():
            if isinstance(m, dict) and m.get("value") is not None:
                _val_mods.append((mod, m["value"]))
        _val_mods.sort(key=lambda x: -x[1])
        if len(_val_mods) >= 3:
            lines.append("top_3_modules:")
            for mod, v in _val_mods[:3]:
                lines.append("  {:22s} {:.1f}".format(mod + ":", v))
        elif len(_val_mods) >= 1:
            lines.append("modules_with_data (only {}):".format(
                len(_val_mods)))
            for mod, v in _val_mods:
                lines.append("  {:22s} {:.1f}".format(mod + ":", v))
        else:
            lines.append("top_modules: \u2014 "
                         "(no module has valid value)")
        lines.append("")
        if len(_val_mods) >= 2:
            lines.append("bottom_2_modules:")
            for mod, v in _val_mods[-2:]:
                lines.append("  {:22s} {:.1f}".format(mod + ":", v))
        else:
            lines.append("bottom_2_modules: \u2014")
        lines.append("")
        _unav = snapshot.get("_unavailable") or []
        lines.append("data_limitations: {} non-computed fields".format(
            len(_unav)))
        for u in _unav[:3]:
            if isinstance(u, dict):
                lines.append("  \u2022 " + str(u.get("path"))
                             + ": " + str(u.get("status"))
                             + ((" (" + str(u.get("reason")) + ")")
                                if u.get("reason") else ""))
        if len(_unav) > 3:
            lines.append("  ... and {} more".format(len(_unav) - 3))
        _errs = snapshot.get("_errors") or []
        if _errs:
            lines.append("")
            lines.append("\u26a0 isolated_errors:")
            for e in _errs[:3]:
                if isinstance(e, dict):
                    lines.append("  \u2022 " + str(e.get("section"))
                                 + ": " + str(e.get("reason")))
        lines.append("")

        # FOOTER
        lines.append("\u2550" * 67)
        lines.append("generated: "
                     + str(snapshot.get("_generated_at", "?"))
                     + " | FIS v54 | contract: single_stock_comparison/v1")
        lines.append("\u2550" * 67)

        return "\n".join(lines)


    def _comparison_mode_a_meta(self, sym):
        """Project decision-grade Mode-A evidence for the multi-stock table."""
        payloads = getattr(self, '_comparison_mode_a_payloads', {}) or {}
        d = payloads.get(sym) if isinstance(payloads, dict) else None
        if not isinstance(d, dict):
            return {'out_score': None, 'out_risk': '—', 'out_conf': None,
                    'out_gate': '—', 'out_decision': '—', 'critical_flags': None, 'active_flag_count': None, 'conviction': None,
                    'out_profit': None, 'out_growth': None, 'out_valuation': None,
                    'out_finhealth': None, 'out_momentum': None, 'weight_regime_status': 'N/A', 'industry_profile_status': 'N/A', 'value_integrity_status': 'N/A', '_mode_a': None}
        snap = d.get('score_snapshot') if isinstance(d.get('score_snapshot'), dict) else {}
        fd = d.get('final_decision') if isinstance(d.get('final_decision'), dict) else {}
        risk = d.get('risk') if isinstance(d.get('risk'), dict) else {}
        conf = d.get('confidence') if isinstance(d.get('confidence'), dict) else {}
        dc = d.get('decision_confidence') if isinstance(d.get('decision_confidence'), dict) else {}
        ds = d.get('decision_state') if isinstance(d.get('decision_state'), dict) else {}
        fc = d.get('flag_counts') if isinstance(d.get('flag_counts'), dict) else {}
        sev = fc.get('diagnostic_severity_counts') if isinstance(fc.get('diagnostic_severity_counts'), dict) else {}
        critical = sev.get('critical', fc.get('critical'))
        _active_flags = d.get('active_flags') if isinstance(d.get('active_flags'), list) else []
        score = fd.get('final_score_canonical', fd.get('final_score', snap.get('final_score')))
        confidence = conf.get('confidence_score', dc.get('score'))
        gate = dc.get('gate', (ds.get('confidence') or {}).get('gate'))
        usable = dc.get('decision_usable', ds.get('decision_usable'))
        gate_text = str(gate or '—').upper()
        if usable is False:
            gate_text += '/NO'
        elif usable is True:
            gate_text += '/YES'
        modules = d.get('module_scores') if isinstance(d.get('module_scores'), dict) else {}
        def _module_score(name):
            entry = modules.get(name)
            value = entry.get('score') if isinstance(entry, dict) else None
            return value if isinstance(value, (int, float)) else None
        conviction = conf.get('conviction', dc.get('conviction'))
        _axis_audit = getattr(self, '_comparison_axis_audit', {}) or {}
        _axis_symbols = _axis_audit.get('symbols') if isinstance(_axis_audit, dict) else {}
        _axis_row = _axis_symbols.get(sym, {}) if isinstance(_axis_symbols, dict) else {}
        _wr_status = ((_axis_row.get('weight_regime') or {}).get('status') or 'N/A')
        _ip_status = ((_axis_row.get('industry_profile') or {}).get('status') or 'N/A')
        _vi_status = ((_axis_row.get('value_integrity') or {}).get('status') or 'N/A')
        return {'out_score': score if isinstance(score, (int, float)) else None,
                'out_risk': str(risk.get('risk_level', risk.get('level', '—'))).upper(),
                'out_conf': confidence if isinstance(confidence, (int, float)) else None,
                'out_gate': gate_text,
                'out_decision': str(fd.get('canonical_recommendation', fd.get('recommendation', '—')) or '—').upper(),
                'critical_flags': critical if isinstance(critical, int) else None,
                'active_flag_count': len(_active_flags),
                'conviction': conviction if isinstance(conviction, (int, float)) else None,
                'out_profit': _module_score('profitability'),
                'out_growth': _module_score('growth'),
                'out_valuation': _module_score('valuation'),
                'out_finhealth': _module_score('financial_health'),
                'out_momentum': _module_score('momentum'),
                'weight_regime_status': _wr_status,
                'industry_profile_status': _ip_status,
                'value_integrity_status': _vi_status,
                '_mode_a': d}

    def _comparison_trend_meta(self, sym):
        payloads = getattr(self, '_comparison_payloads', {}) or {}
        d = payloads.get(sym) if isinstance(payloads, dict) else None
        if not isinstance(d, dict):
            return {'trend_dir': '—', 'trend_delta': None, 'rank_traj': '—', 'trend_quality': '—'}
        agg = d.get('aggregate_trend') if isinstance(d.get('aggregate_trend'), dict) else {}
        rt = d.get('rank_trajectory') if isinstance(d.get('rank_trajectory'), dict) else {}
        direction = str(agg.get('direction') or '—').upper()
        delta = agg.get('delta_full')
        significance = d.get('trend_significance') if isinstance(d.get('trend_significance'), dict) else {}
        quality = str(significance.get('level') or agg.get('score_temporal_evidence_sufficiency') or '—').upper()
        if rt.get('status') == 'computed':
            rank_text = str(rt.get('pattern') or 'COMPUTED')
            if isinstance(rt.get('score'), (int, float)):
                rank_text += ' %.0f' % rt['score']
        else:
            rank_text = 'N/A'
        return {'trend_dir': direction,
                'trend_delta': delta if isinstance(delta, (int, float)) else None,
                'rank_traj': rank_text, 'trend_quality': quality}

    def _bt_compute_row_meta(self, sym):
        try:
            trend_data = getattr(self, '_comparison_trend_data', None) or []
            payloads = getattr(self, '_comparison_payloads', {}) or {}
            for s, periods in trend_data:
                if s == sym and isinstance(periods, list) and len(periods) >= 1:
                    # F-182 (2026-11-07): apply same window truncation as
                    # _build_trend_payload, so JSON and table agree.
                    _valid_r, _ = self._classify_and_sort_periods(periods)
                    _trend_periods = [dict(v['data']) for v in _valid_r[-_TREND_WINDOW_SIZE:]]
                    _fund_temporal = self._compute_fundamental_temporal_validity(_trend_periods)
                    a = _bt_analyze(_trend_periods, temporal_result=_fund_temporal)
                    bt = {'analysis': a, 'temporal_valid': _fund_temporal.get('valid')}
                    text, bg = self._bt_render_cell(bt)
                    return {
                        'business_trend_text': text,
                        'business_trend_bg': bg,
                        '_bt_result': bt,
                    }
        except Exception:
            pass
        return {
            'business_trend_text': '\u2014',
            'business_trend_bg': '#ffffff',
            '_bt_result': None,
        }

    def _bt_v32_compute_row_meta(self, sym):
        """Compute v3.2 trend for a symbol. Returns dict with display fields."""
        try:
            import business_trend_score_v3_2 as _v32
            trend_data = getattr(self, '_comparison_trend_data', None) or []
            for s, periods in trend_data:
                if s == sym and isinstance(periods, list) and len(periods) >= 1:
                    _valid_v32, _ = self._classify_and_sort_periods(periods)
                    _last5_v32 = [dict(v['data']) for v in _valid_v32[-_TREND_WINDOW_SIZE:]]
                    r = _v32.compute_business_trend(_last5_v32, symbol=sym)
                    text, bg = self._bt_v32_render_cell(r)
                    return {'v32_text': text, 'v32_bg': bg, '_v32_result': r}
        except Exception:
            pass
        return {'v32_text': '\u2014', 'v32_bg': '#ffffff', '_v32_result': None}

    @staticmethod
    def _bt_render_cell(bt_result):
        if not bt_result:
            return ("\u2014", "#ffffff")
        a = bt_result.get('analysis') or {}
        status = a.get('status')

        if status == 'temporal_invalid':
            return ("\u26a0 N/A", "#ecf0f1")
        if status == 'insufficient_history':
            n = a.get('n', 0)
            return ("\u2014 n={}".format(n), "#ecf0f1")
        if status == 'insufficient_coverage':
            ps = a.get('partial_score')
            if ps is not None:
                return ("~{:.1f}".format(ps), "#e8daef")
            return ("\u2014", "#ffffff")
        if status != 'computed':
            return ("\u2014", "#ffffff")

        score = a.get('score')
        direction = a.get('direction', '?')
        metric_cov = a.get('metric_coverage', 1.0) or 0

        arrow = {"improving": "\u25b2",
                 "weakening": "\u25bc",
                 "neutral": "\u25ba"}.get(direction, "?")
        text = "{:.1f} {}".format(score, arrow) if score is not None else arrow

        bg = {"improving": "#d5f5e3",
              "weakening": "#fadbd8",
              "neutral": "#fef9e7"}.get(direction, "#ffffff")
        if metric_cov < 0.50:
            bg = "#e8daef"
        return (text, bg)

    @staticmethod
    def _bt_v32_render_cell(v32_result):
        """Format v3.2 result as (text, bg) for table cell.

        app_F13 (2026-11-08): show 3-level coverage (R-25).
        - all equal: single percent (e.g. "92%")
        - differ: m/g/t triple (e.g. "92/75/50")
        - metric high but group/temporal low: warn-toned bg
        """
        if not v32_result:
            return ('\u2014', '#ffffff')
        status = v32_result.get('status')
        if status == 'temporal_invalid':
            return ('N/A (temporal)', '#ecf0f1')
        if status != 'computed':
            return ('\u2014', '#ffffff')
        score = v32_result.get('trend_score')
        if score is None:
            return ('\u2014', '#ffffff')

        cov_dict = v32_result.get('coverage') or {}
        if not isinstance(cov_dict, dict):
            cov_dict = {}
        m_cov = cov_dict.get('metric_coverage')
        g_cov = cov_dict.get('group_coverage')
        t_cov = cov_dict.get('temporal_coverage')
        try:
            m_cov = float(m_cov) if m_cov is not None else 0.0
        except (TypeError, ValueError):
            m_cov = 0.0
        try:
            g_cov = float(g_cov) if g_cov is not None else m_cov
        except (TypeError, ValueError):
            g_cov = m_cov
        try:
            t_cov = float(t_cov) if t_cov is not None else m_cov
        except (TypeError, ValueError):
            t_cov = m_cov

        mi = int(round(m_cov * 100))
        gi = int(round(g_cov * 100))
        ti = int(round(t_cov * 100))


        if score >= 60:
            arrow = '\u25b2'
            base_bg = '#d5f5e3'
        elif score >= 40:
            arrow = '\u25ba'
            base_bg = '#fef9e7'
        else:
            arrow = '\u25bc'
            base_bg = '#fadbd8'

        _gap_gt = (mi - gi) > 15 or (mi - ti) > 15 or gi < 60 or ti < 60
        if _gap_gt:
            bg = '#fdebd0'
        else:
            bg = base_bg

        text = '{:.0f} {}'.format(score, arrow)
        return (text, bg)

    def _show_business_trend_popup(self):
        """bt_05f: business trend popup — 8pt font, horizontal scroll, compact rows."""
        try:
            trend_data = getattr(self, '_comparison_trend_data', None) or []
        except Exception:
            trend_data = []

        if not trend_data:
            try:
                messagebox.showwarning(
                    fa("روند کسب‌وکار"),
                    fa("ابتدا یک پوشه در صفحهٔ مقایسه بارگذاری کنید."))
            except Exception:
                pass
            return

        payloads = getattr(self, '_comparison_payloads', {}) or {}
        results = []
        for sym, periods in trend_data:
            if not isinstance(periods, list) or len(periods) < 2:
                continue
            # Business/fundamental trend has its own period-integrity gate.
            # Index alpha trust is independent and must not suppress this view.
            try:
                valid_rows, _rejected = self._classify_and_sort_periods(periods)
                analysis_periods = [dict(v['data']) for v in valid_rows[-_TREND_WINDOW_SIZE:]]
            except Exception:
                analysis_periods = [p for p in periods if isinstance(p, dict)][-_TREND_WINDOW_SIZE:]
            fund_temporal = self._compute_fundamental_temporal_validity(analysis_periods)
            analysis = _bt_analyze(analysis_periods, temporal_result=fund_temporal)
            results.append({'symbol': sym, 'analysis': analysis,
                            'temporal_valid': fund_temporal.get('valid'),
                            'fundamental_temporal_integrity': fund_temporal})

        if not results:
            try:
                messagebox.showwarning(
                    fa("روند کسب‌وکار"),
                    fa("هیچ نمادی داده کافی برای تحلیل ندارد."))
            except Exception:
                pass
            return

        results.sort(key=lambda r: (
            r['analysis'].get('score') is None,
            -(r['analysis'].get('score') or 0)
        ))

        win = tk.Toplevel(self.root)
        win.title(fa("روند کسب‌وکار — {} نماد".format(len(results))))
        win.geometry("920x680")
        try:
            win.transient(self.root)
        except Exception:
            pass

        hdr = tk.Frame(win, bg="#16a085")
        hdr.pack(fill=tk.X)
        tk.Label(hdr,
                 text=fa("روند کسب‌وکار — مقایسهٔ چند دورهٔ ماهانه"),
                 font=("Tahoma", 10, "bold"), bg="#16a085",
                 fg="white", pady=8).pack()

        note = tk.Frame(win, bg="#fef3c7")
        note.pack(fill=tk.X)
        tk.Label(note,
                 text=fa("⚠ صرفاً تشخیصی — روی امتیاز نهایی، ستاره، توصیه و سطح ریسک اثری ندارد."),
                 font=("Tahoma", 7), bg="#fef3c7", fg="#7c2d12",
                 wraplength=880, pady=5).pack()

        FONT_HDR = ("Tahoma", 8, "bold")
        FONT_ROW = ("Tahoma", 8)
        PAD_HDR = 6
        PAD_ROW = 5

        col_defs = [
            ("#",       4),
            ("نماد",   12),
            ("امتیاز",  7),
            ("جهت",    14),
            ("رشد عملیاتی", 11),
            ("پوشش",    7),
            ("وضعیت",  12),
        ]

        outer = tk.Frame(win)
        outer.pack(fill=tk.BOTH, expand=True, padx=8, pady=6)

        canvas = tk.Canvas(outer, bg="white", highlightthickness=0)
        v_sb = tk.Scrollbar(outer, orient=tk.VERTICAL, command=canvas.yview)
        h_sb = tk.Scrollbar(outer, orient=tk.HORIZONTAL, command=canvas.xview)
        canvas.configure(yscrollcommand=v_sb.set, xscrollcommand=h_sb.set)

        outer.rowconfigure(0, weight=1)
        outer.columnconfigure(0, weight=1)
        canvas.grid(row=0, column=0, sticky="nsew")
        v_sb.grid(row=0, column=1, sticky="ns")
        h_sb.grid(row=1, column=0, sticky="ew")

        inner = tk.Frame(canvas, bg="white")
        canvas.create_window((0, 0), window=inner, anchor="nw")

        def _on_inner_configure(e=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_configure(e):
            try:
                canvas.itemconfig(1, width=max(e.width, inner.winfo_reqwidth()))
            except Exception:
                pass

        inner.bind("<Configure>", _on_inner_configure)
        canvas.bind("<Configure>", _on_canvas_configure)

        def _mw(e):
            try:
                if getattr(e, 'num', None) == 4:
                    canvas.yview_scroll(-2, "units")
                elif getattr(e, 'num', None) == 5:
                    canvas.yview_scroll(2, "units")
                elif getattr(e, 'delta', 0):
                    canvas.yview_scroll(-1 * (e.delta // 120), "units")
            except Exception:
                pass
        canvas.bind_all("<MouseWheel>", _mw)
        canvas.bind_all("<Button-4>", _mw)
        canvas.bind_all("<Button-5>", _mw)

        hdr_row = tk.Frame(inner, bg="#34495e")
        hdr_row.pack(fill=tk.X, pady=(0, 2))
        for name, width in col_defs:
            tk.Label(hdr_row, text=fa(name),
                     font=FONT_HDR,
                     bg="#34495e", fg="white",
                     width=width, anchor="center",
                     pady=PAD_HDR, padx=2).pack(side=tk.RIGHT, padx=1)

        bg_map = {
            "improving": "#d5f5e3",
            "neutral":   "#fef9e7",
            "weakening": "#fadbd8",
        }

        for i, r in enumerate(results, 1):
            a = r['analysis']
            sym = r['symbol']
            tv = r['temporal_valid']
            status = "⚠ تشخیصی" if tv is False else "✓ معتبر"

            if a.get('status') != 'computed':
                row_bg = "#ecf0f1"
                vals = [str(i), sym, "—", "—", "—", "—",
                        a.get('status', '?')]
                fg = "#7f8c8d"
            else:
                direction = a.get('direction', '?')
                row_bg = bg_map.get(direction, "#ffffff")
                arrow = {"improving": "▲", "weakening": "▼",
                         "neutral": "►"}.get(direction, "?")
                dir_str = "{} {}".format(arrow, direction)
                g4 = (a.get('groups') or {}).get('operational_growth', {})
                g4_str = ("{:.1f}".format(g4['score'])
                          if g4.get('status') == 'computed' else "—")
                vals = [
                    str(i), sym,
                    "{:.1f}".format(a['score']),
                    dir_str, g4_str,
                    "{:.0%}".format(a.get('coverage', 0)),
                    status
                ]
                fg = "#2c3e50"

            row = tk.Frame(inner, bg=row_bg, bd=1, relief="solid")
            row.pack(fill=tk.X, pady=2, padx=2)

            for (name, width), val in zip(col_defs, vals):
                tk.Label(row, text=fa(val),
                         font=FONT_ROW,
                         bg=row_bg, fg=fg,
                         width=width, anchor="center",
                         pady=PAD_ROW, padx=2).pack(side=tk.RIGHT, padx=1)

        legend = tk.Frame(win)
        legend.pack(fill=tk.X, padx=8, pady=(2, 2))
        tk.Label(legend,
                 text=fa("راهنما: ▲ بهتر  ► ثابت  ▼ بدتر  |  ⚠ = مقایسهٔ زمانی تأیید نشده  |  با موس/انگشت افقی بکشید"),
                 font=("Tahoma", 7), fg="#7f8c8d").pack()

        footer = tk.Frame(win)
        footer.pack(fill=tk.X, padx=8, pady=8)
        tk.Button(footer, text=fa("بستن"), command=win.destroy,
                  font=("Tahoma", 9, "bold"), bg="#e74c3c",
                  fg="white", width=12, pady=4).pack(side=tk.RIGHT)

        try:
            win.grab_set()
        except Exception:
            pass

    def _toast(self, message: str, kind: str = "success",
               duration_ms: int = 2200) -> None:
        """Q5: alias _toast → _show_toast for unified UX.

        In FISApp(AnalysisMixin, DisplayMixin, FISAppCore) MRO, this
        shadows FISAppCore._toast so all call sites get the prettier
        version (icon + color). FISAppCore._toast remains intact for
        backward compat when FISAppCore is used standalone.
        """
        return self._show_toast(message, kind=kind, duration_ms=duration_ms)

    def _show_toast(self, message: str, kind: str = "success",
                    duration_ms: int = 2200) -> None:
        """P6f-ENRICH + app80: نمایش toast شبیه اعلان موبایل.

        kind: success | info | warning | error
        """
        import logging as _log
        _logger = _log.getLogger(__name__)

        _colors = {
            "success": ("#27ae60", "✓"),
            "info":    ("#2980b9", "ℹ"),
            "warning": ("#e67e22", "⚠"),
            "error":   ("#c0392b", "✗"),
        }
        _bg, _icon = _colors.get(kind, _colors["success"])

        try:
            old = getattr(self, '_toast_window', None)
            if old is not None:
                try:
                    old.destroy()
                except Exception:
                    pass

            toast = tk.Toplevel(self.root)
            toast.overrideredirect(True)
            try:
                toast.attributes('-topmost', True)
            except Exception:
                pass
            try:
                toast.attributes('-alpha', 0.95)
            except Exception:
                pass

            frame = tk.Frame(toast, bg=_bg, bd=0, highlightthickness=0)
            frame.pack(fill=tk.BOTH, expand=True)

            tk.Label(
                frame,
                text=f"{_icon}  {message}",
                font=("Tahoma", 9, "bold"),
                bg=_bg, fg="white",
                padx=22, pady=12,
                justify="right",
            ).pack()

            toast.update_idletasks()
            try:
                root_x = self.root.winfo_rootx()
                root_y = self.root.winfo_rooty()
                root_w = self.root.winfo_width()
            except Exception:
                root_x, root_y, root_w = 100, 100, 400

            toast_w = toast.winfo_reqwidth()
            x = root_x + max(10, (root_w - toast_w) // 2)
            y = root_y + 90
            toast.geometry(f"+{x}+{y}")

            self._toast_window = toast

            def _destroy():
                try:
                    toast.destroy()
                except Exception:
                    pass
                if getattr(self, '_toast_window', None) is toast:
                    self._toast_window = None

            self.root.after(duration_ms, _destroy)
            _logger.info(f"P6f: toast shown: {message}")

        except Exception as e:
            _logger.error(f"P6f: toast failed: {e}", exc_info=True)

    def _show_comparison_status(self, message: str, kind: str = "success",
                                timeout_ms: int = 2500) -> None:
        """P6d-FIX + app88: نمایش پیام موقت در status label.

        kind: success | info | warning | error
        """
        label = getattr(self, 'comparison_status_label', None)
        if label is None:
            return
        _colors = {
            "success": "#27ae60",
            "info":    "#2980b9",
            "warning": "#e67e22",
            "error":   "#c0392b",
        }
        _fg = _colors.get(kind, _colors["success"])
        try:
            label.config(text=message, fg=_fg)
        except Exception:
            return

        def _revert():
            try:
                if label.cget("text") == message:
                    label.config(text="", fg="#ecf0f1")
            except Exception:
                pass
        try:
            self.root.after(timeout_ms, _revert)
        except Exception:
            pass

    # ══════════════════════════════════════════════════════════════════
    # app23: Trend JSON builder + copy helpers
    # ══════════════════════════════════════════════════════════════════

    # ══════════════════════════════════════════════════════════════════
    # app26: backfill helpers for missing score_trend / score_attribution
    # ══════════════════════════════════════════════════════════════════

    @staticmethod
    def _trend_extract_history_row(period: dict):
        """app26: extract a score_history-like row from a Mode+ period."""
        if not isinstance(period, dict):
            return None
        fd = period.get("final_decision") or {}
        fs = (period.get("final_score_canonical")
              or period.get("final_score")
              or fd.get("final_score_canonical")
              or fd.get("final_score"))
        if fs is None:
            hl = period.get("headline") or {}
            fs = hl.get("final_score")
        if fs is None:
            return None
        try:
            fs_f = float(fs)
        except (TypeError, ValueError):
            return None

        ms = period.get("module_scores") or {}

        def _mod(name):
            d = ms.get(name)
            if isinstance(d, dict):
                v = d.get("score")
                if isinstance(v, (int, float)):
                    return float(v)
            return None

        # app13: include per-module coverage to enable
        # coverage_affected detection in score_attribution.
        def _mod_cov(name):
            d = ms.get(name)
            if isinstance(d, dict):
                c = d.get("coverage")
                if isinstance(c, (int, float)) and not isinstance(c, bool):
                    return float(c)
            return None

        return {
            "final_score": fs_f,
            "profitability": _mod("profitability"),
            "growth": _mod("growth"),
            "valuation": _mod("valuation"),
            "financial_health": _mod("financial_health"),
            "momentum": _mod("momentum"),
            "coverage_profitability": _mod_cov("profitability"),
            "coverage_growth": _mod_cov("growth"),
            "coverage_valuation": _mod_cov("valuation"),
            "coverage_financial_health": _mod_cov("financial_health"),
            "coverage_momentum": _mod_cov("momentum"),
        }

    @staticmethod
    def _trend_is_present(obj, accept_first_period=False):
        """app26: is this field already computed by the source?"""
        if not isinstance(obj, dict):
            return False
        st = obj.get("status")
        if st == "computed":
            return True
        if accept_first_period and st == "first_period":
            return True
        return False

    def _trend_backfill_periods(self, periods):
        """app8: backfill score_attribution only (score_trend subsystem removed)."""
        try:
            from score_attribution import ScoreAttributionCalculator
        except Exception as exc:
            logger.warning("app8: ScoreAttributionCalculator not importable: %s", exc)
            return False

        # app62: canonical weights hash for provenance
        try:
            from utils import make_weight_regime_hash
        except ImportError:
            def make_weight_regime_hash(_weights):
                return "unavailable"

        rows = [self._trend_extract_history_row(p) for p in periods]
        any_backfilled = False

        for i, p in enumerate(periods):
            if not isinstance(p, dict):
                continue

            if not self._trend_is_present(p.get("score_attribution"), accept_first_period=True):
                # app62: extract effective weights + provenance
                _weights, _weights_source = self._extract_weights_from_period(p)
                _previous_weights, _previous_weights_source = (
                    self._extract_weights_from_period(periods[i - 1]) if i > 0 else (None, "first_period")
                )
                try:
                    if i == 0 or rows[i] is None:
                        target_row = rows[i] if rows[i] is not None else {}
                        prev_row = None
                        curr_row = target_row
                    else:
                        prev_row = rows[i - 1]
                        curr_row = rows[i]

                    # app62: prefer weights-aware compute; fall back gracefully
                    if _weights is not None:
                        try:
                            a = ScoreAttributionCalculator.compute(
                                prev_row, curr_row, weights=_weights,
                                previous_weights=_previous_weights
                            )
                        except TypeError as _te:
                            logger.debug(
                                "app62: compute with weights raised TypeError "
                                "(%s); falling back", _te,
                            )
                            a = ScoreAttributionCalculator.compute(
                                prev_row, curr_row
                            )
                    else:
                        a = ScoreAttributionCalculator.compute(
                            prev_row, curr_row
                        )

                    if isinstance(a, dict):
                        a["_source"] = "app8_backfill_from_periods"
                        # app62: provenance
                        a["weights_source_detail"] = _weights_source
                        a["previous_weights_source_detail"] = _previous_weights_source
                        a["weights_hash"] = (
                            make_weight_regime_hash(_weights)
                            if _weights is not None else "unavailable"
                        )
                        a["previous_weights_hash"] = (
                            make_weight_regime_hash(_previous_weights)
                            if _previous_weights is not None else "unavailable"
                        )
                        p["score_attribution"] = a
                        any_backfilled = True
                except Exception as exc:
                    logger.debug("app8: attribution compute failed at %d: %s", i, exc)

        return any_backfilled

    @staticmethod
    def _extract_weights_from_period(period):
        """
        app62: extract effective weights + provenance from a Mode+ period.

        Returns (weights_dict_or_None, source_str).

        weights_dict is None when the period lacks industry_resolution,
        the weights dict is missing, has wrong keys, non-numeric values,
        or a sum != 1.0 (within 1e-4). The source_str explains why.
        """
        _ir = period.get("industry_resolution") if isinstance(period, dict) else None
        if not isinstance(_ir, dict):
            return None, "unavailable"

        _w = _ir.get("weights")
        if not isinstance(_w, dict) or not _w:
            return None, "unavailable"

        _required = {"profitability", "growth", "valuation",
                     "financial_health", "momentum"}
        if set(_w.keys()) != _required:
            logger.debug(
                "app62: weights keys mismatch: %s", sorted(_w.keys()),
            )
            return None, "invalid_keys"

        import math as _math_weights
        try:
            _norm = {k: float(v) for k, v in _w.items()}
        except (TypeError, ValueError):
            return None, "non_numeric"
        if any(not _math_weights.isfinite(v) or v < 0 for v in _norm.values()):
            return None, "non_finite_or_negative"

        _total = sum(_norm.values())
        if abs(_total - 1.0) > 1e-4:
            logger.debug(
                "app62: weights sum=%.6f not ~1.0; ignoring", _total,
            )
            return None, "sum_mismatch"

        _src = _ir.get("source")
        if isinstance(_src, str) and _src:
            _source_label = f"industry_resolution.{_src}"
        else:
            _source_label = "industry_resolution.weights"
        return _norm, _source_label

    @staticmethod
    def _compute_aggregate_trend(clean_periods):
        """app28: aggregate_trend from periods array."""
        scores = []
        periods_with_score = []
        for p in clean_periods:
            fs = p.get("final_score_canonical")
            if fs is None:
                fs = p.get("final_score")
            if fs is None:
                _hl = p.get("headline")
                if isinstance(_hl, dict):
                    fs = _hl.get("final_score")
            if fs is None:
                _dec = p.get("decision")
                if isinstance(_dec, dict):
                    fs = _dec.get("final_score")
            if fs is None:
                _ss = p.get("score_summary")
                if isinstance(_ss, dict):
                    fs = _ss.get("final_score")
            try:
                fs_f = float(fs)
                if fs_f == fs_f:
                    scores.append(fs_f)
                    periods_with_score.append(p.get("period", ""))
            except (TypeError, ValueError):
                continue

        if len(scores) < 2:
            return {
                "first_period": periods_with_score[0] if periods_with_score else None,
                "last_period": periods_with_score[-1] if periods_with_score else None,
                "first_score": scores[0] if scores else None,
                "last_score": scores[-1] if scores else None,
                "delta_full": None,
                "direction": "unknown",
                "n_obs": len(scores),
                "volatility": None,
                "range": None,
            }

        first = scores[0]
        last = scores[-1]
        delta_full = last - first

        if delta_full > 1.0:
            direction = "up"
        elif delta_full < -1.0:
            direction = "down"
        else:
            direction = "stable"

        deltas = [scores[i + 1] - scores[i] for i in range(len(scores) - 1)]
        if len(deltas) >= 2:
            mean_d = sum(deltas) / len(deltas)
            var = sum((d - mean_d) ** 2 for d in deltas) / len(deltas)
            volatility = round(var ** 0.5, 4)
        else:
            volatility = None

        return {
            "first_period": periods_with_score[0],
            "last_period": periods_with_score[-1],
            "first_score": round(first, 4),
            "last_score": round(last, 4),
            "delta_full": round(delta_full, 4),
            "direction": direction,
            "n_obs": len(scores),
            "volatility": volatility,
            "range": round(max(scores) - min(scores), 4),
        }

    @staticmethod
    def _compute_dominant_drivers_over_time(clean_periods):
        """Aggregate eligible module attribution with explicit time coverage."""
        totals = {}
        eligible_periods = []
        for p in clean_periods:
            period_name = p.get("period", "")
            sa = p.get("score_attribution")
            if not isinstance(sa, dict) or sa.get("status") != "computed":
                continue
            # PR-1 (F-116, 2026-10-21): skip periods with unreliable attribution.
            # attribution_quality in {invalid, low} means per-module decomposition
            # is not trustworthy; declaring dominant_driver would be unsupported.
            if sa.get("attribution_quality") not in ("high", "medium"):
                continue
            if period_name and period_name not in eligible_periods:
                eligible_periods.append(period_name)
            per_mod = sa.get("per_module") or {}
            if not isinstance(per_mod, dict):
                continue
            for mod, data in per_mod.items():
                if not isinstance(data, dict):
                    continue
                contrib = data.get("contribution")
                try:
                    c = float(contrib) if contrib is not None else None
                except (TypeError, ValueError):
                    c = None
                if c is None:
                    continue
                entry = totals.setdefault(mod, {
                    "total_positive": 0.0,
                    "total_negative": 0.0,
                    # app12: explicit semantics. Legacy names kept
                    # for backward compat; new names are canonical.
                    "periods_as_driver": [],
                    "periods_as_drag": [],
                    "periods_as_primary_driver": [],
                    "periods_as_primary_drag": [],
                })
                if c >= 0:
                    entry["total_positive"] += c
                else:
                    entry["total_negative"] += c

            drv = sa.get("dominant_driver")
            drag = sa.get("dominant_drag")
            # P2-14: periods_as_driver and periods_as_primary_driver were
            # always identical. Keep BOTH for backward compat but note
            # that the canonical field is periods_as_primary_driver.
            if drv and drv in totals:
                totals[drv]["periods_as_driver"].append(period_name)
                totals[drv]["periods_as_primary_driver"].append(period_name)
            if drag and drag in totals:
                totals[drag]["periods_as_drag"].append(period_name)
                totals[drag]["periods_as_primary_drag"].append(period_name)

        for mod, e in totals.items():
            e["total_positive"] = round(e["total_positive"], 4)
            e["total_negative"] = round(e["total_negative"], 4)
            e["total_net"] = round(e["total_positive"] + e["total_negative"], 4)
        # app12: explicit semantics for AI consumers.
        totals["_semantics_note"] = (
            "P2-14: 'periods_as_primary_driver' = periods where THIS "
            "module was the SINGLE dominant contributor (largest "
            "positive delta in score_attribution). It is NOT the set "
            "of periods where this module's score increased. A module "
            "may increase in a period without being the primary driver. "
            "The legacy fields 'periods_as_driver'/'periods_as_drag' "
            "are EXACT DUPLICATES (always same list). Consumers should "
            "prefer 'periods_as_primary_driver' / 'periods_as_primary_drag'."
        )
        # appN7 (Trend-Audit-01): explicit status when no period passed
        # the attribution_quality filter (F-116). Previously silent empty.
        eligible_count = len(eligible_periods)
        totals["_eligible_periods"] = eligible_periods
        totals["_eligible_period_count"] = eligible_count
        totals["_total_window_period_count"] = len(clean_periods or [])
        totals["_coverage"] = round(eligible_count / len(clean_periods), 4) if clean_periods else 0.0
        _has_data = any(not k.startswith("_") for k in totals)
        if not _has_data or eligible_count == 0:
            totals["_status"] = "no_eligible_periods"
            totals["_reason"] = "no_high_or_medium_attribution_periods_in_primary_window"
        elif eligible_count == 1:
            totals["_status"] = "single_period_only"
            totals["_reason"] = "one_eligible_period; not_a_multi_period_dominant_driver_trend"
        else:
            totals["_status"] = "computed"
            totals["_reason"] = None
        return totals

    def _render_trend_summary_text(self, payload):
        """Patch 04: generate human-readable summary from canonical trend payload."""
        lines = []
        sym = payload.get("symbol", "?")
        lines.append(f"═══ {sym} — Trend Summary ═══")

        meta = payload.get("metadata") or {}
        contract = meta.get("contract_id", "—")
        status = meta.get("status", "—")
        su = meta.get("session_uniform")
        su_s = "uniform" if su is True else ("mixed" if su is False else "—")
        lines.append(f"contract: {contract} | status: {status} | session: {su_s}")

        # bt_16: explain difference between trajectory and business_trend
        _bt = payload.get("business_performance_trend") or {}
        _tj = payload.get("rank_trajectory") or {}
        if _bt or _tj:
            lines.append("")
            lines.append("─── روند (تفکیک دو مفهوم) ───")
            if _tj:
                _tj_score = _tj.get("score")
                _tj_pat = _tj.get("pattern") or "—"
                lines.append(
                    "  مسیر رتبه (نسبی): "
                    "رتبهٔ سهم در برابر همتاها | "
                    "الگو: " + str(_tj_pat) +
                    (" | امتیاز: " + str(_tj_score) if _tj_score is not None else "")
                )
            if _bt:
                _bt_status = _bt.get("status", "?")
                _bt_score = _bt.get("score")
                _bt_dir = _bt.get("direction", "?")
                if _bt_status == "computed" and _bt_score is not None:
                    _bt_arrow = {"improving": "▲",
                                 "weakening": "▼",
                                 "neutral": "►"}.get(_bt_dir, "?")
                    lines.append(
                        "  روند (مطلق): "
                        "شاخص‌های بنیادی خودِ سهم | "
                        "امتیاز: {:.1f} {}".format(_bt_score, _bt_arrow)
                    )
                elif _bt_status == "temporal_invalid":
                    lines.append(
                        "  روند (مطلق): ⚠ نامعتبر — مقایسهٔ زمانی تأیید نشده"
                    )
                else:
                    lines.append(
                        "  روند (مطلق): " + str(_bt_status)
                    )
            lines.append(
                "  توجه: هیچ‌کدام روی final_score اثر ندارند (تشخیصی)."
            )

        # PATCH-APP7: vs_index in human summary
        _vs = payload.get("vs_index")
        if isinstance(_vs, dict) and _vs.get("available"):
            _a1 = _vs.get("alpha_1m") or "n/a"
            _a3 = _vs.get("alpha_3m") or "n/a"
            _a5 = _vs.get("alpha_5m") or "n/a"
            _src = _vs.get("source") or "?"
            lines.append(
                "vs_index: alpha_1m=" + str(_a1)
                + " | alpha_3m=" + str(_a3)
                + " | alpha_5m=" + str(_a5)
                + " | source=" + str(_src)
            )
            # PATCH-APP16: full alignment with JSON vs_index block
            _sm = _vs.get("source_meta") or {}
            if isinstance(_sm, dict):
                _ga = _sm.get("generated_at")
                if _ga:
                    lines.append("  source_generated_at: " + str(_ga))
            _actual_wd = (_vs.get("window_metadata")
                          or _vs.get("window_definitions_per_symbol"))
            _nominal_wd = False
            if not isinstance(_actual_wd, dict) or not _actual_wd:
                _actual_wd = (_sm.get("window_definitions")
                              if isinstance(_sm, dict) else None)
                _nominal_wd = bool(isinstance(_sm, dict) and _sm.get("windows_nominal_for_5_period_only"))
            if isinstance(_actual_wd, dict) and _actual_wd:
                _wd_parts = []
                for _wk in ("1m", "3m", "5m"):
                    _we = _actual_wd.get(_wk)
                    if isinstance(_we, dict):
                        _frm = _we.get("from_period", _we.get("from", "?"))
                        _to = _we.get("to_period", _we.get("to", "?"))
                        _br = _we.get("benchmark_return_window", _we.get("benchmark_return"))
                        if _frm != "?" or _to != "?":
                            _wd_parts.append(_wk + "=" + str(_frm) + "->" + str(_to)
                                             + (" (bench=" + str(_br) + ")" if _br is not None else ""))
                if _wd_parts:
                    lines.append("  window_definitions" + ("_nominal" if _nominal_wd else "_per_symbol")
                                 + ": " + " | ".join(_wd_parts))
            if _vs.get("warning"):
                lines.append("  warning: " + str(_vs.get("warning")))
            _reason = _vs.get("reason")
            if _reason and _reason != "computed":
                lines.append("  reason: " + str(_reason))
            if _vs.get("note"):
                lines.append("  note: " + str(_vs.get("note")))

        # O-81 (app40): surface temporal integrity warning
        _ti = payload.get("temporal_integrity")
        if isinstance(_ti, dict):
            _tv = _ti.get("temporal_comparison_valid")
            if _tv is False:
                _ti_reason = str(_ti.get("reason", ""))[:100]
                lines.append("temporal_integrity: INVALID - " + _ti_reason)
            elif _tv is True:
                lines.append("temporal_integrity: verified")

        agg = payload.get("aggregate_trend") or {}
        if isinstance(agg, dict) and agg:
            fs = agg.get("first_score")
            ls = agg.get("last_score")
            if not (isinstance(fs, (int, float)) and isinstance(ls, (int, float))):
                _n = agg.get("n_obs")
                _n_s = f"{_n}" if isinstance(_n, (int, float)) else "?"
                lines.append(f"─── خلاصه روند: داده کافی نیست (n_obs={_n_s})")
            else:
                fp = agg.get("first_period") or "—"
                lp = agg.get("last_period") or "—"
                df = agg.get("delta_full")
                dr = agg.get("direction", "—")
                vv = agg.get("volatility")
                rg = agg.get("range")
                fs_s = f"{fs:.2f}"
                ls_s = f"{ls:.2f}"
                df_s = f"{df:+.2f}" if isinstance(df, (int, float)) else "—"
                vv_s = f"{vv:.2f}" if isinstance(vv, (int, float)) else "—"
                rg_s = f"{rg:.2f}" if isinstance(rg, (int, float)) else "—"
                _dir_note = ""
                _dir_asserted = agg.get("direction_asserted", True)
                if _dir_asserted is False:
                    _dir_note = " — جهت‌گیری رد شده است (اعتبار زمانی نامعتبر)"
                elif _dir_asserted is None:
                    _dir_note = " — جهت‌گیری نامشخص است (اعتبار زمانی تأیید نشده)"
                lines.append(
                    f"─── خلاصه روند: {fp} → {lp} | {fs_s} → {ls_s} | "
                    f"Δ={df_s} ({dr}){_dir_note} | نوسان={vv_s} | دامنه={rg_s}"
                )

        dd = payload.get("dominant_drivers_over_time") or {}
        if isinstance(dd, dict) and dd:
            lines.append("─── محرک‌های کلان در زمان ───")
            for mod_name, mod_data in dd.items():
                if not isinstance(mod_data, dict):
                    continue
                net = mod_data.get("total_net")
                drv = mod_data.get("periods_as_driver") or []
                drag = mod_data.get("periods_as_drag") or []
                net_s = f"{net:+.2f}" if isinstance(net, (int, float)) else "—"
                tags = []
                if drv:
                    tags.append("محرک: " + ",".join(str(x) for x in drv))
                if drag:
                    tags.append("بازدارنده: " + ",".join(str(x) for x in drag))
                tag_s = " | ".join(tags) if tags else "بدون الگو"
                lines.append(f"  {mod_name}: net={net_s} [{tag_s}]")

        drift = meta.get("config_drift") or {}
        if isinstance(drift, dict) and drift.get("drift_detected"):
            fdp = drift.get("first_drift_period", "—")
            lines.append(f"⚠️ config drift — اولین دورهٔ انحراف: {fdp}")

        lines.append("")

        periods = payload.get("periods") or []
        for p in periods:
            if not isinstance(p, dict):
                continue
            pname = p.get("period", "?")
            head = p.get("headline") or {}
            fs = head.get("final_score")
            fs_s = f"{fs:.2f}" if isinstance(fs, (int, float)) else "—"
            stars = head.get("stars", "?")
            rec = head.get("recommendation", "—")
            gate = head.get("confidence_gate", "—")
            lines.append(
                f"═══ {pname} ═══ امتیاز: {fs_s} | ستاره: {stars} | "
                f"توصیه: {rec} | Gate: {gate}"
            )

        return "\n".join(lines)

    # ═══════════════════════════════════════════════════════════════
    # app201: Canonical Direction Map + Pairwise Diagnostic
    # ═══════════════════════════════════════════════════════════════
    def _build_direction_map(self):
        """app201: Canonical direction map from metric_registry.

        Pure projection. No hardcoded semantics in GUI.
        """
        try:
            from metric_registry import METRIC_REGISTRY
            return {f: dict(m) for f, m in METRIC_REGISTRY.items()}
        except ImportError as e:
            logger.warning("app201: metric_registry not available: %s", e)
            return {}

    def _build_pairwise_deltas(self, clean_periods, direction_map):
        """app201: pairwise diagnostic deltas between adjacent periods.

        DIAGNOSTIC ONLY. Does NOT compute score attribution.

        Boundary contract:
            metric_delta   ≠ score_delta
            metric_changed ≠ metric_caused_score_change

        For score attribution see score_attribution / decision_attribution.
        """
        import math as _m

        NUMERIC_TOL = 1e-6

        def _get_field_value(period, field):
            km = period.get("key_metrics", {}) if isinstance(period, dict) else {}
            return km.get(field)

        def _is_numeric(v):
            return isinstance(v, (int, float)) and not isinstance(v, bool)

        def _interpret(delta, direction):
            if abs(delta) <= NUMERIC_TOL:
                return "unchanged", "neutral"
            if direction == "higher_better":
                return ("improved", "positive") if delta > 0 else ("weakened", "negative")
            if direction == "lower_better":
                return ("improved", "positive") if delta < 0 else ("weakened", "negative")
            if direction == "contextual":
                return "changed", "neutral"
            return "changed", "neutral"

        # Precompute per-field std_dev across all periods (for materiality)
        field_std = {}
        for field in direction_map.keys():
            vals = [float(_get_field_value(p, field))
                    for p in clean_periods
                    if _is_numeric(_get_field_value(p, field))]
            if len(vals) >= 2:
                mean = sum(vals) / len(vals)
                var = sum((x - mean) ** 2 for x in vals) / len(vals)
                field_std[field] = _m.sqrt(var)
            else:
                field_std[field] = 0.0

        result = []
        for i in range(len(clean_periods) - 1):
            prev = clean_periods[i]
            curr = clean_periods[i + 1]

            prev_score = prev.get("final_score", 0.0) if isinstance(prev, dict) else 0.0
            curr_score = curr.get("final_score", 0.0) if isinstance(curr, dict) else 0.0
            prev_hash = ((prev.get("metadata") or {}).get("config_hash")
                         if isinstance(prev, dict) else None)
            curr_hash = ((curr.get("metadata") or {}).get("config_hash")
                         if isinstance(curr, dict) else None)

            parameters = []
            improved = weakened = unchanged = not_assessable = 0
            material_improved = material_weakened = 0
            minor_improved = minor_weakened = 0

            for field, meta in direction_map.items():
                direction = meta.get("direction", "unknown") if isinstance(meta, dict) else str(meta)
                from_val = _get_field_value(prev, field)
                to_val = _get_field_value(curr, field)

                from_num = _is_numeric(from_val)
                to_num = _is_numeric(to_val)

                if from_num and to_num:
                    delta = round(float(to_val) - float(from_val), 4)
                    status = "present_to_present"
                    interp, for_stock = _interpret(delta, direction)

                    if interp == "improved":
                        improved += 1
                    elif interp == "weakened":
                        weakened += 1
                    else:
                        unchanged += 1

                    sigma = field_std.get(field, 0.0)
                    if abs(delta) <= NUMERIC_TOL:
                        materiality = "unchanged"
                    elif sigma > 0 and abs(delta) >= 2 * sigma:
                        materiality = "material"
                        if interp == "improved":
                            material_improved += 1
                        elif interp == "weakened":
                            material_weakened += 1
                    else:
                        materiality = "minor"
                        if interp == "improved":
                            minor_improved += 1
                        elif interp == "weakened":
                            minor_weakened += 1
                else:
                    delta = None
                    if from_val is None and to_val is None:
                        status = "missing_both"
                    elif not from_num and not to_num:
                        status = "non_numeric"
                    elif from_val is None:
                        status = "missing_from"
                    elif to_val is None:
                        status = "missing_to"
                    else:
                        status = "non_numeric"
                    interp, for_stock = "not_assessable", "unknown"
                    materiality = "not_assessable"
                    not_assessable += 1

                parameters.append({
                    "field": field,
                    "from_value": from_val if (from_num or from_val is None) else str(from_val),
                    "to_value": to_val if (to_num or to_val is None) else str(to_val),
                    "delta": delta,
                    "direction": direction,
                    "interpretation": interp,
                    "for_stock": for_stock,
                    "status": status,
                    "materiality": materiality,
                })

            net_direction = improved - weakened
            if material_improved >= 5 and material_weakened == 0:
                d_summary = "strong_positive_directional"
            elif net_direction >= 5 or material_improved > material_weakened:
                d_summary = "positive_directional"
            elif material_weakened >= 5 and material_improved == 0:
                d_summary = "strong_negative_directional"
            elif net_direction <= -5 or material_weakened > material_improved:
                d_summary = "negative_directional"
            else:
                d_summary = "mixed_directional"

            config_compatible = (prev_hash == curr_hash)
            comparability = {
                "from_config_hash": prev_hash,
                "to_config_hash": curr_hash,
                "config_compatible": config_compatible,
                "level": "unrestricted" if config_compatible else "restricted",
                "restriction_reason": None if config_compatible else "config_drift",
            }

            p_present = sum(1 for p in parameters if p["status"] == "present_to_present")
            p_missing = sum(1 for p in parameters
                            if p["status"] in ("missing_from", "missing_to", "missing_both"))
            p_non_num = sum(1 for p in parameters if p["status"] == "non_numeric")

            _score_delta = round(curr_score - prev_score, 2)
            _score_jump_audit = None
            if abs(_score_delta) >= 8.0:
                _pipeline_keys = (
                    'raw_evidence_score', 'after_policy', 'after_interaction',
                    'after_flags', 'after_missing', 'after_risk',
                    'after_growth_recovery', 'after_opportunity_booster',
                    'after_constraint', 'after_finalize', 'after_canonical_gate',
                )
                _prev_pipe = prev.get('score_pipeline') if isinstance(prev.get('score_pipeline'), dict) else {}
                _curr_pipe = curr.get('score_pipeline') if isinstance(curr.get('score_pipeline'), dict) else {}
                _checkpoint_deltas = {}
                for _key in _pipeline_keys:
                    _pv, _cv = _prev_pipe.get(_key), _curr_pipe.get(_key)
                    if (isinstance(_pv, (int, float)) and not isinstance(_pv, bool)
                            and isinstance(_cv, (int, float)) and not isinstance(_cv, bool)):
                        _checkpoint_deltas[_key] = round(float(_cv) - float(_pv), 4)
                _effect_changes = {}
                _previous_key = _pipeline_keys[0]
                for _key in _pipeline_keys[1:]:
                    _p0, _p1 = _prev_pipe.get(_previous_key), _prev_pipe.get(_key)
                    _c0, _c1 = _curr_pipe.get(_previous_key), _curr_pipe.get(_key)
                    if all(isinstance(_v, (int, float)) and not isinstance(_v, bool)
                           for _v in (_p0, _p1, _c0, _c1)):
                        _effect_changes[_key] = round(
                            (float(_c1) - float(_c0)) - (float(_p1) - float(_p0)), 4
                        )
                    _previous_key = _key
                _final_checkpoint = _checkpoint_deltas.get('after_canonical_gate')
                _score_jump_audit = {
                    'status': 'RECONCILED' if _final_checkpoint is not None and abs(_final_checkpoint - _score_delta) <= 0.02 else 'PARTIAL_EVIDENCE',
                    'trigger': 'abs_score_delta_gte_8',
                    'display_threshold_points': 8.0,
                    'score_delta': _score_delta,
                    'checkpoint_deltas': _checkpoint_deltas,
                    'incremental_effect_changes': _effect_changes,
                    'reconstruction_difference': (round(_final_checkpoint - _score_delta, 4) if _final_checkpoint is not None else None),
                    'interpretation': 'Cross-period descriptive waterfall; it does not establish causal attribution.',
                }

            result.append({
                "transition": "{}→{}".format(prev.get("period", "?"),
                                                  curr.get("period", "?")),
                "score_change": {
                    "from": prev_score,
                    "to": curr_score,
                    "delta": round(curr_score - prev_score, 2),
                    "direction": ("up" if curr_score > prev_score
                                  else ("down" if curr_score < prev_score else "flat")),
                },
                "metric_change_summary": {
                    "present_to_present": p_present,
                    "missing_any": p_missing,
                    "non_numeric": p_non_num,
                    "improved": improved,
                    "weakened": weakened,
                    "unchanged": unchanged,
                    "not_assessable": not_assessable,
                    "net_direction": net_direction,
                    "material_improved": material_improved,
                    "material_weakened": material_weakened,
                    "minor_improved": minor_improved,
                    "minor_weakened": minor_weakened,
                },
                "directional_summary": d_summary,  # P2-11: legacy name
                "metric_direction_summary": d_summary,  # P2-11: canonical name
                "score_direction_summary": (
                    "up" if (curr_score - prev_score) > 1.0
                    else "down" if (curr_score - prev_score) < -1.0
                    else "flat"
                ),  # material score movement; +/-1.0 is display threshold
                "score_direction_exact": (
                    "up" if (curr_score - prev_score) > 0
                    else "down" if (curr_score - prev_score) < 0
                    else "flat"
                ),
                "metric_direction_basis": "unweighted_material_metric_count",
                "score_direction_basis": "final_score_delta",
                # app6: explicit scope. directional_summary is derived from
                # MATERIAL metric changes, NOT from score direction. A
                # transition with positive score_change.delta may still be
                # "negative_directional" if more material metrics weakened.
                "directional_summary_scope": "material_metric_changes",
                "directional_summary_note": (
                    "directional_summary != score_change.direction. "
                    "The former is based on material metric changes "
                    "(material_improved vs material_weakened); the latter "
                    "is the raw delta of final_score. They can disagree."
                ),
                "comparability": comparability,
                "interpretation_note": (
                    "این گزارش هم‌زمانی "
                    "تغییرات metric با تغییر score "
                    "را نشان می‌دهد، "
                    "نه علت‌ومعلولی. "
                    "برای attribution واقعی به "
                    "score_attribution و decision_attribution مراجعه شود."
                ),
                **({"score_jump_audit": _score_jump_audit} if _score_jump_audit is not None else {}),
                "parameters": parameters,
            })

        return result

    # ═══════════════════════════════════════════════════════════════
    def _build_analysis_windows(self, symbol, clean_periods):
        """Stage D.2 (app42): build analysis_windows."""
        try:
            from trend_engine import compute_from_series
        except Exception as _imp_e:
            logger.warning("app42: trend_engine import failed: %s", _imp_e)
            return {"primary": {"status": "engine_unavailable"},
                    "extended": {"status": "engine_unavailable"}}

        class _Adapter:
            __slots__ = ("period_key", "final_score", "module_scores")
            def __init__(self, p):
                self.period_key = p.get("period") or ""
                fs = p.get("final_score_canonical")
                if fs is None: fs = p.get("final_score")
                if fs is None:
                    hl = p.get("headline")
                    if isinstance(hl, dict): fs = hl.get("final_score")
                # TAI-03 (2026-11-07): preserve None/NaN as None.
                # Prior code coerced None -> 0.0, which fed fake
                # values into trend_engine slope. Now only real
                # numeric values enter; missing stays missing.
                if fs is None or (isinstance(fs, str) and not fs.strip()):
                    self.final_score = None
                else:
                    try:
                        _f = float(fs)
                        self.final_score = _f if math.isfinite(_f) else None
                    except (TypeError, ValueError):
                        self.final_score = None
                ms = p.get("module_scores")
                self.module_scores = ms if isinstance(ms, dict) else {}

        adapted = [_Adapter(p) for p in clean_periods if isinstance(p, dict)]

        def _summarize(out):
            # appN8 (Trend-Audit-02): cap period_coverage at 1.0.
            # trend_engine returns n_obs/window_size without cap; for
            # 6 periods with 5-window, raw ratio is 1.2 which is
            # semantically impossible. Cap here. Keep raw value under
            # period_coverage_raw for audit.
            _pc_raw = out.period_coverage
            if (isinstance(_pc_raw, (int, float))
                    and not isinstance(_pc_raw, bool)
                    and _pc_raw > 1.0):
                _pc_capped = 1.0
            else:
                _pc_capped = _pc_raw
            return {
                "window_size": out.window_size, "status": out.status,
                "n_obs": out.n_obs, "n_changes": out.n_changes,
                "gap_count": out.gap_count,
                "missing_periods": list(out.missing_periods),
                "period_coverage": _pc_capped,
                "period_coverage_raw": _pc_raw,
                "period_keys": list(out.period_keys),
                "score_slope": out.score_slope,
                "score_delta_total": out.score_delta_total,
                "acceleration": out.acceleration,
                "consistency_score": out.consistency_score,
                "continuity_score": out.continuity_score,
                "error": out.error,
            }

        primary_out = compute_from_series(adapted, symbol, 5)
        # P1-2: extended (8) requires full window
        extended_out = compute_from_series(
            adapted, symbol, 8, require_full_window=True)

        return {
            "primary": _summarize(primary_out),
            "extended": _summarize(extended_out),
            "primary_semantics": "BASELINE_ASSUMPTION (5-snapshot window)",
            "extended_semantics": ("SUPPLEMENTARY (8-snapshot window); "
                "extended.status='insufficient_data' when n_obs<8. "
                "NOTE: FIS v54 stores at most 6 periods; the extended "
                "window (8) is structurally unreachable in the current "
                "deployment. Field is reserved for future expansion. "
                "does NOT affect final_score or recommendation"),
        }

    def _build_trend_payload(self, symbol, mode_plus_periods, source="unknown"):
        """app23 + app26 + app49: canonical Trend JSON payload.

        app49: sorts periods by metadata.analysis_date when available.
        Falls back to incoming order if any period lacks the date.
        """
        # TAI-01/02 (2026-11-07): strict classify/sort by Mnn ordinal.
        # Replaces app49 (analysis_date sort). History preserved in periods[].
        _valid_periods, _rejected_periods = self._classify_and_sort_periods(
            mode_plus_periods
        )
        _trend_window_labels = [
            v['period'] for v in _valid_periods[-_TREND_WINDOW_SIZE:]
        ]
        if _rejected_periods:
            logger.warning(
                "TAI-01: %d rejected period(s) for %s: %s",
                len(_rejected_periods), symbol,
                [(r.get('period'), r.get('reason')) for r in _rejected_periods[:5]],
            )

        period_order = [v['period'] for v in _valid_periods]
        clean_periods = []          # full history (periods[] field)
        for _v in _valid_periods:
            c = dict(_v['data'])
            c.pop("reconstruction_audit", None)
            c.pop("final_score_path", None)
            c.pop("selection", None)
            clean_periods.append(c)

        # The primary trend window is a view over the canonical cleaned rows.
        # Keep shared row objects so attribution backfill is visible to every
        # downstream consumer (aggregate trend, dominant drivers, and JSON).
        trend_clean_periods = clean_periods[-_TREND_WINDOW_SIZE:]

        backfilled = False
        try:
            # Backfill only the active last-five window; never use older history
            # to manufacture current trend evidence.
            backfilled = self._trend_backfill_periods(trend_clean_periods)
        except Exception as exc:
            logger.warning("app8: backfill failed: %s", exc)

        config_hash = None
        version = None
        if clean_periods:
            _m0 = clean_periods[0].get("metadata") or {}
            config_hash = _m0.get("config_hash")
            version = _m0.get("version")

        try:
            aggregate_trend = self._compute_aggregate_trend(trend_clean_periods)
        except Exception as _e:
            logger.warning("app28: aggregate_trend failed: %s", _e)
            aggregate_trend = None
        try:
            dominant_drivers = self._compute_dominant_drivers_over_time(trend_clean_periods)
        except Exception as _e:
            logger.warning("app28: dominant_drivers failed: %s", _e)
            dominant_drivers = None

        _session_ids_seen: list = []
        for _p in clean_periods:
            _pm = _p.get("metadata") or {}
            _sid = _pm.get("session_id")
            if _sid and _sid not in _session_ids_seen:
                _session_ids_seen.append(_sid)

        _analysis_window = self._compute_analysis_window(clean_periods)
        _config_drift = self._compute_config_drift(clean_periods)

        aggregate_trend = self._apply_config_drift_to_aggregate(
            aggregate_trend, _config_drift, clean_periods
        )

        # app12: trend_significance — explicit temporal semantics.
        # app7: prefer period-label detection over analysis_date.
        # Rationale: analysis_date reflects engine execution time, not
        # data period time. When a user enters 5 monthly reports in one
        # GUI session, all analysis_dates collapse to the same second,
        # triggering a false "synthetic" classification. The period
        # labels (M#/W#/Q#/Y#) are authoritative when present.
        try:
            _span_12 = (_analysis_window or {}).get("span_days") \
                if isinstance(_analysis_window, dict) else None
            _n_12 = len(trend_clean_periods)  # TAI-01: 5-period window

            # app7: label-based temporal detection.
            import re as _re_ts7
            _PERIOD_PAT7 = _re_ts7.compile(
                r"^(M|W|Q|Y)\s*(\d+)$", _re_ts7.IGNORECASE
            )
            _labeled_count7 = 0
            for _pk7 in (_trend_window_labels or []):
                if isinstance(_pk7, str) and _PERIOD_PAT7.match(_pk7.strip()):
                    _labeled_count7 += 1
            _has_temporal_labels7 = _labeled_count7 >= 2

            _temporal_source7 = None
            if _has_temporal_labels7 and _n_12 >= 2:
                _ts_level = "temporal"
                _temporal_source7 = "period_labels"
            elif _span_12 is None:
                _ts_level = "unknown"
            elif _span_12 == 0:
                _ts_level = "synthetic"
            elif _span_12 >= 30 and _n_12 >= 3:
                _ts_level = "temporal"
                _temporal_source7 = "span_days"
            elif _span_12 >= 7 and _n_12 >= 2:
                _ts_level = "weak_temporal"
                _temporal_source7 = "span_days"
            else:
                _ts_level = "aggregate"
                _temporal_source7 = "span_days"
            # app8: level-specific note. Previously the same static
            # note was attached regardless of the actual level. When
            # level=temporal, the note still contained the "synthetic:
            # Do NOT interpret" clause, which was self-contradictory.
            _ts_notes_8 = {
                "temporal": (
                    "Level=temporal: period labels (M/W/Q/Y) or a "
                    "span_days >= 30 with 3+ periods supports temporal "
                    "interpretation. aggregate_trend.direction is a "
                    "valid temporal trend signal."
                ),
                "weak_temporal": (
                    "Level=weak_temporal: at least 1 week span. "
                    "Use direction with caution; sample is short."
                ),
                "aggregate": (
                    "Level=aggregate: multiple days but span too small "
                    "or period count too low for a temporal claim. "
                    "direction is a snapshot aggregate, not a trend."
                ),
                "synthetic": (
                    "Level=synthetic: all snapshots share the same "
                    "calendar day. Do NOT interpret "
                    "aggregate_trend.direction as a temporal trend."
                ),
                "unknown": (
                    "Level=unknown: temporal significance could not be "
                    "determined (missing span_days or period_order)."
                ),
            }
            # app12: when temporal_source=period_labels, span_days
            # from analysis_date is misleading (it reflects engine
            # execution time, not data period). Compute a label-based
            # span and expose BOTH, with explicit source.
            _label_span_12 = None
            _span_source_12 = "analysis_date"
            if _temporal_source7 == "period_labels":
                _span_source_12 = "period_labels"
                _period_units = {"M": 30, "W": 14, "Q": 90, "Y": 365}
                _nums_12 = []
                _unit_12 = None
                for _p in (_trend_window_labels or []):
                    if not isinstance(_p, str):
                        continue
                    _m = _PERIOD_PAT7.match(_p.strip())  # app12b: fix regex reference
                    if _m:
                        _u = _m.group(1).upper()
                        _n = int(_m.group(2))
                        if _unit_12 is None:
                            _unit_12 = _u
                        if _u == _unit_12:
                            _nums_12.append(_n)
                if len(_nums_12) >= 2 and _unit_12 in _period_units:
                    _span_units = max(_nums_12) - min(_nums_12)
                    _label_span_12 = _span_units * _period_units[_unit_12]
            _trend_significance = {
                "level": _ts_level,
                "span_days": _span_12,
                "span_days_source": _span_source_12,
                "label_based_span_days": _label_span_12,
                "period_count": _n_12,
                "temporal_source": _temporal_source7,
                "note": _ts_notes_8.get(_ts_level, "unknown level"),
            }
        except Exception as _ts_err:
            _trend_significance = {
                "level": "unknown",
                "error": type(_ts_err).__name__,
            }

        # PATCH-APP7: root-level vs_index (single, structured,
        # not per-period). Rationale: index alphas apply to a fixed
        # window in the index file and do NOT vary per trend period.
        _vs_root = None
        try:
            if hasattr(self, '_get_vs_index_dict'):
                _vs_root = self._get_vs_index_dict(symbol)
        except Exception:
            _vs_root = None

        # O-81 (app40): compute temporal_integrity from vs_index
        _temporal_integrity = self._compute_temporal_integrity(_vs_root)

        # PR-3 (F-115, 2026-10-21): propagate temporal validity to
        # aggregate_trend. direction is NOT nulled (backward-compat);
        # direction_asserted=False tells consumers the claim is not valid.
        if isinstance(aggregate_trend, dict):
            aggregate_trend = _apply_temporal_direction_assertion(
                aggregate_trend, _temporal_integrity
            )

        _history_block = {
            "stored_period_count": len(clean_periods),
            "primary_window": 5, "extended_window": 8,
        }
        try:
            _analysis_windows = self._build_analysis_windows(
                symbol, trend_clean_periods)  # TAI-01: last 5 only
        except Exception as _e_aw:
            logger.warning("app42: analysis_windows build failed: %s", _e_aw)
            _analysis_windows = {
                "primary": {"status": "error", "error": type(_e_aw).__name__},
                "extended": {"status": "error", "error": type(_e_aw).__name__},
            }

        # bt_16: compute business_performance_trend block (diagnostic)
        _bt_periods = []
        for _p in trend_clean_periods:  # TAI-01: last 5 only
            if isinstance(_p, dict):
                _bt_periods.append(_p)
        _bt_block = None
        try:
            _fund_temporal = self._compute_fundamental_temporal_validity(_bt_periods)
            if len(_bt_periods) >= 2:
                _bt_result = _bt_analyze(
                    _bt_periods,
                    temporal_result=_fund_temporal,
                )
                _bt_status = _bt_result.get("status")
                _bt_fund_valid = (_fund_temporal or {}).get("valid") is True
                _bt_evidence = _bt_result.get("evidence_sufficiency")
                if _bt_status == "computed" and _bt_fund_valid and _bt_evidence not in (None, "insufficient", "preliminary"):
                    _dir_asserted = True
                    _dir_reason = "computed"
                elif _bt_status != "computed":
                    _dir_asserted = False
                    _dir_reason = _bt_status or "unknown_status"
                elif not _bt_fund_valid:
                    _dir_asserted = False
                    _dir_reason = (_fund_temporal or {}).get("reason") or "temporal_invalid"
                else:
                    _dir_asserted = False
                    _dir_reason = "preliminary_evidence"
                _bt_block = {
                    "schema_version": "business_performance_trend/v1",
                    "engine_id": "gui_display.inline_bt_analyze",
                    "engine_status": "active_diagnostic",
                    "score_authority": "diagnostic_only",
                    "final_score_influence": False,
                    "cashflow_ratio_policy": "same_period_raw_pair_derivation_when_needed; period_alignment_unverified; diagnostic_only",
                    "status": _bt_result.get("status"),
                    "score": _bt_result.get("score"),
                    "direction": _bt_result.get("direction"),
                    "direction_asserted": _dir_asserted,
                    "direction_reason": _dir_reason,
                    "coverage": _bt_result.get("coverage"),
                    "group_coverage": _bt_result.get("group_coverage"),
                    "metric_coverage": _bt_result.get("metric_coverage"),
                    "confidence_penalty": _bt_result.get("confidence_penalty"),
                    "groups": _bt_result.get("groups"),
                    "n_periods": _bt_result.get("n"),
                    "evidence_sufficiency": _bt_result.get("evidence_sufficiency"),
                    "fundamental_temporal_integrity": _fund_temporal,
                    "note": (
                        "ACTIVE compatibility diagnostic only. "
                        "Measures business fundamental trend "
                        "(revenue/margins/CFO/debt), "
                        "independent of peer ranking. "
                        "Does NOT affect final_score."
                    ),
                }
        except Exception as _e_bt16:
            _bt_block = {
                "schema_version": "business_performance_trend/v1",
                "status": "error",
                "error": type(_e_bt16).__name__ + ": " + str(_e_bt16),
            }

        # R1: canonical v3.2 trend block (active diagnostic; no score authority)
        _bt_v32_block = None
        try:
            if len(_bt_periods) >= 3:
                import business_trend_score_v3_2 as _v32_eng
                _v32_r = _v32_eng.compute_business_trend(_bt_periods, symbol=symbol)
                _prov = _v32_r.get("provenance") or {}
                _bt_v32_block = {
                    "schema_version": "business_performance_trend_v32/v1",
                    "engine_id": "business_trend_score_v3_2",
                    "engine_status": "active_diagnostic",
                    "score_authority": "diagnostic_only",
                    "final_score_influence": False,
                    "status": _v32_r.get("status"),
                    "score": _v32_r.get("trend_score"),
                    "trend_signal": _v32_r.get("trend_signal"),
                    "temporal_status": _v32_r.get("temporal_status"),
                    "temporal_caveat": _v32_r.get("temporal_caveat"),
                    "coverage": _v32_r.get("coverage"),
                    "n_periods": _v32_r.get("n_periods"),
                    "input_hash": _v32_r.get("input_hash"),
                    "temporal_basis": _v32_r.get("temporal_basis"),
                    "temporal_missing_m_ordinals": _v32_r.get("temporal_missing_m_ordinals") or [],
                    "recent_change_diagnostics": _v32_r.get("recent_change_diagnostics") or [],
                    "recent_change_alerts": _v32_r.get("recent_change_alerts") or [],
                    "jump_candidates": _v32_r.get("jump_candidates") or [],
                    "quality_screened_jump_candidates": _v32_r.get("quality_screened_jump_candidates") or [],
                    "review_required_jump_candidates": _v32_r.get("review_required_jump_candidates") or [],
                    "jump_diagnostic_authority": _v32_r.get("jump_diagnostic_authority"),
                    "groups": _v32_r.get("groups") or {},
                    "engine_version": _prov.get("engine_version") if isinstance(_prov, dict) else None,
                    "note": "Active fundamental trend diagnostic with explicit latest-period change alerts. Does NOT affect final_score or recommendation.",
                }
        except Exception as _e_v32_eng:
            _bt_v32_block = {
                "schema_version": "business_performance_trend_v32/v1",
                "status": "error",
                "error": type(_e_v32_eng).__name__ + ": " + str(_e_v32_eng)[:200],
            }

        # bt_16: extraction of trajectory for trend_ai
        _trajectory_block = None
        try:
            _traj = self._compute_rank_trajectory(symbol) if hasattr(self, "_compute_rank_trajectory") else None
            if _traj and _traj.get("score") is not None:
                _trajectory_block = {
                    "pattern": _traj.get("pattern"),
                    "score": _traj.get("score"),
                    "n_obs": _traj.get("n_obs"),
                    "interpretation": _traj.get("interpretation"),
                    "churn_warning": bool(_traj.get("churn_warning", False)),
                    "status": "computed",
                    "note": (
                        "Relative rank trajectory against peers. "
                        "Depends on comparison universe. "
                        "Does NOT affect final_score."
                    ),
                }
            else:
                # appN8 (Trend-Audit-05): explicit status when trajectory
                # cannot be computed. Common cause: exported from trend
                # results page (not comparison page), where
                # _comparison_rank_by_index is not populated.
                _traj_n = 0
                _traj_interp = None
                if isinstance(_traj, dict):
                    try:
                        _traj_n = int(_traj.get("n_obs", 0) or 0)
                    except (TypeError, ValueError):
                        _traj_n = 0
                    _ti = _traj.get("interpretation")
                    if isinstance(_ti, str):
                        _traj_interp = _ti
                if _traj_interp == "insufficient_data":
                    _t_st = "insufficient_data"
                    _t_rs = "fewer_than_two_rank_snapshots"
                else:
                    _t_st = "not_available"
                    _t_rs = "comparison_context_not_loaded"
                _trajectory_block = {
                    "pattern": "\u2014",
                    "score": None,
                    "n_obs": _traj_n,
                    "interpretation": _traj_interp or "not_available",
                    "churn_warning": False,
                    "status": _t_st,
                    "reason": _t_rs,
                    "note": (
                        "Relative rank trajectory against peers. "
                        "Depends on comparison universe. "
                        "Does NOT affect final_score. "
                        "When status != computed, rank history is not "
                        "available (typically because the export was "
                        "triggered from the trend page rather than the "
                        "comparison page)."
                    ),
                }
        except Exception:
            _trajectory_block = {
                "pattern": "\u2014",
                "score": None,
                "n_obs": 0,
                "interpretation": "error",
                "churn_warning": False,
                "status": "invalid",
                "reason": "trajectory_exception",
                "note": "Relative rank trajectory against peers.",
            }

        payload = {
            "symbol": symbol,
            "trend_significance": _trend_significance,
            "vs_index": _vs_root,
            "temporal_integrity": _temporal_integrity,
            "business_performance_trend": _bt_block,
            "business_performance_trend_v32": _bt_v32_block,
            "rank_trajectory": _trajectory_block,
            "history": _history_block,
            "analysis_windows": _analysis_windows,
            "metadata": {
                "symbol": symbol,
                "generated_at": datetime.now().isoformat(),
                "period_count": len(clean_periods),
                "period_order": period_order,
                "source": source,
                "version": version,
                "config_hash": config_hash,
                "contract_id": "trend_json/v1.2",
                "_contract_id_note": (
                    "P1-08/app220: contract_id identifies the trend "
                    "JSON schema family only. It is independent "
                    "from the FIS system version reported in "
                    "metadata.version. Do NOT assume schema "
                    "compatibility from version equality."
                ),
                "session_ids_seen": _session_ids_seen,
                "session_uniform": len(_session_ids_seen) <= 1,
                "analysis_window": _analysis_window,
                "config_drift": _config_drift,
                "trend_attribution_backfilled": bool(backfilled),
                "trend_window_periods": _trend_window_labels,
                "trend_window_size": _TREND_WINDOW_SIZE,
                "trend_window_count": len(trend_clean_periods),
                "rejected_periods": _rejected_periods,
                "direction_map": self._build_direction_map(),  # ✅ app202
            },
            "aggregate_trend": aggregate_trend,
            "dominant_drivers_over_time": dominant_drivers,
            "pairwise_deltas": self._build_pairwise_deltas(  # ✅ app202
                trend_clean_periods, self._build_direction_map()
            ),
            "periods": clean_periods,
        }

        # app10 (G-06, G-07): lift runtime_manifest + semantic_schema_
        # version from first period metadata to top-level trend_ai.
        # Strip from each period to avoid 5x duplication. Source:
        # _extract_trend_mode_plus now attaches them from report.
        _rm_top = None
        _ssv_top = None
        for _p in clean_periods:
            _md_p = _p.get("metadata") if isinstance(_p, dict) else None
            if isinstance(_md_p, dict):
                if _rm_top is None:
                    _rm_top = _md_p.get("runtime_manifest")
                if _ssv_top is None:
                    _ssv_top = _md_p.get("semantic_schema_version")
                _md_p.pop("runtime_manifest", None)
                _md_p.pop("semantic_schema_version", None)
        # Patch 1 v2: extend app10 to lift 4 metadata-redundant fields
        _units_top = None
        _bdn_top = None
        _cfa_top = None
        _rv_top = None
        for _p in clean_periods:
            _md_p = _p.get("metadata") if isinstance(_p, dict) else None
            if isinstance(_md_p, dict):
                _u = _md_p.pop("units", None)
                if _units_top is None and _u is not None:
                    _units_top = _u
                _bdn = _md_p.pop("_basis_divergence_note", None)
                if _bdn_top is None and _bdn is not None:
                    _bdn_top = _bdn
                _cfa = _md_p.pop("canonical_field_authority", None)
                if _cfa_top is None and _cfa is not None:
                    _cfa_top = _cfa
                _rv = _md_p.pop("ranking_validity", None)
                if _rv_top is None and _rv is not None:
                    _rv_top = _rv
        _md_top = payload.get("metadata")
        if isinstance(_md_top, dict):
            if _rm_top is not None:
                _md_top["runtime_manifest"] = _rm_top
            if _ssv_top is not None:
                _md_top["semantic_schema_version"] = _ssv_top
            if _units_top is not None:
                _md_top["units"] = _units_top
            if _bdn_top is not None:
                _md_top["_basis_divergence_note"] = _bdn_top
            if _cfa_top is not None:
                _md_top["canonical_field_authority"] = _cfa_top
            if _rv_top is not None:
                _md_top["ranking_validity"] = _rv_top

        # app16: lift weight_regime_hash to top-level metadata.
        # comparison_session._get_weight_regime_hash (after app16)
        # reads metadata.weight_regime_hash first. Currently no file
        # populates weight_regime_hash anywhere, so this producer is
        # future-proofing: it will lift the value if the pipeline
        # later starts writing it in any of these locations.
        _wrh_top = None
        _md_top_wrh = payload.get("metadata")
        if isinstance(_md_top_wrh, dict):
            _v = _md_top_wrh.get("weight_regime_hash")
            if isinstance(_v, str) and _v:
                _wrh_top = _v
        if _wrh_top is None:
            _sources = []
            for _p in clean_periods:
                if not isinstance(_p, dict):
                    continue
                _md_p = _p.get("metadata")
                if isinstance(_md_p, dict):
                    _sources.append(_md_p)
                for _key in ("score_snapshot",
                             "comparable_score_context"):
                    _blk = _p.get(_key)
                    if isinstance(_blk, dict):
                        _sources.append(_blk)
            if isinstance(_md_top, dict):
                _rm = _md_top.get("runtime_manifest")
                if isinstance(_rm, dict):
                    _sources.append(_rm)
            for _src in _sources:
                _v = _src.get("weight_regime_hash")
                if isinstance(_v, str) and _v:
                    _wrh_top = _v
                    break
        if _wrh_top is not None and isinstance(_md_top, dict):
            _md_top["weight_regime_hash"] = _wrh_top

        # PATCH22-R2: attach current, period-aligned benchmark context to
        # Trend AI itself. Do not export cached M5/M6 alpha after the owner
        # refreshes the canonical benchmark to M7. Index values stay
        # diagnostic-only until independent Trend/Panel price alignment is
        # ALIGNED. Gold is computed independently from the current gold series.
        try:
            from analysis_summary import AnalysisSummaryBuilder
            _r2_builder = AnalysisSummaryBuilder()
            _r2_vs_index = _r2_builder._build_vs_index_block(symbol, payload)
            if isinstance(_r2_vs_index, dict):
                payload["vs_index"] = _r2_vs_index
                payload["temporal_integrity"] = self._compute_temporal_integrity(_r2_vs_index)
            payload["vs_gold"] = _r2_builder._build_vs_gold_block(symbol, payload)
        except Exception as _r2_benchmark_error:
            logger.warning("Patch22-R2 Trend benchmark projection failed for %s: %s",
                           symbol, _r2_benchmark_error)
            payload["benchmark_context_status"] = "projection_error"
            payload["benchmark_context_error"] = type(_r2_benchmark_error).__name__

        _errs = self._validate_trend_payload(payload)
        if _errs:
            payload["metadata"]["status"] = "invalid"
            payload["metadata"]["validation_errors"] = _errs
        else:
            payload["metadata"]["status"] = "valid"
            payload["metadata"]["validation_errors"] = []

        try:
            payload["human_readable_summary"] = self._render_trend_summary_text(payload)
        except Exception as _e:
            payload["human_readable_summary"] = None
            payload["human_readable_summary_error"] = f"{type(_e).__name__}: {_e}"

        return payload

    @staticmethod
    def _compute_temporal_integrity(vs_index_dict):
        """O-81 (app40): explicit temporal validity marker.

        trust_level from vs_index tells us whether alpha computations
        are reliable. If "suspected" (price jump) or "unverified",
        temporal comparisons (M2 vs M3 score changes) may reflect
        split artifacts, not real economic change.

        NOTE: this does NOT invalidate the analysis itself. Module
        scores, decision, recommendation remain valid. Only the
        temporal interpretation (trend, reversal, acceleration)
        is compromised.
        """
        if not isinstance(vs_index_dict, dict):
            return {
                "trust_level": None,
                "alpha_status": None,
                "warning": None,
                "temporal_comparison_valid": None,
                "temporal_comparison_scope": "not_applicable",
                "reason": "vs_index unavailable",
                "source": "vs_index.trust_level",
            }

        if not vs_index_dict.get("available"):
            return {
                "trust_level": None,
                "alpha_status": None,
                "warning": None,
                "temporal_comparison_valid": None,
                "temporal_comparison_scope": "not_applicable",
                "reason": "vs_index not available for this symbol",
                "source": "vs_index.trust_level",
            }

        _trust = vs_index_dict.get("trust_level")
        _alpha = vs_index_dict.get("alpha_status")
        _warn = vs_index_dict.get("warning")

        if _trust == "verified":
            _valid = True
            _reason = "alpha comparisons verified"
        elif _trust == "suspected":
            _valid = False
            _reason = (
                "SUSPECTED_PRICE_JUMP - alpha comparisons may reflect "
                "split artifacts. Trend/acceleration/reversal signals "
                "derived from alpha_1m/3m/5m should not be treated as "
                "real economic changes. Module scores and decision "
                "remain valid; only temporal interpretation is affected."
            )
        elif _trust == "unverified":
            _valid = False
            _reason = (
                "alpha_status=unverified - source data could not be "
                "verified against split adjustments. Temporal "
                "comparisons are not guaranteed valid."
            )
        else:
            _valid = None
            _reason = "trust_level unknown"

        return {
            "trust_level": _trust,
            "alpha_status": _alpha,
            "warning": _warn,
            "temporal_comparison_valid": _valid,
            "temporal_comparison_scope": "alpha_only",
            "reason": _reason,
            "source": "vs_index.trust_level",
        }

    @staticmethod
    def _compute_fundamental_temporal_validity(periods):
        """Validate the owner-defined M axis; M labels are the time identity.

        No calendar date, clock time, fiscal-period-end date, or separate
        timestamp is required or consulted for ordering or trend eligibility.
        """
        result = {
            "valid": False, "status": "insufficient", "n_periods": 0,
            "period_keys": [], "unique_periods": False, "sequential": False,
            "gap_count": 0, "missing_periods": [],
            "evidence_sufficiency": "insufficient",
            "structural_sequence_valid": False,
            "temporal_authority": "USER_DEFINED_M_AXIS",
            "time_identity_source": "period_label_M",
            "fiscal_period_identity_verified": None,  # deprecated; M is authoritative
            "reason": None,
        }
        if not isinstance(periods, list):
            result["reason"] = "not_a_list"
            return result
        ordinals, keys = [], []
        for item in periods:
            if not isinstance(item, dict):
                result["reason"] = "not_a_period_mapping"
                return result
            norm, trace = DisplayMixin._normalize_period_label(item.get("period", ""))
            if norm is None:
                result["reason"] = (trace or {}).get("reason", "invalid_period_label")
                return result
            if norm == "M":
                ordinal = None
            else:
                ordinal = int(norm[1:])
            ordinals.append(ordinal)
            keys.append(norm)
        n = len(ordinals)
        result["n_periods"] = n
        result["period_keys"] = keys
        if "M" in keys and any(key != "M" for key in keys):
            result.update({"status": "invalid", "reason": "generic_M_mixed_with_ordinal_M"})
            return result
        if n < 2:
            result["reason"] = "fewer_than_two_periods"
            return result
        if keys and all(key == "M" for key in keys):
            result.update({"status": "invalid", "reason": "duplicate_generic_M"})
            return result
        if len(set(ordinals)) != n:
            result.update({"status": "invalid", "reason": "duplicate_periods"})
            return result
        if ordinals != sorted(ordinals):
            result.update({"status": "invalid", "reason": "non_monotonic_period_sequence"})
            return result
        ordered = list(ordinals)
        label_discontinuities = [
            {"from": "M" + str(a), "to": "M" + str(b),
             "skipped_labels": ["M" + str(x) for x in range(a + 1, b)]}
            for a, b in zip(ordered, ordered[1:]) if b - a > 1
        ]
        # Under contract v1.1, available M periods are treated as a
        # continuous observation sequence; label jumps are audit metadata.
        sequential = True
        result.update({
            "valid": True,
            "structural_sequence_valid": True,
            "unique_periods": True,
            "sequential": sequential,
            "gap_count": 0,
            "missing_periods": [],
            "label_discontinuities_ignored": label_discontinuities,
            "status": "valid_sequence",
            "evidence_sufficiency": (
                "full" if n >= 7 else "standard" if n >= 4 else
                "limited" if n == 3 else "preliminary"
            ),
            "reason": None,
        })
        return result

    @staticmethod
    def _compute_analysis_window(clean_periods):
        """app6: analysis_window from per-period metadata.analysis_date."""
        from datetime import datetime as _dt

        dates = []
        missing = 0
        for p in clean_periods:
            if not isinstance(p, dict):
                continue
            meta = p.get("metadata") or {}
            d = meta.get("analysis_date")
            if not isinstance(d, str) or not d.strip():
                missing += 1
                continue
            dates.append(d)

        if not dates:
            return {
                "first_analysis_date": None,
                "last_analysis_date": None,
                "span_days": None,
                "missing_dates_count": missing,
                "partial": True,
            }

        first = min(dates)
        last = max(dates)

        span_days = None
        try:
            d1 = _dt.fromisoformat(first.replace("Z", "+00:00"))
            d2 = _dt.fromisoformat(last.replace("Z", "+00:00"))
            span_days = (d2 - d1).days
        except Exception:
            pass

        return {
            "first_analysis_date": first,
            "last_analysis_date": last,
            "span_days": span_days,
            # appSpan_Label: explicit source. When all periods are
            # entered in one session, span_days=0 is factually true
            # but not the meaningful temporal span. Use period
            # labels (M1..M5 → 30 days each) instead.
            "span_days_source": "analysis_date",
            "span_days_note": (
                "span_days=0 means all snapshots share the same\n"
                "calendar day. For temporal interpretation, consult\n"
                "trend_significance.label_based_span_days."
            ),
            "missing_dates_count": missing,
            "partial": missing > 0,
        }

    @staticmethod
    def _compute_config_drift(clean_periods):
        """app7: config_drift detection from per-period config_hash."""
        hashes_seen = []
        hashes_by_period = {}
        for p in clean_periods:
            if not isinstance(p, dict):
                continue
            pname = p.get("period", "")
            meta = p.get("metadata") or {}
            h = meta.get("config_hash")
            hashes_by_period[pname] = h
            if h and h not in hashes_seen:
                hashes_seen.append(h)

        uniform = len(hashes_seen) <= 1

        first_drift_period = None
        if hashes_seen:
            baseline = hashes_seen[0]
            for p in clean_periods:
                if not isinstance(p, dict):
                    continue
                pname = p.get("period", "")
                h = (p.get("metadata") or {}).get("config_hash")
                if h is not None and h != baseline:
                    first_drift_period = pname
                    break

        return {
            "uniform": uniform,
            "hashes_seen": hashes_seen,
            "hashes_by_period": hashes_by_period,
            "drift_detected": not uniform,
            "first_drift_period": first_drift_period,
        }

    @staticmethod
    def _apply_config_drift_to_aggregate(aggregate_trend, config_drift, clean_periods):
        """app14: apply config_drift semantics to aggregate_trend."""
        if not isinstance(aggregate_trend, dict):
            return aggregate_trend

        drift_detected = bool(config_drift.get("drift_detected", False))
        first_drift = config_drift.get("first_drift_period")

        segments = []
        cur_hash = None
        cur_periods = []
        cur_scores = []

        def _flush_segment():
            if not cur_scores:
                return
            n = len(cur_scores)
            first = cur_scores[0]
            last = cur_scores[-1]
            delta = last - first
            if delta > 1.0:
                direction = "up"
            elif delta < -1.0:
                direction = "down"
            else:
                direction = "stable"
            if n >= 2:
                deltas = [cur_scores[i + 1] - cur_scores[i] for i in range(n - 1)]
                mean_d = sum(deltas) / len(deltas)
                var = sum((d - mean_d) ** 2 for d in deltas) / len(deltas)
                volatility = round(var ** 0.5, 4)
            else:
                volatility = None
            segments.append({
                "config_hash": cur_hash,
                "periods": list(cur_periods),
                "first_score": round(first, 4),
                "last_score": round(last, 4),
                "delta_full": round(delta, 4),
                "volatility": volatility,
                "direction": direction,
                "n_obs": n,
            })

        for p in clean_periods:
            if not isinstance(p, dict):
                continue
            score = p.get("final_score_canonical")
            if score is None:
                score = p.get("final_score")
            try:
                score_f = float(score)
                if score_f != score_f:
                    continue
            except (TypeError, ValueError):
                continue

            p_hash = (p.get("metadata") or {}).get("config_hash")
            p_name = p.get("period", "")

            if cur_hash is None:
                cur_hash = p_hash
            elif p_hash != cur_hash:
                _flush_segment()
                cur_periods = []
                cur_scores = []
                cur_hash = p_hash

            cur_periods.append(p_name)
            cur_scores.append(score_f)

        _flush_segment()

        if drift_detected:
            aggregate_trend["delta_full"] = None
            aggregate_trend["delta_full_reason"] = f"config_drift_at_{first_drift}"
            aggregate_trend["volatility"] = None
            aggregate_trend["direction"] = "unknown"
            aggregate_trend["config_uniform"] = False
            # app18 (2026-11-03): null cross-drift endpoints.
            # first_score (first period of first segment) and last_score
            # (last period of last segment) span two different config
            # regimes. Keeping them invites consumers to compute a
            # cross-drift delta that is semantically meaningless.
            # Authoritative per-segment values remain in 'per_segment'.
            aggregate_trend["first_score"] = None
            aggregate_trend["last_score"] = None
            aggregate_trend["first_score_note"] = "cross-drift; see per_segment"
            aggregate_trend["last_score_note"] = "cross-drift; see per_segment"
        else:
            aggregate_trend["config_uniform"] = True

        aggregate_trend["per_segment"] = segments
        return aggregate_trend

    @staticmethod
    def _validate_trend_payload(payload):
        """app5: fail-fast validation of Trend JSON."""
        errors = []
        if not isinstance(payload, dict):
            return [{"rule": "payload_type",
                     "detail": "payload is not a dict"}]

        meta = payload.get("metadata") or {}
        periods = payload.get("periods") or []

        po = meta.get("period_order")
        if not isinstance(po, list):
            errors.append({"rule": "period_order_type",
                           "detail": f"expected list, got {type(po).__name__}"})
        else:
            for i, name in enumerate(po):
                if not isinstance(name, str) or not name.strip():
                    errors.append({"rule": "period_order_empty_name",
                                   "index": i, "detail": repr(name)})
            if len(po) != len(set(po)):
                seen = set()
                dups = [x for x in po if x in seen or seen.add(x)]
                errors.append({"rule": "period_order_duplicate",
                               "detail": f"duplicates: {dups}"})

            actual = [p.get("period") for p in periods
                      if isinstance(p, dict)]
            if actual != po:
                errors.append({"rule": "period_order_mismatch",
                               "expected": po, "actual": actual,
                               "detail": "periods[] order diverges from metadata.period_order"})

        if meta.get("session_uniform") is False:
            errors.append({"rule": "mixed_sessions",
                           "session_ids_seen": meta.get("session_ids_seen", []),
                           "detail": "All periods in a Trend JSON must share one session_id"})

        return errors

    def _copy_trend_json(self, symbol, mode_plus_periods, source):
        """app23: build Trend JSON and put it in clipboard."""
        try:
            payload = self._build_trend_payload(symbol, mode_plus_periods, source=source)
        except Exception as e:
            logger.error("app23: _build_trend_payload failed: %s", e, exc_info=True)
            self._show_comparison_status(fa(f"خطا در ساخت Trend JSON: {e}"))
            return

        if not payload.get("periods"):
            self._show_comparison_status(fa(f"داده‌ای برای {symbol} موجود نیست."))
            return

        _meta = payload.get("metadata") or {}
        if _meta.get("status") == "invalid":
            _errs = _meta.get("validation_errors") or []
            _rules = [e.get("rule") for e in _errs]
            logger.error(
                "app10: Trend JSON copy refused — status=invalid. Rules: %s",
                _rules,
            )
            self._show_comparison_status(
                fa(f"کپی لغو شد — نقض قرارداد: {', '.join(str(r) for r in _rules[:3])}")
            )
            return

        text = json.dumps(payload, ensure_ascii=False, indent=2)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

        n = len(payload["periods"])
        self._show_comparison_status(fa(f"{symbol}: {n} دوره کپی شد"))
        try:
            self._show_toast(fa(f"{symbol} — {n} دوره ({len(text)} کاراکتر)"))
        except Exception:
            pass
        logger.info("app23: copied Trend JSON for '%s' — %d periods, %d chars",
                    symbol, n, len(text))

    def _extract_trend_mode_plus(self, results):
        """app23: convert trend results -> list of Mode+ dicts (sorted by period)."""
        mode_plus = []
        try:
            sorted_results = sorted(
                results, key=lambda r: self._period_sort_key(r.get('period', ''))
            )
        except Exception:
            sorted_results = list(results)
        for r in sorted_results:
            report = self._get_trend_report(r)
            if report is None:
                continue
            ai_item = self._build_ai_summary_report(report)
            # Patch17: preserve source comparison identity/evidence across the
            # L1 -> Mode+ -> Trend projection. This is a copy-only bridge;
            # missing provenance remains missing and therefore UNKNOWN.
            try:
                from comparison_session import project_comparison_provenance
                project_comparison_provenance(report, ai_item)
            except Exception as _prov_exc:
                logger.warning("Patch17 provenance projection failed: %s", _prov_exc)
            ai_item["period"] = r.get("period", "")
            _canon = self._get_canonical_final_score(report)
            if _canon is not None:
                ai_item["final_score"] = _canon
                ai_item["final_score_canonical"] = _canon
            if isinstance(report, dict) and "score_pipeline" in report:
                ai_item["score_pipeline"] = report["score_pipeline"]
            _grade = self._get_grade(report)
            if _grade:
                ai_item["decision_grade"] = _grade
            # app10 (G-05): extract top_positive_drivers / top_negative_drivers
            # from module_scores[*].drivers. app18a removed them from
            # build_ai_analytical_plus_report output, so trend_ai periods
            # were missing them; analysis_summary_renderer._emit_latest_
            # period_drivers requires them to render per-period detail.
            _tp, _tn = [], []
            _ms = report.get("module_scores") if isinstance(report, dict) else None
            if isinstance(_ms, dict):
                for _mod in ("profitability", "growth", "valuation",
                             "financial_health", "momentum"):
                    _entry = _ms.get(_mod)
                    if not isinstance(_entry, dict):
                        continue
                    _drivers = _entry.get("drivers") or []
                    if not isinstance(_drivers, list):
                        continue
                    for _d in _drivers:
                        if not isinstance(_d, dict):
                            continue
                        _imp = _d.get("impact")
                        if not isinstance(_imp, (int, float)) or isinstance(_imp, bool):
                            continue
                        _rec = {
                            "module": _mod,
                            "id": (_d.get("id")
                                   or _d.get("source_field")
                                   or _d.get("field")),
                            "impact": round(float(_imp), 2),
                        }
                        if _imp > 0:
                            _tp.append(_rec)
                        elif _imp < 0:
                            _tn.append(_rec)
            _tp.sort(key=lambda x: -x["impact"])
            _tn.sort(key=lambda x: x["impact"])
            ai_item["top_positive_drivers"] = _tp[:5]
            ai_item["top_negative_drivers"] = _tn[:5]
            # app10 (G-06, G-07): propagate runtime_manifest and
            # semantic_schema_version so _build_trend_payload can lift
            # them to trend_ai.metadata. See comparison_session.py which
            # reads metadata.runtime_manifest and metadata.semantic_
            # schema_version.
            _rm = None
            _ssv = None
            if isinstance(report, dict):
                _rm = report.get("runtime_manifest")
                _ssv = report.get("semantic_schema_version")
                _rmeta = report.get("metadata")
                if isinstance(_rmeta, dict):
                    if _rm is None:
                        _rm = _rmeta.get("runtime_manifest")
                    if _ssv is None:
                        _ssv = _rmeta.get("semantic_schema_version")
                if _ssv is None and isinstance(_rm, dict):
                    _ssv = _rm.get("semantic_schema_version")
            if (isinstance(_rm, dict) and _rm) or _ssv:
                _ai_meta = ai_item.get("metadata")
                if not isinstance(_ai_meta, dict):
                    _ai_meta = {}
                    ai_item["metadata"] = _ai_meta
                if isinstance(_rm, dict) and _rm:
                    _ai_meta["runtime_manifest"] = _rm
                if _ssv:
                    _ai_meta["semantic_schema_version"] = _ssv
            mode_plus.append(ai_item)
        return mode_plus

    # ══════════════════════════════════════════════════════════════════
    # Comparison Summary — v1 behavior restored
    # ══════════════════════════════════════════════════════════════════

    def _maybe_save_analysis_summary(self, symbol):
        """Persist {symbol}_analysis_summary.json (non-fatal).

        Contract: ANALYSIS_SUMMARY_CONTRACT.json v1.1.0
        Produced when: double_click_in_comparison_view

        Purely additive side-effect. The clipboard copy path is
        unaffected. Any failure here is caught and logged but does
        not raise.
        """
        import json as _json
        import os as _os
        try:
            payloads = getattr(self, "_comparison_payloads", {}) or {}
            trend_ai = payloads.get(symbol)
            if not isinstance(trend_ai, dict):
                return
            comp_summary = None
            try:
                # B-07: request only this symbol's block
                comp_summary = self._build_comparison_summary(
                    target_symbol=symbol)
            except Exception:
                comp_summary = None
            from analysis_summary import build_analysis_summary
            cfg_obj = getattr(self, "config", None)
            cfg = getattr(cfg_obj, "config", {}) if cfg_obj else {}
            # A-09 / PATCH20-FIX3:
            # Keep the full comparison gate when its shape is valid. Some
            # historical/runtime variants expose axis statuses as strings,
            # while analysis_summary expects {axis: {"status": ...}}.
            # Normalize that transport shape without ever promoting a
            # non-PASS state. If the builder still rejects the gate payload,
            # retry with NO gate payload (fail-closed => UNKNOWN), so the
            # per-stock summary file can still be persisted. The fallback
            # must never turn a restricted/blocked comparison into PASS.
            _session_result = None
            _gate_shape_error = None
            try:
                _sess = getattr(self, "_comparison_session", None)
                if _sess is not None and hasattr(_sess, "check_comparability"):
                    _raw_gate = _sess.check_comparability()
                    if isinstance(_raw_gate, dict):
                        _session_result = dict(_raw_gate)
                        _raw_axes = _raw_gate.get("axes")
                        if isinstance(_raw_axes, dict):
                            _safe_axes = {}
                            for _axis_name, _axis_value in _raw_axes.items():
                                if isinstance(_axis_value, dict):
                                    _entry = dict(_axis_value)
                                    _status = _entry.get("status", "UNKNOWN")
                                elif isinstance(_axis_value, str):
                                    _status = _axis_value.strip().upper()
                                    _entry = {}
                                else:
                                    _status = "UNKNOWN"
                                    _entry = {}
                                if _status not in ("PASS", "RESTRICTED", "BLOCKED", "UNKNOWN"):
                                    _status = "UNKNOWN"
                                _entry["status"] = _status
                                _safe_axes[str(_axis_name)] = _entry
                            _session_result["axes"] = _safe_axes
            except Exception as _gate_error:
                _gate_shape_error = "%s: %s" % (type(_gate_error).__name__, _gate_error)
                logger.warning(
                    "app20: comparison gate unavailable for summary: %s",
                    _gate_shape_error, exc_info=True,
                )
                _session_result = None

            _ma_payloads = getattr(self, '_comparison_mode_a_payloads', {}) or {}
            _ma = _ma_payloads.get(symbol) if isinstance(_ma_payloads, dict) else None
            _ma = _ma if isinstance(_ma, dict) else {}
            summary = build_analysis_summary(
                symbol=str(symbol),
                trend_ai=trend_ai,
                comparison_summary=comp_summary,
                score_attribution=_ma.get('score_attribution'),
                decision_attribution=_ma.get('decision_attribution'),
                comparison_session=_session_result,
                mode_a_evidence=_ma,
                config=cfg,
            )
            folder = getattr(self, "_comparison_folder", None)
            fname = str(symbol) + "_analysis_summary.json"
            # B-04: refuse silent CWD write. Report and exit.
            if not (folder and isinstance(folder, str)
                    and _os.path.isdir(folder)):
                logger.warning(
                    "appB04: no valid comparison folder for %s; "
                    "analysis_summary NOT saved.", symbol,
                )
                try:
                    self._show_comparison_status(
                        fa("ذخیره نشد: پوشه مقایسه تعیین نشده"),
                        kind="warning",
                    )
                except Exception:
                    pass
                return
            path = _os.path.join(folder, fname)
            with open(path, "w", encoding="utf-8") as f:
                _json.dump(summary, f, ensure_ascii=False, indent=2)
            logger.info("analysis_summary saved: %s", path)
            try:
                self._show_comparison_status(
                    fa("ذخیره شد: " + fname), kind="success"
                )
            except Exception:
                pass
        except Exception as e:
            logger.warning(
                "analysis_summary save failed (non-fatal): %s", e
            )

    def _save_analysis_summary_if_configured(self, symbol: str) -> None:
        """Phase B (D3): JSON side-effect, config-gated. Never raises."""
        import logging as _log
        _logger = _log.getLogger(__name__)
        try:
            cfg = {}
            try:
                _obj = getattr(self, "config", None)
                cfg = getattr(_obj, "config", {}) if _obj else {}
            except Exception:
                cfg = {}
            gd = (cfg.get("gui_display", {})
                  if isinstance(cfg, dict) else {})
            if not isinstance(gd, dict):
                gd = {}
            flag = gd.get("save_analysis_on_copy", True)
            if not flag:
                _logger.info(
                    "PhaseB: save_analysis_on_copy=False; skipping JSON")
                return
            self._maybe_save_analysis_summary(symbol)
        except Exception as e:
            _logger.warning(
                "PhaseB: save-if-configured failed (non-fatal): %s", e)


    def _render_analysis_summary_text(self, symbol):
        """app19: render {symbol}_analysis_summary.json via new renderer.

        Raises if any mandatory input is unavailable, so that the
        caller can fall back to the legacy formatter.
        """
        payloads = getattr(self, "_comparison_payloads", {}) or {}
        trend_ai = payloads.get(symbol)
        if not isinstance(trend_ai, dict):
            raise RuntimeError("no trend_ai payload for " + str(symbol))

        comp_summary = None
        try:
            comp_summary = self._build_comparison_summary(target_symbol=symbol)
        except Exception:
            comp_summary = None

        from analysis_summary import build_analysis_summary
        from analysis_summary_renderer import render_analysis_summary

        cfg_obj = getattr(self, "config", None)
        cfg = getattr(cfg_obj, "config", {}) if cfg_obj else {}

        _ma_payloads = getattr(self, '_comparison_mode_a_payloads', {}) or {}
        _ma = _ma_payloads.get(symbol) if isinstance(_ma_payloads, dict) else None
        _ma = _ma if isinstance(_ma, dict) else {}
        summary = build_analysis_summary(
            symbol=str(symbol),
            trend_ai=trend_ai,
            comparison_summary=comp_summary,
            score_attribution=_ma.get('score_attribution'),
            decision_attribution=_ma.get('decision_attribution'),
            mode_a_evidence=_ma,
            config=cfg,
        )
        # PATCH-APP6C: inject structured vs_index dict before render
        # P2-4b: preserve masked/override data from _build_vs_index_block
        _vs_dict_for_meta = None
        try:
            if hasattr(self, '_get_vs_index_dict'):
                _vs_dict_for_meta = self._get_vs_index_dict(symbol)
                if isinstance(_vs_dict_for_meta, dict) and _vs_dict_for_meta.get('available'):
                    _existing_vs = summary.get('vs_index') or {}
                    if not (_existing_vs.get('masked') is True
                            or _existing_vs.get('trust_override_applied') is True
                            or _existing_vs.get('current_benchmark_recomputed') is True):
                        summary['vs_index'] = _vs_dict_for_meta
        except Exception:
            _vs_dict_for_meta = None
        # app16: inject session_peer_context before render
        try:
            _spc = self._build_session_peer_context(symbol)
            if _spc:
                summary['session_peer_context'] = _spc
        except Exception as _spc_e:
            logger.warning(
                'app16: session_peer_context failed: %s', _spc_e
            )
        # P2-4b: pass defensive copy of trend_ai with masked vs_index
        # (analysis_summary_renderer.py may read vs_index from trend_ai directly)
        _trend_ai_for_render = trend_ai
        _summary_vs = summary.get('vs_index') or {}
        if (_summary_vs.get('masked') is True
                or _summary_vs.get('trust_override_applied') is True):
            if isinstance(trend_ai, dict):
                _trend_ai_for_render = dict(trend_ai)
                _trend_ai_for_render['vs_index'] = _summary_vs
        _rendered = render_analysis_summary(summary, trend_ai=_trend_ai_for_render)
        # app4: append metadata/warning block when present
        try:
            if isinstance(_vs_dict_for_meta, dict):
                _mw = _vs_dict_for_meta.get('metadata_warning')
                _dwarn = _vs_dict_for_meta.get('warning')
                _extra = []
                if _mw:
                    _extra.append(f"⚠ هشدار فراداده: {_mw}")
                if _dwarn:
                    _extra.append(f"⚠ هشدار داده: {_dwarn}")
                if _extra:
                    _rendered = _rendered + "\n\n" + "\n".join(_extra)
        except Exception:
            pass
        return _rendered

    # -----------------------------------------------------------------
    # app16: session_peer_context (within-session peer ranking)
    # -----------------------------------------------------------------

    def _get_canonical_latest_period(self, trend_ai):
        """app16: return canonical latest period dict.

        Prefers metadata.period_order[-1]. Falls back to sorting
        periods via _period_sort_key.
        """
        if not isinstance(trend_ai, dict):
            return None
        periods = trend_ai.get("periods") or []
        if not isinstance(periods, list) or not periods:
            return None
        md = trend_ai.get("metadata")
        if not isinstance(md, dict):
            md = {}
        order = md.get("period_order")
        if isinstance(order, list) and order:
            last_label = order[-1]
            for p in periods:
                if isinstance(p, dict) and p.get("period") == last_label:
                    return p
        _valid = [p for p in periods
                  if isinstance(p, dict) and p.get("period")]
        if not _valid:
            return None
        try:
            _sorted = sorted(
                _valid,
                key=lambda p: self._period_sort_key(p.get("period", "")),
            )
        except Exception:
            return _valid[-1]
        return _sorted[-1] if _sorted else None

    def _extract_peer_input_from_period(self, symbol, trend_ai):
        """app16: build a PeerEngine.compute()-compatible result
        from the canonical latest period.

        Returns (result_dict, None) on success, (None, reason) on
        reject. Propagates real status if present; infers "ok"
        only from valid score presence.
        """
        if not isinstance(trend_ai, dict):
            return None, "payload_not_dict"
        period = self._get_canonical_latest_period(trend_ai)
        if period is None:
            return None, "no_canonical_period"
        _score = None
        fd = period.get("final_decision")
        if isinstance(fd, dict):
            _score = fd.get("final_score_canonical")
        if not isinstance(_score, (int, float)) or isinstance(_score, bool):
            hl = period.get("headline")
            if isinstance(hl, dict):
                _score = hl.get("final_score")
        if not isinstance(_score, (int, float)) or isinstance(_score, bool):
            return None, "score_missing"
        md = period.get("metadata")
        if not isinstance(md, dict):
            md = {}
        _sym = md.get("symbol")
        if not isinstance(_sym, str) or not _sym.strip():
            _sym = symbol
        if not isinstance(_sym, str) or not _sym.strip():
            return None, "symbol_missing"
        _status = period.get("status")
        if not (isinstance(_status, str) and _status.strip()):
            _status = "ok"
        ms = period.get("module_scores")
        if not isinstance(ms, dict):
            return None, "module_scores_missing"
        rp = period.get("risk_payload")
        if not isinstance(rp, dict):
            _risk_block = period.get("risk")
            if isinstance(_risk_block, dict):
                rp = {
                    "fundamental": {
                        "score": _risk_block.get("score"),
                        "level": _risk_block.get("level"),
                    }
                }
            else:
                rp = {}
        ir = period.get("industry_resolution")
        if not isinstance(ir, dict):
            ir = {}
        _peer_input = {
            "status": _status.strip(),
            "metadata": {"symbol": _sym.strip()},
            "final_decision": {"final_score_canonical": float(_score)},
            "module_scores": ms,
            "risk_payload": rp,
            "industry_resolution": ir,
        }
        # Patch16: carry explicit evidence only; PeerEngine will not infer it.
        for _evidence_key in ("data_evidence", "period_identity", "source_period_identity"):
            _evidence_value = period.get(_evidence_key)
            if isinstance(_evidence_value, dict):
                _peer_input[_evidence_key] = _evidence_value
        return _peer_input, None

    def _build_session_peer_context(self, symbol):
        """app16: compute session_peer_context for one symbol.

        Uses cache keyed by sha256 fingerprint of
        _comparison_payloads. Returns None on unrecoverable error.
        """
        import hashlib as _hashlib
        payloads = getattr(self, "_comparison_payloads", None)
        if not isinstance(payloads, dict) or not payloads:
            return {
                "available": False,
                "scope": "session",
                "reason": "no_comparison_payloads",
            }
        try:
            _h = _hashlib.sha256()
            for _s in sorted(payloads.keys()):
                _h.update(str(_s).encode("utf-8"))
                _p = self._get_canonical_latest_period(payloads[_s])
                _sc = None
                if isinstance(_p, dict):
                    _fd = _p.get("final_decision")
                    if isinstance(_fd, dict):
                        _sc = _fd.get("final_score_canonical")
                    if _sc is None:
                        _hl = _p.get("headline")
                        if isinstance(_hl, dict):
                            _sc = _hl.get("final_score")
                _h.update(b"|")
                _h.update(str(_sc).encode("utf-8"))
            _fp = _h.hexdigest()[:16]
        except Exception:
            _fp = "fp_failed"
        _cache_key = ("session_peer", _fp)
        _cache = getattr(self, "_session_peer_cache", None)
        if _cache is None:
            _cache = {}
            self._session_peer_cache = _cache
        if _cache_key in _cache:
            return self._format_session_peer_for_symbol(
                _cache[_cache_key], symbol
            )
        try:
            from peer_engine import PeerEngine
        except Exception as _imp_e:
            logger.warning("app16: peer_engine import failed: %s", _imp_e)
            return {
                "available": False,
                "scope": "session",
                "reason": "peer_engine_import_failed",
            }
        _results_for_peer = []
        _rejected = []
        for _s in sorted(payloads.keys()):
            try:
                _r, _reason = self._extract_peer_input_from_period(
                    _s, payloads[_s]
                )
            except Exception as _e:
                logger.warning(
                    "app16: adapter failed for %s: %s", _s, _e
                )
                _r, _reason = None, "adapter_exception"
            if _r is not None:
                _results_for_peer.append(_r)
            else:
                _rejected.append({"symbol": str(_s), "reason": _reason})
        try:
            _engine = PeerEngine()
            _cr = _engine.compute_with_evidence(_results_for_peer)
        except Exception as _e:
            logger.error(
                "app16: PeerEngine.compute_with_evidence failed: %s", _e
            )
            return {
                "available": False,
                "scope": "session",
                "reason": "compute_failed: " + type(_e).__name__,
            }
        _ev = _cr.get("evidence") or {}
        _inp = _ev.get("inputs") or {}
        _inp["total_candidates_from_session"] = len(payloads)
        _inp["rejected"] = _rejected
        _inp["rejected_count"] = len(_rejected)
        _inp.pop("rejected_note", None)
        _ev["inputs"] = _inp
        _cache[_cache_key] = {
            "contexts": _cr.get("contexts") or {},
            "evidence": _ev,
        }
        return self._format_session_peer_for_symbol(
            _cache[_cache_key], symbol
        )

    @staticmethod
    def _format_session_peer_for_symbol(cached_data, symbol):
        """app16: format session_peer_context for one symbol."""
        contexts = cached_data.get("contexts") or {}
        evidence = cached_data.get("evidence") or {}
        ctx = contexts.get(symbol)
        if ctx is None:
            return {
                "available": False,
                "scope": "session",
                "reason": "symbol_not_in_peer_context",
                "evidence": evidence,
            }
        return {
            "available": bool(ctx.get("available")),
            "scope": "session",
            "note": (
                "peer ranking is computed within the loaded session "
                "(files in the selected comparison folder), not "
                "across the whole Tehran Stock Exchange"
            ),
            "context": ctx,
            "evidence": evidence,
        }

    def _on_comparison_row_clicked(self, symbol: str) -> None:
        """app1 (Change 1): Single-click row -> select + highlight."""
        if getattr(self, '_comparison_selected_symbol', None) == symbol:
            return
        self._comparison_selected_symbol = symbol
        try:
            self._populate_comparison_table()
        except Exception as _e:
            logger.warning("app1: row highlight repopulate failed: %s", _e)

    def _copy_single_stock_from_selection(self) -> None:
        """app1 (Change 2): "کپی تک" button handler — copies only selected stock."""
        _sym = getattr(self, '_comparison_selected_symbol', None)
        if not _sym:
            try:
                messagebox.showwarning(
                    fa("کپی تک"),
                    fa("ابتدا یک سهم را از جدول انتخاب کنید."),
                )
            except Exception:
                pass
            return
        self._copy_single_stock_summary(_sym)

    def _copy_single_stock_summary(self, symbol: str) -> None:
        """Phase B (D1/D2/D3): single-stock copy via snapshot + formatter."""
        import logging as _log
        _logger = _log.getLogger(__name__)

        _renderer_used = "snapshot_v1"
        try:
            _logger.info("PhaseB: copy single stock '%s'", symbol)
            snapshot = self._build_single_stock_comparison_snapshot(symbol)
        except Exception as e:
            _logger.error("PhaseB: snapshot failed: %s", e, exc_info=True)
            snapshot = {"_error": "snapshot_exception:" + type(e).__name__}

        if isinstance(snapshot, dict) and snapshot.get("_error"):
            _err = str(snapshot.get("_error", "unknown"))
            readable = (
                "\u26a0 \u06af\u0632\u0627\u0631\u0634 \u06a9\u067e\u06cc "
                "\u062a\u06a9 \u062a\u0648\u0644\u06cc\u062f \u0646\u0634\u062f\n"
                "\u0639\u0644\u062a: " + _err + "\n"
                "\u0646\u0645\u0627\u062f: " + str(symbol) + "\n\n"
                "\u0628\u0631\u0627\u06cc \u062f\u0631\u06cc\u0627\u0641\u062a "
                "\u062f\u0627\u062f\u0647\u060c \u0644\u0637\u0641\u0627\u064b "
                "\u0635\u0641\u062d\u0647\u0654 \u0645\u0642\u0627\u06cc\u0633\u0647 "
                "\u0631\u0627 \u0628\u0627\u0632 \u06a9\u0646\u06cc\u062f "
                "\u0648 \u062f\u0648\u0628\u0627\u0631\u0647 \u062a\u0644\u0627\u0634 "
                "\u06a9\u0646\u06cc\u062f."
            )
            _renderer_used = "snapshot_error"
        else:
            try:
                readable = self._format_single_stock_comparison_text(snapshot)
            except Exception as e:
                _logger.error("PhaseB: formatter failed: %s", e, exc_info=True)
                readable = (
                    "\u26a0 \u06af\u0632\u0627\u0631\u0634 \u06a9\u067e\u06cc "
                    "\u062a\u06a9 \u062a\u0648\u0644\u06cc\u062f \u0646\u0634\u062f\n"
                    "\u0639\u0644\u062a: formatter_exception:" + type(e).__name__ + "\n"
                    "\u0646\u0645\u0627\u062f: " + str(symbol) + "\n"
                )
                _renderer_used = "formatter_error"

        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(readable)
            self._show_comparison_status(
                fa(f"{symbol} کپی شد ({len(readable)} کاراکتر، "
                   f"{_renderer_used})")
            )
            try:
                self._show_toast(fa(f"{symbol} کپی شد"))
            except Exception as _te:
                _logger.warning("PhaseB: toast error (non-fatal): %s", _te)
            _logger.info(
                "PhaseB: copied %d chars for '%s' (renderer=%s)",
                len(readable), symbol, _renderer_used,
            )
        except Exception as e:
            _logger.error("PhaseB: clipboard failed: %s", e, exc_info=True)
            self._show_comparison_status(fa(f"خطا در کپی: {e}"))
            return

        if not (isinstance(snapshot, dict) and snapshot.get("_error")):
            try:
                self._save_analysis_summary_if_configured(symbol)
            except Exception as _se:
                _logger.warning(
                    "PhaseB: save side-effect error (non-fatal): %s", _se
                )

    def _on_comparison_trend_button(self) -> None:
        """app2: "روند سهم" button — open trend INPUT page for selected symbol.

        Behaviour change vs app1: double-click is removed entirely.
        This button navigates to the trend INPUT page (mode='trend',
        input form), pre-populated with the symbol's historical periods,
        so the user can edit values or re-run analysis.

        The trend RESULTS table (_show_trend_results) is NOT opened
        here; it is reached via "شروع تحلیل" after the user is
        satisfied with the inputs.
        """
        _sym = getattr(self, '_comparison_selected_symbol', None)
        if not _sym:
            try:
                messagebox.showwarning(
                    fa("روند سهم"),
                    fa("ابتدا یک سهم را از جدول انتخاب کنید."),
                )
            except Exception:
                pass
            return

        _payloads = getattr(self, '_comparison_payloads', {}) or {}
        _payload = _payloads.get(_sym)
        if not isinstance(_payload, dict):
            try:
                messagebox.showerror(
                    fa("روند سهم"),
                    fa(f"داده روند برای {_sym} یافت نشد."),
                )
            except Exception:
                pass
            return

        _periods = _payload.get('periods') or []
        if not isinstance(_periods, list) or not _periods:
            try:
                messagebox.showerror(
                    fa("روند سهم"),
                    fa(f"دوره‌ای برای {_sym} یافت نشد."),
                )
            except Exception:
                pass
            return

        # Build _apply_loaded_trend_periods-compatible rows.
        # Each trend_ai period is a Mode+ dict with 'period' and
        # 'key_metrics' (raw input snapshot from _build_stock_input_snapshot).
        _built = []
        for _p in _periods:
            if not isinstance(_p, dict):
                continue
            _pname = _p.get('period') or ''
            # app_F22g (2026-11-09): reject non-M period labels.
            # W/O can no longer reach _built. Skip (don't rename):
            # comparison payload is per-symbol history; a corrupt
            # period label is a data issue, not a rename opportunity.
            if not re.match(r'^M[1-9]\d{0,2}$',
                            str(_pname).strip().upper()):
                logger.warning(
                    "app_F22g: skip non-M period %r for %s",
                    _pname, _sym,
                )
                continue
            _km = _p.get('key_metrics') or {}
            if not isinstance(_km, dict):
                _km = {}
            # app4: metadata fallback for date fields
            _md4 = _p.get('metadata') or {}
            if not isinstance(_md4, dict):
                _md4 = {}
            _row = {
                '_period_type': 'monthly',
                '_period_name': _pname,
                'symbol': _sym,
            }
            for _k, _v in _km.items():
                if _v is not None:
                    _row[_k] = _v
            # app4: analysis_date fallback
            if not _row.get('analysis_date'):
                _ad4 = _md4.get('analysis_date')
                if isinstance(_ad4, str) and _ad4.strip():
                    _row['analysis_date'] = _ad4.strip()
            # app4: last_update fallback (only if present in metadata)
            if not _row.get('last_update'):
                _lu4 = _md4.get('last_update')
                if isinstance(_lu4, str) and _lu4.strip():
                    _row['last_update'] = _lu4.strip()
            # app4: industry from industry_resolution (source-agnostic;
            # industry_key is the user-entered name, independent of
            # whether the profile was used in scoring).
            if not _row.get('industry'):
                _ir4 = _p.get('industry_resolution') or {}
                if isinstance(_ir4, dict):
                    _ikey4 = _ir4.get('industry_key')
                    if isinstance(_ikey4, str) and _ikey4.strip():
                        _row['industry'] = _ikey4.strip()
            _built.append(_row)

        if not _built:
            try:
                messagebox.showerror(
                    fa("روند سهم"),
                    fa(f"داده معتبری برای {_sym} یافت نشد."),
                )
            except Exception:
                pass
            return

        try:
            # app2: force a fresh trend input page regardless of prior mode.
            # We bypass _set_mode() because it short-circuits when the
            # current mode already equals 'trend'; the comparison view
            # may have been entered from trend mode, so the old tab
            # state is stale and must be reset explicitly.
            self.mode.set('trend')
            self._orientation_locked = False
            self.n_stocks.set(1)
            self.period_defs = [{'name': 'M1', 'type': 'monthly'}]
            self.m_counter = 1
            self.trend_data_backup = None
            self._build_input()
            # Then load the selected symbol's historical periods into tabs.
            self._apply_loaded_trend_periods(_built)
            try:
                self._show_toast(
                    fa(f"روند {_sym} بارگذاری شد ({len(_built)} دوره)"),
                    kind="success",
                )
            except Exception:
                pass
        except Exception as _e:
            logger.error(
                "app2: trend navigation failed: %s", _e,
                exc_info=True,
            )
            try:
                messagebox.showerror(
                    fa("خطا"),
                    fa(f"خطا در بارگذاری روند: {_e}"),
                )
            except Exception:
                pass

    def _on_trend_double_click(self, event, sym, results, tree):
        """app23: Double-click روی بدنهٔ جدول روند → کپی Trend JSON کامل."""
        item = tree.identify_row(event.y)
        if not item:
            return
        column = tree.identify_column(event.x)
        if column in ("#6", "#7"):
            return
        mode_plus = self._extract_trend_mode_plus(results)
        if not mode_plus:
            self._show_comparison_status(fa("داده‌ای برای کپی موجود نیست."))
            return
        self._copy_trend_json(sym, mode_plus, source="trend_table_double_click")

    def _format_comparison_summary_text(self, symbol: str, summary: dict) -> str:
        """
        تولید متن خوانا از Comparison Summary یک سهم.

        FIX-RANK-001: نمایش rank / universe واقعی
        FIX-RANK-004: افزودن مسیر رتبه
        """
        ov = summary.get('overview') or {}
        stock = summary.get('stock') or {}
        lines = []

        lines.append(f"═══ {symbol} — Comparison Summary ═══")
        lines.append("")

        latest = stock.get('latest') or {}
        stars = latest.get('stars') or 0
        stars_disp = "★" * stars + "☆" * (5 - stars) if isinstance(stars, int) else "—"

        lines.append(f"آخرین امتیاز: {latest.get('score', '—')}")

        rank = latest.get('rank_in_session') if latest.get('rank_in_session') is not None else latest.get('rank')
        universe = latest.get('rank_universe')
        if rank is not None and universe:
            lines.append(f"رتبه: {rank} / {universe}")
        elif rank is not None:
            lines.append(f"رتبه: {rank}")
        else:
            lines.append(f"رتبه: —")

        lines.append(f"ستاره: {stars_disp}")
        lines.append(f"توصیه: {latest.get('recommendation') or '—'}")
        lines.append(f"Gate: {latest.get('gate') or '—'}")

        # PATCH-APP2 + app4: vs_index section with metadata disclosure
        try:
            if hasattr(self, '_index_comp'):
                _vs_dict = None
                try:
                    _vs_dict = self._get_vs_index_dict(symbol)
                except Exception:
                    _vs_dict = None
                _vs_txt, _vs_bg = self._render_vs_index(symbol)
                if _vs_txt and _vs_txt != '—':
                    lines.append(f"نسبت به شاخص: {_vs_txt}")
                if isinstance(_vs_dict, dict) and _vs_dict.get('available'):
                    _sm = _vs_dict.get('source_meta') or {}
                    if isinstance(_sm, dict):
                        _method = _sm.get('method') or 'unknown'
                        _basis = _sm.get('basis') or 'unknown'
                        _benchmark = _sm.get('benchmark') or 'unknown'
                        lines.append(
                            f"  روش: {_method} | مبنا: {_basis} | شاخص: {_benchmark}"
                        )
                    _mw = _vs_dict.get('metadata_warning')
                    if _mw:
                        lines.append(f"  هشدار فراداده: {_mw}")
                    _dwarn = _vs_dict.get('warning')
                    if _dwarn:
                        lines.append(f"  هشدار داده: {_dwarn}")
                    _trust = _vs_dict.get('trust_level')
                    if _trust == 'suspected':
                        lines.append("  اعتبار آلفا: مشکوک — فقط تشخیصی")
                    elif _trust == 'verified':
                        lines.append("  اعتبار آلفا: تأییدشده")
                    elif _trust == 'unverified':
                        lines.append("  اعتبار آلفا: تأییدنشده")
        except Exception:
            pass

        trend = stock.get('trend') or {}
        tmap = {
            'up': '▲ بهبود', 'down': '▼ افت', 'stable': '► پایدار',
            'single_period': '— تک‌دوره', 'unknown': '؟',
        }
        tlabel = tmap.get(trend.get('direction'), '?')
        delta = trend.get('delta')
        frm = trend.get('from')
        to = trend.get('to')
        if delta is not None:
            lines.append(f"روند امتیاز: {tlabel} (Δ={delta:+}, از {frm} به {to})")
        else:
            lines.append(f"روند امتیاز: {tlabel}")

        # bt_16: business_performance_trend + rank_trajectory display
        try:
            _payloads_bt = getattr(self, '_comparison_payloads', {}) or {}
            _trend_ai = _payloads_bt.get(symbol) or {}
            if isinstance(_trend_ai, dict):
                _bt_copy = _trend_ai.get('business_performance_trend') or {}
                _tj_copy = _trend_ai.get('rank_trajectory') or {}
                if _bt_copy or _tj_copy:
                    lines.append("")
                    lines.append("─── روند (تفکیک دو مفهوم) ───")
                    if _tj_copy:
                        _tj_s = _tj_copy.get('score')
                        _tj_p = _tj_copy.get('pattern') or '—'
                        lines.append(
                            "  مسیر رتبه (نسبی): " + str(_tj_p) +
                            (" | امتیاز: " + str(_tj_s) if _tj_s is not None else "")
                        )
                    if _bt_copy:
                        _bt_st = _bt_copy.get('status', '?')
                        _bt_sc = _bt_copy.get('score')
                        _bt_dr = _bt_copy.get('direction', '?')
                        if _bt_st == 'computed' and _bt_sc is not None:
                            _ar = {"improving": "▲",
                                   "weakening": "▼",
                                   "neutral": "►"}.get(_bt_dr, "?")
                            lines.append(
                                "  روند (مطلق): {:.1f} {}".format(_bt_sc, _ar)
                            )
                        elif _bt_st == 'temporal_invalid':
                            lines.append(
                                "  روند (مطلق): ⚠ نامعتبر"
                            )
                        else:
                            lines.append("  روند (مطلق): " + str(_bt_st))
                    lines.append(
                        "  (تشخیصی — بدون اثر روی final_score)"
                    )
        except Exception:
            pass

        # app61: v3.2 trend display in single-copy text
        try:
            import business_trend_score_v3_2 as _v32_copy
            _trend_data_v32 = getattr(self, '_comparison_trend_data', None) or []
            for _s32, _p32 in _trend_data_v32:
                if _s32 == symbol and isinstance(_p32, list) and len(_p32) >= 1:
                    _v32_res = _v32_copy.compute_business_trend(_p32, symbol=symbol)
                    _v32_status = _v32_res.get("status")
                    _v32_score = _v32_res.get("trend_score")
                    _v32_tstat = _v32_res.get("temporal_status")
                    _v32_cov = (_v32_res.get("coverage") or {}).get("metric_coverage", 0) or 0
                    lines.append("")
                    lines.append("─── روند v3.2 (آزمایشی) ───")
                    if _v32_status == "computed" and _v32_score is not None:
                        if _v32_score >= 60:
                            _v32_arrow = "▲"
                        elif _v32_score >= 40:
                            _v32_arrow = "►"
                        else:
                            _v32_arrow = "▼"
                        lines.append(
                            "  امتیاز روند: {:.1f} {} | پوشش: {:.0%} | وضعیت زمانی: {}".format(
                                _v32_score, _v32_arrow, _v32_cov,
                                _v32_tstat or "unknown"
                            )
                        )
                    elif _v32_status == "temporal_invalid":
                        lines.append("  ⚠ نامعتبر (temporal_invalid) — بدون امتیاز")
                    else:
                        lines.append("  وضعیت: {}".format(_v32_status or "unknown"))
                    lines.append("  (تشخیصی — بدون اثر روی final_score)")
                    break
        except Exception:
            pass

        # app14: restricted gate warning in text summary
        _gate14s = getattr(self, '_comparison_gate', None)
        _gate14s_status = ((_gate14s or {}).get('status')
                           if isinstance(_gate14s, dict) else None)
        if _gate14s_status in ('RESTRICTED', 'UNKNOWN'):
            _axes14 = getattr(self, '_comparison_restricted_axes', []) or []
            # app5: robust fallback when restricted_axes is empty
            if _axes14:
                _axes14_str = ', '.join(str(a) for a in _axes14[:3])
            else:
                _reason5 = (_gate14s or {}).get('reason') if isinstance(_gate14s, dict) else None
                if _reason5:
                    _axes14_str = f'({_reason5})'
                else:
                    _all_axes5 = (_gate14s or {}).get('axes') if isinstance(_gate14s, dict) else None
                    _non_valid5 = []
                    if isinstance(_all_axes5, dict):
                        for _k5, _v5 in _all_axes5.items():
                            _s5 = _v5.get('status') if isinstance(_v5, dict) else None
                            if _s5 not in ('VALID', None):
                                _non_valid5.append(str(_k5))
                    if _non_valid5:
                        _axes14_str = 'غیر-VALID: ' + ', '.join(_non_valid5[:5])
                    else:
                        _axes14_str = 'نامشخص — به FIS_COMPARISON_GATE_DEBUG.json مراجعه کنید'
            lines.append(
                f"  ⚠ رتبه‌بندی تحت محدودیت ({_gate14s_status}): محورهای محدود={_axes14_str}"
            )

        # ✅ FIX-RANK-004: افزودن مسیر رتبه
        try:
            traj = self._compute_rank_trajectory(symbol)
            if traj.get('score') is not None:
                interp = traj.get('interpretation', '')
                suffix_map = {
                    'direction_only': ' (فقط جهت)',
                    'direction_with_hint': ' (جهت + اشاره)',
                    'direction_and_consistency': ' (جهت + پایداری)',
                }
                suffix = suffix_map.get(interp, '')
                n_obs = traj.get('n_obs', 0)
                _line = (
                    f"مسیر رتبه: {traj['pattern']} | "
                    f"{int(traj['score'])} (n={n_obs}){suffix}"
                )
                if traj.get('churn_warning'):
                    _ch = traj.get('universe_churn', 0.0)
                    _thr = traj.get('churn_threshold', 0.3)
                    _line += f" | churn={_ch:.2f}>{_thr:.2f}"
                    # app5b: churn direction depends on _ov(i) semantics
                    # (per-symbol offset, not absolute time). Symbols with
                    # shorter history show up as 'added' at earlier slots,
                    # not as 'removed' at later. Show BOTH sets honestly.
                    _rm5 = traj.get('churn_removed_symbols') or []
                    _add5 = traj.get('churn_added_symbols') or []
                    _uneven5 = sorted(set(_rm5) | set(_add5))
                    if _uneven5:
                        _line += " (دوره ناقص: " + ", ".join(_uneven5[:5]) + ")"
                lines.append(_line)
            elif traj.get('interpretation') == 'universe_churn':
                # app72: explain why trajectory is hidden
                _ch = traj.get('universe_churn', 0.0)
                _thr = traj.get('churn_threshold', 0.3)
                lines.append(
                    f"مسیر رتبه: محاسبه‌نشده "
                    f"(universe_churn={_ch:.2f} > {_thr:.2f})"
                )
            elif traj.get('interpretation') == 'insufficient_data':
                _n = traj.get('n_obs', 0)
                lines.append(f"مسیر رتبه: داده ناکافی (n={_n})")
        except Exception as _e:
            logger.debug("trajectory for text failed: %s", _e)

        lines.append("")

        periods = stock.get('periods') or {}
        period_order = (ov or {}).get('period_order') or []
        for pname in period_order:
            p = periods.get(pname)
            if not isinstance(p, dict):
                continue
            lines.append(f"═══ {pname} ═══")

            p_rank = p.get('rank_in_session') if p.get('rank_in_session') is not None else p.get('rank')
            p_universe = p.get('rank_universe')
            if p_rank is not None and p_universe:
                rank_str = f"{p_rank}/{p_universe}"
            elif p_rank is not None:
                rank_str = str(p_rank)
            else:
                rank_str = '—'

            lines.append(
                f"  امتیاز: {p.get('score', '—')} | "
                f"رتبه: {rank_str} | "
                f"ستاره: {p.get('stars', '—')}"
            )
            lines.append(
                f"  توصیه: {p.get('recommendation') or '—'} | "
                f"Gate: {p.get('gate') or '—'}"
            )
            rlvl = p.get('risk_level') or '—'
            rscr = p.get('risk_score')
            lines.append(f"  ریسک: {rlvl}" + (f" ({rscr})" if rscr is not None else ""))

            ms = p.get('module_scores') or {}
            parts = []
            for mod in ('profitability', 'growth', 'valuation',
                        'financial_health', 'momentum'):
                m = ms.get(mod) or {}
                s = m.get('score')
                if isinstance(s, (int, float)):
                    short = {'profitability':'prof', 'growth':'grow',
                             'valuation':'val', 'financial_health':'fh',
                             'momentum':'mom'}.get(mod, mod)
                    parts.append(f"{short}={s:.1f}")
            if parts:
                lines.append(f"  ماژول: {' | '.join(parts)}")

            tp = p.get('top_positive_drivers') or []
            if tp:
                _mod_short = {'profitability':'prof', 'growth':'grow',
                              'valuation':'val', 'financial_health':'fh',
                              'momentum':'mom'}
                tp_parts = []
                for d in tp:
                    if not isinstance(d, dict):
                        continue
                    mod = _mod_short.get(d.get('module'), d.get('module') or '?')
                    fid = d.get('id') or '?'
                    imp = d.get('impact')
                    if isinstance(imp, (int, float)):
                        tp_parts.append(f"{mod}.{fid} ({imp:+.1f})")
                    else:
                        tp_parts.append(f"{mod}.{fid}")
                if tp_parts:
                    lines.append(f"  ↑ برترین محرک: {' · '.join(tp_parts)}")

            tn = p.get('top_negative_drivers') or []
            if tn:
                _mod_short = {'profitability':'prof', 'growth':'grow',
                              'valuation':'val', 'financial_health':'fh',
                              'momentum':'mom'}
                tn_parts = []
                for d in tn:
                    if not isinstance(d, dict):
                        continue
                    mod = _mod_short.get(d.get('module'), d.get('module') or '?')
                    fid = d.get('id') or '?'
                    imp = d.get('impact')
                    if isinstance(imp, (int, float)):
                        tn_parts.append(f"{mod}.{fid} ({imp:+.1f})")
                    else:
                        tn_parts.append(f"{mod}.{fid}")
                if tn_parts:
                    lines.append(f"  ↓ ضعیف‌ترین: {' · '.join(tn_parts)}")

            kr = p.get('key_risks') or []
            if kr:
                for r in kr[:2]:
                    if isinstance(r, str):
                        lines.append(f"  ⚠ ریسک کلیدی: {r[:80]}")

            pc = p.get('peer_context')
            _pc_ov = (pc.get('overall') or {}) if isinstance(pc, dict) else {}
            _pc_rank = _pc_ov.get('rank_in_session') if _pc_ov.get('rank_in_session') is not None else _pc_ov.get('rank')
            if _pc_rank is not None:
                pct = _pc_ov.get('percentile')
                pct_str = f"{pct*100:.0f}٪" if isinstance(pct, (int, float)) else "?"
                lines.append(f"  ⇔ رتبه همتا: {_pc_rank} (صدک {pct_str})")

            re_ = p.get('real_economics') or {}
            re_parts = []
            for k, label in [('roe_real', 'ROE'), ('real_roa', 'ROA'),
                              ('real_revenue_growth_3m', 'رشد۳م'),
                              ('real_revenue_growth_9m', 'رشد۹م')]:
                v = re_.get(k)
                if isinstance(v, (int, float)):
                    _pct_str = format_ratio_pct(v, digits=1, signed=True)
                    if _pct_str is not None:
                        re_parts.append(f"{label}={_pct_str}")
            if re_parts:
                lines.append(f"  ₹ اقتصاد واقعی: {' | '.join(re_parts)}")

            br = p.get('breadth') or {}
            if br.get('score') is not None:
                lines.append(
                    f"  ⚖ توازن: {br.get('score')} "
                    f"({br.get('modules_above_60', '?')}/۵ ماژول بالای ۶۰) "
                    f"— {br.get('description') or ''}"
                )

            fl = p.get('flags_summary') or {}
            if fl.get('total', 0) > 0:
                fp = []
                if fl.get('critical'): fp.append(f"بحرانی={fl['critical']}")
                if fl.get('major'): fp.append(f"مهم={fl['major']}")
                if fl.get('minor'): fp.append(f"جزئی={fl['minor']}")
                if fl.get('diagnostic'): fp.append(f"تشخیصی={fl['diagnostic']}")
                if fp:
                    lines.append(f"  ♦ پرچم‌ها: {' | '.join(fp)}")

            inv = p.get('investment_profile') or {}
            inv_parts = []
            for k, label in [('fundamental_quality', 'بنیادی'),
                              ('growth_quality', 'رشد'),
                              ('valuation_attractiveness', 'ارزش'),
                              ('financial_strength', 'مالی'),
                              ('momentum_strength', 'مومنتوم')]:
                v = inv.get(k)
                if isinstance(v, (int, float)):
                    inv_parts.append(f"{label}={v:.0f}")
            if inv_parts:
                lines.append(f"  ◆ پروفایل: {' | '.join(inv_parts)}")

            dd = p.get('decision_details') or {}
            lr = dd.get('limiting_reasons') or []
            if lr:
                lines.append(f"  ▸ محدودکننده: {' · '.join(str(x)[:40] for x in lr[:2])}")

            lines.append("")

        return "\n".join(lines)

    def _build_single_comparison_summary(self, summary: dict, symbol: str):
        """ساخت summary تک‌سهم برای فرمت متن (مشترک بین دابل‌کلیک و کپی همه)."""
        if not isinstance(summary, dict):
            return None
        for s in (summary.get('stocks') or []):
            if isinstance(s, dict) and s.get('symbol') == symbol:
                return {
                    'schema_version': summary.get('schema_version'),
                    'report_type': 'comparison_summary_single',
                    'generated_at': summary.get('generated_at'),
                    'overview': summary.get('overview'),
                    'stock': s,
                }
        return None

    def _copy_comparison_summary(self):
        """کپی همهٔ سهم‌های مقایسه به‌صورت متن خوانا."""
        import logging as _log
        _logger = _log.getLogger(__name__)

        try:
            summary = self._build_comparison_summary()
        except Exception as e:
            _logger.error(
                "کپی همه: _build_comparison_summary failed: %s", e, exc_info=True
            )
            messagebox.showerror(fa("خطا"), fa(f"ساخت خلاصه مقایسه ناموفق: {e}"))
            return

        if not summary:
            messagebox.showwarning(fa("هشدار"), fa("داده مقایسه‌ای وجود ندارد."))
            return

        stocks = summary.get('stocks') or []
        if not stocks:
            messagebox.showwarning(fa("هشدار"), fa("سهمی برای کپی یافت نشد."))
            return

        parts = []
        failed = []
        for stock in stocks:
            if not isinstance(stock, dict):
                continue
            symbol = stock.get('symbol')
            if not symbol:
                continue

            single_summary = self._build_single_comparison_summary(summary, symbol)
            if single_summary is None:
                failed.append(symbol)
                continue

            try:
                text = self._format_comparison_summary_text(symbol, single_summary)
                parts.append(text)
            except Exception as e:
                _logger.error(
                    "کپی همه: format failed for '%s': %s", symbol, e, exc_info=True
                )
                failed.append(symbol)

        if not parts:
            messagebox.showwarning(fa("هشدار"), fa("متنی برای کپی تولید نشد."))
            return

        separator = "\n\n" + ("═" * 60) + "\n\n"
        combined = separator.join(parts)

        self.root.clipboard_clear()
        self.root.clipboard_append(combined)

        n_stocks = len(parts)
        n_chars = len(combined)
        msg = f"خلاصه {n_stocks} سهم کپی شد ({n_chars} کاراکتر)."
        if failed:
            msg += f"\nناموفق: {', '.join(failed)}"

        messagebox.showinfo(fa("کپی"), fa(msg))
        try:
            self._show_comparison_status(fa(f"{n_stocks} سهم کپی شد"))
        except Exception:
            pass

    # app85c: removed dead method _show_comparison_summary_popup() — no real callers found

    # ========================================================================
    # Helpers
    # ========================================================================
    # UNUSED -- see O-42/Q4-2026-10-18
    def _set_entry_value(self, ent, value):
        try:
            ent.configure(state='normal')
            ent.delete(0, tk.END)
            ent.insert(0, str(value))
        except Exception:
            pass

    # F-GD1 FIX (audit-2026-09-30): DisplayMixin._restore_trend_data
    # was removed because it shadowed FISAppCore._restore_trend_data
    # in FISApp's MRO (FISApp -> AnalysisMixin -> DisplayMixin ->
    # FISAppCore). The shadowing version did NOT sync `state.data`
    # or `state.fresh_fields`, causing downstream freshness
    # misclassification (3 fields wrongly marked fresh — see
    # appR3b.py for live reproduction).
    #
    # The correct implementation now lives in FISAppCore (gui_core.py)
    # and uses TabManager._populate_tab, which properly syncs state.
    #
    # Do NOT re-add this method here. If DisplayMixin needs to
    # extend behavior, call `super()._restore_trend_data(backup)`
    # instead of reimplementing.
