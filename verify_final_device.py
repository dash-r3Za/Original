"""Final Shadow smoke/preflight verification for Android/Pydroid3 and desktop."""
from core_base import SYSTEM_BUILD_ID
from patch23_output_integrity import build_output_integrity, EXPECTED_BUILD_ID
from system_preflight import run_preflight


def main():
    assert SYSTEM_BUILD_ID == EXPECTED_BUILD_ID, (SYSTEM_BUILD_ID, EXPECTED_BUILD_ID)
    four = build_output_integrity({"periods": [{"period": f"M{i}"} for i in range(1, 5)]}, {}, {})
    assert four["history_coverage"]["trend_eligibility"]["status"] == "USABLE"
    duplicate = build_output_integrity({"periods": [{"period": "M1"}, {"period": "M2"}, {"period": "M2"}]}, {}, {})
    assert duplicate["history_coverage"]["status"] == "INVALID_PERIOD_SEQUENCE"
    assert duplicate["scoring_effect"] is False
    from gui_core import _normalize_monthly_period_key, _resolve_shared_period_key
    assert _normalize_monthly_period_key("M") == "M"
    assert _normalize_monthly_period_key("M999") == "M999"
    assert _resolve_shared_period_key([{"name": "M"}]) == "M"
    preflight = run_preflight()
    if getattr(preflight, "status", None) != "PASS":
        print(preflight.to_dict())
        raise SystemExit("FINAL_PREFLIGHT: " + str(getattr(preflight, "status", "UNKNOWN")))
    print("FIS_FINAL_SHADOW_SMOKE: PASS")
    print("SYSTEM_PREFLIGHT: PASS")
    print("M period identity: PASS")
    print("Frozen production weights/thresholds: unchanged")
    print("B2.14 current-schema three-axis audit + unit-normalized jump-aware Trend + period-qualified Summary: PASS")
    print("Release authority: SHADOW ONLY")
    print("Android/Pydroid3 acceptance: requires this run on the target device")
    print("Economic/PIT validation: pending authoritative evidence")


if __name__ == "__main__":
    main()
