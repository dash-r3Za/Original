# FIS R1.1 — بسته اصلاحات روند و Attribution

## نتیجه اجرایی
موتور روند بنیادی سهم‌ها از حالت آزمایشی خارج و به `ACTIVE_DIAGNOSTIC` ارتقا یافت. این فعال‌سازی فقط برای محاسبه و نمایش روند است؛ موتور مجاز به تغییر امتیاز نهایی یا تصمیم نیست.

## تغییرات کد
1. `business_trend_score_v3_2.py`: موتور رسمی فعال، نسخه v3.2.4، محور M، بدون وابستگی به تاریخ تقویمی.
2. `business_trend_score_v3_2_experimental.py`: compatibility shim؛ پیاده‌سازی مستقل آزمایشی ندارد.
3. `gui_display.py`: اتصال موتور فعال به جدول/خروجی Trend AI؛ اعتبار روند بر اساس M؛ جداسازی اعتماد شاخص از روند بنیادی.
4. `score_attribution.py`: کنترل finite/nonnegative/exact-key weights، تفکیک performance contribution و weight-change contribution، محدودیت کیفیت در نبود وزن دوره قبل.
5. `mode_a_score_attribution.py`: جلوگیری از انتساب delta عبوری از checkpoint مفقود.
6. `comparison_session.py`: حفظ وضعیت مستقل INSUFFICIENT.
7. `analysis_summary.py`: Attribution تاریخی دوره‌به‌دوره و بخش مستقل why_decision.
8. قراردادهای M، موتور روند، Summary و Policy به‌روزرسانی شدند.

## مرزهای ثابت
- M1..M999 محور مشترک ترتیبی است؛ گپ‌ها حفظ می‌شوند.
- M عمومی معتبر ولی مستقل و غیرترتیبی است؛ با M1..M999 مخلوط نمی‌شود.
- تاریخ، ساعت و تاریخ پایان دوره مالی برای هویت M لازم نیست.
- Trend Adjustment برابر null باقی می‌ماند.
- final_score، وزن‌ها، فرمول‌های تولید، آستانه‌ها، ستاره، توصیه و رتبه رسمی تغییر نمی‌کنند.
- فایل‌های تاریخی بازنویسی یا حذف نمی‌شوند.

## محدودیت‌های باز
- اعتبارسنجی اقتصادی خارج از نمونه و walk-forward هنوز انجام نشده است.
- اتصال کاملاً علّی Factor → Effect Ledger → Analyzer → Module → Score → Decision هنوز نیازمند تکمیل و شناسه‌گذاری مشترک است.
- Android/Pydroid3 برای Build جدید باید توسط کاربر اجرا و تأیید شود.
- انتشار رسمی/معاملاتی همچنان مجاز نشده و وضعیت SHADOW ONLY باقی است.
