# metric_registry.py (v1.0.0 – Canonical Metric Registry for FIS Trend)
"""
app200: Canonical Metric Registry for FIS.

Single source of truth for:
  - metric direction (higher_better / lower_better / neutral / contextual)
  - metric category
  - metric unit

Consumers:
  - gui_display._build_pairwise_deltas
  - narrative_engine (مستقلاً یا از طریق adapter)

Boundary contract:
  This module is DATA. It contains no scoring logic.
  Direction alone does NOT imply economic verdict.
"""

MODULE_VERSION = "v1.2.0"  # app3b: + metric_definition (A-03)
SCHEMA_VERSION = "metric_registry/v1"


# app200: 45 analytical fields (comparable numeric parameters)
METRIC_REGISTRY = {
    # --- Valuation (6) ---
    "pe":                        {"direction": "lower_better",  "category": "valuation",       "unit": "ratio"},
    "pe_industry":               {"direction": "neutral",       "category": "valuation",       "unit": "ratio"},
    "pb":                        {"direction": "lower_better",  "category": "valuation",       "unit": "ratio"},
    "ps_ratio":                  {"direction": "lower_better",  "category": "valuation",       "unit": "ratio"},
    "ev_ebit":                   {"direction": "lower_better",  "category": "valuation",       "unit": "ratio"},
    "p_fcf_company":             {"direction": "lower_better",  "category": "valuation",       "unit": "ratio"},

    # --- Profitability (7) ---
    "roe":                       {"direction": "higher_better", "category": "profitability",   "unit": "ratio"},
    "roa":                       {"direction": "higher_better", "category": "profitability",   "unit": "ratio"},
    "gross_margin_ttm":          {"direction": "higher_better", "category": "profitability",   "unit": "percent"},
    "ttm_operating_margin":      {"direction": "higher_better", "category": "profitability",   "unit": "percent"},
    "net_margin_ttm":            {"direction": "higher_better", "category": "profitability",   "unit": "percent"},
    "operating_margin_q":        {"direction": "higher_better", "category": "profitability",   "unit": "percent"},
    "net_margin_q":              {"direction": "higher_better", "category": "profitability",   "unit": "percent"},

    # --- Financial Health (3) ---
    "debt_to_asset":             {"direction": "lower_better",  "category": "financial_health","unit": "percent"},
    "interest_coverage_ratio":   {"direction": "higher_better", "category": "financial_health","unit": "ratio"},
    "debt_to_equity":            {"direction": "lower_better",  "category": "financial_health","unit": "ratio"},

    # --- Cash Flow (3) ---
    "operating_cash_to_revenue": {"direction": "higher_better", "category": "cashflow",        "unit": "ratio"},
    "operating_cash_flow":       {"direction": "contextual",    "category": "cashflow",        "unit": "billion_toman"},
    "revenue_quarterly":         {"direction": "contextual",    "category": "cashflow",        "unit": "billion_toman"},

    # --- Growth - income (4) ---
    "revenue_growth_1m":         {"direction": "higher_better", "category": "growth",          "unit": "percent"},
    "revenue_growth_3m":         {"direction": "higher_better", "category": "growth",          "unit": "percent"},
    "revenue_growth_5m":         {"direction": "higher_better", "category": "growth",          "unit": "percent"},
    "revenue_growth_9m":         {"direction": "higher_better", "category": "growth",          "unit": "percent"},

    # --- Growth - operational (15) ---
    "prod_growth_1":             {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "prod_growth_2":             {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "prod_growth_3":             {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "prod_growth_4":             {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "prod_growth_5":             {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "sales_vol_growth_1":        {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "sales_vol_growth_2":        {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "sales_vol_growth_3":        {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "sales_vol_growth_4":        {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "sales_vol_growth_5":        {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "rev_growth_1":              {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "rev_growth_2":              {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "rev_growth_3":              {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "rev_growth_4":              {"direction": "higher_better", "category": "growth_operational","unit": "percent"},
    "rev_growth_5":              {"direction": "higher_better", "category": "growth_operational","unit": "percent"},

    # --- Momentum (4) ---
    "momentum_1m":               {"direction": "higher_better", "category": "momentum",        "unit": "percent"},
    "momentum_3m":               {"direction": "higher_better", "category": "momentum",        "unit": "percent"},
    "momentum_6m":               {"direction": "higher_better", "category": "momentum",        "unit": "percent"},
    "momentum_12m":              {"direction": "higher_better", "category": "momentum",        "unit": "percent"},

    # --- Absolute (3) ---
    "price":                     {"direction": "neutral",       "category": "absolute",        "unit": "toman"},
    "eps":                       {"direction": "higher_better", "category": "absolute",        "unit": "toman"},
    "dps":                       {"direction": "higher_better", "category": "absolute",        "unit": "toman"},
}

# =====================================================================
# bt_04 Phase 3 (2026-11-04): Trend metadata enrichment
# =====================================================================
# Adds 6 attributes per metric:
#   trend_group, trend_importance, materiality_rule,
#   correlation_group, trend_eligible, real_or_nominal
#
# Contract: BUSINESS_TREND_FLAGS_CONTRACT.json v0.1.1-DRAFT
# Status:   PROVISIONAL — all importance/materiality require calibration.
#
# Design:
#   - METRIC_REGISTRY unchanged (only augmented)
#   - _METRIC_TREND_METADATA holds the trend-specific fields
#   - _apply_trend_metadata() merges them (raises on key collision)
# =====================================================================

_CATEGORY_TO_TREND_GROUP = {
    "valuation":           "valuation",
    "profitability":       "profitability",
    "financial_health":    "financial_strength",
    "cashflow":            "cashflow",
    "growth":              "operational_growth",
    "growth_operational":  "operational_growth",
    "momentum":            "momentum",
    "absolute":            "contextual",
}

_GROUP_DEFAULTS = {
    "valuation": {
        "trend_importance": "low",
        "materiality_rule": {"type": "absolute", "value": 0.05,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "trend_eligible": False,
        "real_or_nominal": "ratio",
    },
    "profitability": {
        "trend_importance": "high",
        "materiality_rule": {"type": "absolute", "value": 0.03,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "trend_eligible": True,
        "real_or_nominal": "ratio",
    },
    "financial_strength": {
        "trend_importance": "high",
        "materiality_rule": {"type": "absolute", "value": 0.02,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "trend_eligible": True,
        "real_or_nominal": "ratio",
    },
    "cashflow": {
        "trend_importance": "high",
        "materiality_rule": {"type": "absolute", "value": 0.02,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "trend_eligible": True,
        "real_or_nominal": "ratio",
    },
    "operational_growth": {
        "trend_importance": "high",
        "materiality_rule": {"type": "absolute", "value": 0.05,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "trend_eligible": True,
        "real_or_nominal": "nominal",
    },
    "momentum": {
        "trend_importance": "low",
        "materiality_rule": {"type": "not_applicable", "status": "NA"},
        "trend_eligible": False,
        "real_or_nominal": "ratio",
    },
    "contextual": {
        "trend_importance": "low",
        "materiality_rule": {"type": "not_applicable", "status": "NA"},
        "trend_eligible": False,
        "real_or_nominal": "na",
    },
}

_METRIC_OVERRIDES = {
    # ── Profitability ──
    "roe": {
        "trend_importance": "very_high",
        "materiality_rule": {"type": "sigma", "value": 2.0, "status": "PROVISIONAL"},
        "correlation_group": "profitability_roe_group",
    },
    "roa": {
        "correlation_group": "profitability_roa_group",
    },
    "gross_margin_ttm": {
        "trend_importance": "very_high",
        "correlation_group": "margin_ttm_group",
        "real_or_nominal": "percent",
    },
    "ttm_operating_margin": {
        "trend_importance": "very_high",
        "correlation_group": "margin_ttm_group",
        "real_or_nominal": "percent",
    },
    "net_margin_ttm": {
        "trend_importance": "very_high",
        "correlation_group": "margin_ttm_group",
        "real_or_nominal": "percent",
    },
    "operating_margin_q": {
        "materiality_rule": {"type": "absolute", "value": 0.04,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "correlation_group": "margin_q_group",
        "real_or_nominal": "percent",
    },
    "net_margin_q": {
        "materiality_rule": {"type": "absolute", "value": 0.04,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "correlation_group": "margin_q_group",
        "real_or_nominal": "percent",
    },
    # ── Financial strength ──
    "debt_to_asset": {
        "trend_importance": "very_high",
        "correlation_group": "leverage_group",
    },
    "interest_coverage_ratio": {
        "materiality_rule": {"type": "relative", "value": 0.15,
                             "status": "PROVISIONAL",
                             "note": "relative to |prior|; min_abs_floor required"},
        "correlation_group": "coverage_group",
    },
    "debt_to_equity": {
        "trend_importance": "medium",
        "materiality_rule": {"type": "absolute", "value": 0.05,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "trend_eligible": False,
        "correlation_group": "leverage_group",
    },
    # ── Cashflow ──
    "operating_cash_to_revenue": {
        "trend_importance": "very_high",
        "correlation_group": "cfo_group",
    },
    "operating_cash_flow": {
        "materiality_rule": {"type": "sigma", "value": 2.0, "status": "PROVISIONAL"},
        "correlation_group": "cfo_group",
        "real_or_nominal": "absolute",
    },
    "revenue_quarterly": {
        "trend_group": "contextual",
        "trend_importance": "low",
        "materiality_rule": {"type": "not_applicable", "status": "NA"},
        "trend_eligible": False,
        "correlation_group": "revenue_context_group",
        "real_or_nominal": "absolute",
    },
    # ── Revenue growth horizons ──
    "revenue_growth_1m": {
        "trend_importance": "very_high",
        "correlation_group": "revenue_growth_group",
    },
    "revenue_growth_3m": {
        "trend_importance": "very_high",
        "materiality_rule": {"type": "absolute", "value": 0.03,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "correlation_group": "revenue_growth_group",
    },
    "revenue_growth_5m": {
        "materiality_rule": {"type": "absolute", "value": 0.03,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "correlation_group": "revenue_growth_group",
    },
    "revenue_growth_9m": {
        "trend_importance": "very_high",
        "materiality_rule": {"type": "absolute", "value": 0.02,
                             "unit": "canonical", "status": "PROVISIONAL"},
        "correlation_group": "revenue_growth_group",
    },
    # ── Operational growth families (generated) ──
    **{
        "prod_growth_{}".format(i): {
            "materiality_rule": {"type": "sigma", "value": 2.0,
                                 "status": "PROVISIONAL"},
            "correlation_group": "prod_growth_group",
            "real_or_nominal": "physical",
        } for i in range(1, 6)
    },
    **{
        "sales_vol_growth_{}".format(i): {
            "materiality_rule": {"type": "sigma", "value": 2.0,
                                 "status": "PROVISIONAL"},
            "correlation_group": "sales_vol_growth_group",
            "real_or_nominal": "physical",
        } for i in range(1, 6)
    },
    **{
        "rev_growth_{}".format(i): {
            "trend_importance": "very_high",
            "materiality_rule": {"type": "sigma", "value": 2.0,
                                 "status": "PROVISIONAL"},
            # C-07: rev_growth_* and revenue_growth_*m are same signal
            # (rev_growth_5 == revenue_growth_1m — PROOF-3 Phase 1)
            "correlation_group": "revenue_growth_group",
        } for i in range(1, 6)
    },
    # ── Contextual (absolute toman) ──
    "eps": {
        "trend_importance": "medium",
        "materiality_rule": {"type": "sigma", "value": 2.0, "status": "PROVISIONAL"},
        "correlation_group": "context_eps_group",
        "real_or_nominal": "absolute",
    },
    "dps": {
        "trend_importance": "medium",
        "materiality_rule": {"type": "relative", "value": 0.10,
                             "status": "PROVISIONAL",
                             "note": "relative to |prior|; min_abs_floor required"},
        "correlation_group": "context_dps_group",
        "real_or_nominal": "absolute",
    },
    "price": {
        "correlation_group": "context_price_group",
        "real_or_nominal": "absolute",
    },
}

# Build the final metadata dict at import time
_METRIC_TREND_METADATA = {}
for _m, _v in METRIC_REGISTRY.items():
    _cat = _v.get("category")
    _grp = _CATEGORY_TO_TREND_GROUP.get(_cat)
    if _grp is None:
        continue
    _base = dict(_GROUP_DEFAULTS.get(_grp, {}))
    _base["trend_group"] = _grp
    _base["correlation_group"] = _grp + "_default_group"
    _base.update(_METRIC_OVERRIDES.get(_m, {}))
    _METRIC_TREND_METADATA[_m] = _base

_STRICT_TREND_METADATA = True

def _apply_trend_metadata():
    """Merge trend metadata into METRIC_REGISTRY. Raises on key collision."""
    for _m, _meta in _METRIC_TREND_METADATA.items():
        if _m not in METRIC_REGISTRY:
            continue
        if _STRICT_TREND_METADATA:
            for _k in _meta:
                if _k in METRIC_REGISTRY[_m]:
                    raise ValueError(
                        "bt_04 collision: metric {!r} already has key {!r}. "
                        "Trend metadata must be additive.".format(_m, _k)
                    )
        METRIC_REGISTRY[_m].update(_meta)

_apply_trend_metadata()

# =====================================================================
# app3b / A-03: metric_definition metadata (accounting definition versioning)
# =====================================================================
# Roadmap A-03: version the ACCOUNTING DEFINITION of each metric so that
# a change in "what does roe mean" is distinguishable from a change in
# "what is the value of roe". Covers 12 FAMILIES metrics (Phase 1 scope).
#
# 6 fields per metric:
#   metric_id            : metric name (== key)
#   definition_version   : semantic version of THIS definition (bump when
#                          accounting_basis / period_basis / unit changes)
#   accounting_basis     : what the number means (enum, see below)
#   period_basis         : what time span it covers (enum, see below)
#   unit                 : canonical post-normalization unit (FieldUnit.value)
#   transformation_version: semantic version of the raw->canonical transform
#                          CONTRACT (NOT core_base code version; bump only when
#                          _normalize_units or _apply_robust_transform semantics
#                          change)
#
# accounting_basis enum:
#   reported       : taken as-is from financial statement
#   ttm_derived    : TTM aggregate (sum of 4 quarters or provider-computed)
#   growth_rate    : rate of change vs prior period
#   ratio_derived  : computed by us from two base fields at pipeline
#   physical       : physical quantity (no inflation adjustment)
#                    (reserved for A-03b: prod_growth_*, sales_vol_growth_*)
#
# period_basis enum:
#   period_end  : snapshot at period end
#   ttm         : trailing twelve months
#   monthly     : 1 month
#   quarterly   : 3 months
#   5_month     : 5 months
#   9_month     : 9 months
#
# A-03 (2026-11-08): interest_coverage_ratio corrected from draft
# 'ratio_derived' to 'reported' — input arrives as a ratio (unit_type=ratio),
# we do not compute it from two base fields. Only operating_cash_to_revenue
# is 'ratio_derived' (we compute from operating_cash_flow / revenue_quarterly).
# =====================================================================

_METRIC_DEFINITION_METADATA = {
    "revenue_growth_1m": {
        "metric_id": "revenue_growth_1m",
        "definition_version": "1.0",
        "accounting_basis": "growth_rate",
        "period_basis": "monthly",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "revenue_growth_3m": {
        "metric_id": "revenue_growth_3m",
        "definition_version": "1.0",
        "accounting_basis": "growth_rate",
        "period_basis": "quarterly",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "revenue_growth_5m": {
        "metric_id": "revenue_growth_5m",
        "definition_version": "1.0",
        "accounting_basis": "growth_rate",
        "period_basis": "5_month",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "revenue_growth_9m": {
        "metric_id": "revenue_growth_9m",
        "definition_version": "1.0",
        "accounting_basis": "growth_rate",
        "period_basis": "9_month",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "gross_margin_ttm": {
        "metric_id": "gross_margin_ttm",
        "definition_version": "1.0",
        "accounting_basis": "ttm_derived",
        "period_basis": "ttm",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "ttm_operating_margin": {
        "metric_id": "ttm_operating_margin",
        "definition_version": "1.0",
        "accounting_basis": "ttm_derived",
        "period_basis": "ttm",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "net_margin_ttm": {
        "metric_id": "net_margin_ttm",
        "definition_version": "1.0",
        "accounting_basis": "ttm_derived",
        "period_basis": "ttm",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "roe": {
        "metric_id": "roe",
        "definition_version": "1.0",
        "accounting_basis": "reported",
        "period_basis": "period_end",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "roa": {
        "metric_id": "roa",
        "definition_version": "1.0",
        "accounting_basis": "reported",
        "period_basis": "period_end",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "operating_cash_to_revenue": {
        "metric_id": "operating_cash_to_revenue",
        "definition_version": "1.0",
        "accounting_basis": "ratio_derived",
        "period_basis": "quarterly",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "debt_to_asset": {
        "metric_id": "debt_to_asset",
        "definition_version": "1.0",
        "accounting_basis": "reported",
        "period_basis": "period_end",
        "unit": "decimal_ratio",
        "transformation_version": "v1.0",
    },
    "interest_coverage_ratio": {
        "metric_id": "interest_coverage_ratio",
        "definition_version": "1.0",
        "accounting_basis": "reported",  # A-03: corrected from draft
        "period_basis": "period_end",
        "unit": "ratio",  # FieldUnit.RATIO, not DECIMAL_RATIO
        "transformation_version": "v1.0",
    },
}


def _apply_metric_definitions():
    """Merge metric_definition into METRIC_REGISTRY. Raises on collision."""
    _collisions = []
    for _m, _meta in _METRIC_DEFINITION_METADATA.items():
        if _m not in METRIC_REGISTRY:
            continue
        if "metric_definition" in METRIC_REGISTRY[_m]:
            _collisions.append(_m)
            continue
        METRIC_REGISTRY[_m]["metric_definition"] = dict(_meta)
    if _collisions:
        raise ValueError(
            "app3b collision: metric_definition already present on "
            + str(sorted(_collisions))
        )

_apply_metric_definitions()



def get_trend_metadata(field):
    """bt_04: return trend metadata for a metric, or None if absent."""
    entry = METRIC_REGISTRY.get(field)
    if entry is None:
        return None
    keys = (
        "trend_group", "trend_importance", "materiality_rule",
        "correlation_group", "trend_eligible", "real_or_nominal",
    )
    if not all(k in entry for k in keys):
        return None
    return {k: entry[k] for k in keys}


ANALYTICAL_METRICS = tuple(sorted(METRIC_REGISTRY.keys()))
METRIC_COUNT = len(ANALYTICAL_METRICS)

CONTEXT_FIELDS = ("industry",)
NON_EXPORTED = ("input_unit_overrides", "symbol", "last_update")


# UNUSED -- see O-42/Q4-2026-10-18
def get_direction(field):
    entry = METRIC_REGISTRY.get(field)
    if entry is None:
        return "unknown"
    return entry.get("direction", "unknown")


# UNUSED -- see O-42/Q4-2026-10-18
def get_category(field):
    entry = METRIC_REGISTRY.get(field)
    if entry is None:
        return "unknown"
    return entry.get("category", "unknown")


# UNUSED -- see O-42/Q4-2026-10-18
def is_analytical(field):
    return field in METRIC_REGISTRY


# UNUSED -- see O-42/Q4-2026-10-18
def summary():
    return {
        "module_version": MODULE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "metric_count": METRIC_COUNT,
        "context_fields": list(CONTEXT_FIELDS),
        "non_exported": list(NON_EXPORTED),
    }


__all__ = [
    "MODULE_VERSION",
    "SCHEMA_VERSION",
    "METRIC_REGISTRY",
    "_METRIC_DEFINITION_METADATA",  # app3b (A-03)
    "ANALYTICAL_METRICS",
    "METRIC_COUNT",
    "CONTEXT_FIELDS",
    "NON_EXPORTED",
    "get_direction",
    "get_category",
    "is_analytical",
    "summary",
]


if __name__ == "__main__":
    print("metric_registry", MODULE_VERSION)
    print("metrics:", METRIC_COUNT)
    assert METRIC_COUNT == 45, "Expected 45, got " + str(METRIC_COUNT)
    print("OK: 45 metrics confirmed")
    cats = {}
    for m in METRIC_REGISTRY.values():
        cats[m["category"]] = cats.get(m["category"], 0) + 1
    print("categories:", cats)
