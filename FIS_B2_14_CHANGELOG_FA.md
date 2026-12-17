# تغییرات نسخه FIS R1.4 B2.14

## Added
- Trend Engine v3.3.0 با unit normalization، M-ordinal spacing و تشخیص جداگانه تغییرات آخرین دوره.
- پوشش رشد آخرین دوره تولید و حجم فروش.
- هشدارهای جهش با کیفیت‌گیت و تفکیک `QUALITY_SCREENED_CANDIDATE` و `REVIEW_REQUIRED`.
- Summary projection برای پرچم‌ها، Inventory، Bubble Risk، Pre-priced Growth و Rank Trajectory.
- ممیزی سه‌محور سازگار با schema فعلی Mode A.

## Fixed
- ۱۰ پرچم anomaly بدون condition status اکنون TRIGGERED و decision_effect=NONE هستند.
- عدم mutation داده‌های Data Sufficiency مرجع هنگام ساخت Mode+.
- رتبه‌های دوره‌ای Summary از Comparison Summary مشترک استخراج می‌شوند.
- ناهمگنی معتبر پروفایل‌های صنعت به‌جای MISMATCH به RESTRICTED طبقه‌بندی می‌شود.
- period_key ورودی M1..M999 به‌صورت ordinal ثبت می‌شود.

## UI
- ترتیب نمایش جدول مقایسه LTR.
- افزایش فاصله ردیف‌ها.
- حذف ستون نمایشی extended_8/N8.

## Preserved
- SHADOW_ONLY، TRADING_VALIDATED=false، config_version=54.
- fh_weight=0.20 پایه، lambda=0.25.
- Trend AI DIAGNOSTIC_ONLY و بدون اثر بر Final Score.
- تمام قراردادهای ورودی و تاریخچه Manifest/Governance.
