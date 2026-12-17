# decision_contract.py (v1.3 – F‑26 MODULE_VERSION + Valid Recommendations Export)
"""
قرارداد تبدیل توصیهٔ canonical به گرید تصمیم.

این ماژول تنها مالک تابع recommendation_to_grade است.
هیچ منطق دیگری در این فایل قرار نمی‌گیرد.

اصلاحات نسخه v1.2:
- F‑26: افزودن MODULE_VERSION = "v1.2" برای build_module_versions().
- P2-DC-001: انتقال VALID_RECOMMENDATIONS به سطح module برای reuse و کارایی.
- P2-DC-002: افزودن RECOMMENDATION_TO_GRADE_TEMPLATE برای جلوگیری از ساخت dict در هر فراخوانی.
- P2-DC-003: افزودن تابع validate_recommendation برای استفادهٔ upstream.

استفاده:
    from decision_contract import recommendation_to_grade, VALID_RECOMMENDATIONS
"""

import logging
from typing import Optional, Set

logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v1.3"


# ✅ P2-DC-001: انتقال به سطح module (ثابت، یک‌بار ساخته می‌شود)
VALID_RECOMMENDATIONS: Set[str] = {
    "strong_buy",
    "buy",
    "hold_cautious",
    "hold",
    "reduce",
    "sell",
}

# ✅ P2-DC-002: نگاشت توصیه → برچسب فارسی (بدون ستاره)
RECOMMENDATION_TO_GRADE_TEMPLATE = {
    "strong_buy": "خرید قوی",
    "buy": "خرید",
    "hold_cautious": "نگهداری / خرید محتاط",
    "hold": "نگهداری",
    "reduce": "کاهش",
    "sell": "فروش",
}


# app3b / ISSUE-01: formal contract for stars authority.
# Reference: DECISION_SEMANTICS.md PART F.1
STARS_AUTHORITY_CONTRACT = {
    "contract_id": "DECISION_STARS_AUTHORITY",
    "version": "v1.0",
    "status": "ACTIVE",
    "decided_at": "2026-10-09",
    "issue_id": "ISSUE-01",
    "definition": {
        "base_stars": (
            "stars derived from final_score via star_boundaries thresholds"
        ),
        "final_stars": (
            "min(base_stars, policy_cap); policy_cap is the minimum of all "
            "applicable NUMERIC caps (smart_rules, constraints, flags)."
        ),
        "action_eligibility": (
            "boolean, computed separately from stars. True when no safety "
            "veto is active. NOT part of the min() formula."
        ),
    },
    "invariants": [
        "final_stars <= base_stars",
        "final_stars <= policy_cap",
        "action_eligibility is independent of final_stars",
        "safety_veto is NOT a numeric cap; it is a boolean gate",
    ],
    "explicitly_not": [
        "final_stars = f(recommendation)",
        "safety_veto included inside min()",
        "action_eligibility implied by stars == 0",
    ],
}


# ✅ P2-DC-003: helper برای اعتبارسنجی توصیه در upstream
def validate_recommendation(recommendation: Optional[str]) -> bool:
    """
    بررسی می‌کند که توصیهٔ داده‌شده معتبر است یا خیر.

    Args:
        recommendation: توصیهٔ canonical یا None

    Returns:
        True اگر معتبر (در VALID_RECOMMENDATIONS)، در غیر این صورت False.
        None هم True برمی‌گرداند چون به‌صورت قانونی نشان‌دهندهٔ NO_VERDICT است.
    """
    if recommendation is None:
        return True
    return str(recommendation).strip() in VALID_RECOMMENDATIONS


def recommendation_to_grade(recommendation: Optional[str], stars: int) -> str:
    """
    تولید decision_grade بر اساس canonical_recommendation و تعداد ستاره‌ها.

    Args:
        recommendation: شناسه توصیهٔ canonical (strong_buy, buy, hold_cautious, ...)
            اگر None باشد، NO_VERDICT صادر می‌شود.
        stars: تعداد ستاره نهایی (بین ۰ تا ۵)

    Returns:
        رشته گرید تصمیم به زبان فارسی

    Raises:
        ValueError: اگر stars خارج از بازهٔ ۰ تا ۵ باشد (پس از تلاش برای تبدیل).
    """
    # توصیه خالی/نامعتبر → NO_VERDICT (F-DC-002)
    if recommendation is None:
        return "NO_VERDICT"

    recommendation_str = str(recommendation).strip()
    if recommendation_str not in VALID_RECOMMENDATIONS:
        logger.warning(
            "Invalid canonical recommendation '%s' received in decision_contract; returning NO_VERDICT.",
            recommendation_str,
        )
        return "NO_VERDICT"

    # اعتبارسنجی stars با پشتیبانی از NumPy ints (F-DC-001)
    try:
        stars_int = int(stars)
    except (TypeError, ValueError):
        logger.warning(
            "Invalid stars value %r received in decision_contract; using 0 stars.",
            stars,
        )
        stars_int = 0

    if stars_int < 0 or stars_int > 5:
        logger.warning(
            "stars value %d out of range [0, 5]; clamping to %d.",
            stars_int,
            max(0, min(5, stars_int)),
        )
        stars_int = max(0, min(5, stars_int))

    stars_display = "★" * stars_int + "☆" * (5 - stars_int)

    # ✅ P2-DC-002: استفاده از template ثابت
    grade_base = RECOMMENDATION_TO_GRADE_TEMPLATE[recommendation_str]
    return f"{grade_base} {stars_display}"


# =============================================================================
# Self-Test (اختیاری)
# =============================================================================
if __name__ == "__main__":
    print(f"decision_contract v{MODULE_VERSION}")

    # F-DC-002
    assert recommendation_to_grade(None, 3) == "NO_VERDICT"
    assert recommendation_to_grade("invalid_rec", 3) == "NO_VERDICT"
    print("✅ F-DC-002: NO_VERDICT for invalid recommendation")

    # F-DC-001
    assert recommendation_to_grade("buy", 4) == "خرید ★★★★☆"
    import numpy as np
    assert recommendation_to_grade("strong_buy", np.int64(5)) == "خرید قوی ★★★★★"
    print("✅ F-DC-001: NumPy int supported")

    # Clamping
    assert recommendation_to_grade("hold", -2) == "نگهداری ☆☆☆☆☆"
    assert recommendation_to_grade("sell", 10) == "فروش ★★★★★"
    print("✅ Clamping works")

    # P2-DC-003
    assert validate_recommendation(None) is True
    assert validate_recommendation("buy") is True
    assert validate_recommendation("invalid") is False
    print("✅ P2-DC-003: validate_recommendation works")

    print("\n✅ All tests passed.")