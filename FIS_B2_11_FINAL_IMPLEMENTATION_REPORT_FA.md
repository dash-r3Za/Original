# گزارش پیاده‌سازی FIS R1.4B2.11 Final Shadow

## دامنه
این نسخه بر پایه B2.10 و ممیزی مستقل ۵۴ نماد V27 ساخته شده است. هدف، تکمیل مسیر شواهد out_A و trend_ai تا مقایسه چندسهم و Summary و رفع نقص‌های انتقال/نمایش است.

سه محور زیر بنا بر تصمیم مالک پروژه خارج از دامنه این نسخه هستند و عمداً تغییر نکرده‌اند:
- weight_regime
- industry_profile
- value_integrity

اعتبار ورودی تورم، شاخص و طلا با مالک داده است. سیستم موظف به استفاده وفادارانه از ورودی‌های اعلام‌شده است؛ الزام به کشف منبع بیرونی به‌عنوان نقص سیستم در نظر گرفته نمی‌شود.

## تغییرات پیاده‌سازی
1. `gui_display.py`: بارگذاری مستقل فایل‌های `out_A_*.json` در کنار Trend AI؛ عدم استنتاج فیلدهای Mode A از Trend AI؛ افزودن ستون‌های امتیاز A، سطح ریسک A، اعتماد، Conviction، Gate/قابلیت تصمیم، شمار Critical، پنج امتیاز ماژولی، جهت و تغییر روند تجمیعی، پشتوانه زمانی و مسیر رتبه AI.
2. ستون‌های قبلی `business_trend`, `v32_trend`, `vs_index`, `gold` حفظ شده‌اند. شاخص‌ها و طلا همچنان با وضعیت اعتبار/قابلیت رتبه‌بندی موجود در payload اصلی نمایش داده می‌شوند؛ مقدار null به صفر تبدیل نمی‌شود.
3. `analysis_summary.py`: افزودن `mode_a_evidence` با منشأ صریح `out_A` و سیاست null-preserving؛ اتصال `score_attribution` و `decision_attribution` به Summary.
4. `analysis_summary_renderer.py`: نمایش شواهد مستقل Mode A، پنج امتیاز ماژولی، جزئیات پرچم Critical، محدودیت‌های تصمیم، قرارداد واحدها، Delta/Stage Reconciliation و پشتوانه زمانی Trend در گزارش متنی و JSON Summary.
5. `gui_helpers.py`: انتقال `unit_contract_details` در خروجی Audit/Mode A فقط در صورت وجود در خروجی تولیدکننده؛ هیچ جزئیاتی جعل یا از روی واحد کلی استنتاج نمی‌شود.
6. `output_contract.py`: اعلام `unit_contract_details` به‌عنوان کلید اختیاری معتبر Mode A.
7. `system_preflight.py`: اولویت Manifest نسخه B2.11 برای بررسی سلامت نسخه جدید؛ Manifestهای تاریخی حفظ شده‌اند.

## ستون‌های مقایسه چندسهم
| ستون | منبع | معنا |
|---|---|---|
| امتیاز A | out_A.final_decision / score_snapshot | امتیاز نهایی مستقل Mode A |
| ریسک A | out_A.risk | سطح ریسک بنیادی |
| اعتماد | out_A.confidence / decision_confidence | اعتماد/کیفیت اطمینان؛ نه امتیاز سهم |
| Gate A | out_A.decision_confidence | Gate و decision_usable |
| Critical | out_A.flag_counts | تعداد پرچم‌های Critical تشخیصی |
| Conviction | out_A.confidence / decision_confidence | میزان قاطعیت تصمیم در مقیاس مستقل ۰ تا ۱ |
| سودآوری، رشد، ارزش‌گذاری، سلامت مالی، مومنتوم | out_A.module_scores | پنج امتیاز ماژولی؛ وزن/سهم وزنی از این ستون‌ها استنتاج نمی‌شود |
| جهت روند | trend_ai.aggregate_trend | جهت روند امتیاز canonical |
| تغییر روند | trend_ai.aggregate_trend.delta_full | تغییر امتیاز در پنجره موجود |
| پشتوانه زمانی | trend_ai.trend_significance | سطح و تعداد دوره‌های پشتیبان تفسیر زمانی روند |
| مسیر رتبه AI | trend_ai.rank_trajectory | الگوی مسیر رتبه؛ در نبود تاریخچه N/A |

## اعتبارسنجی
- ZIP پایه B2.10: سالم؛ ۳۲۵ ورودی و `testzip=None`.
- `pytest`: ۳۶۰ تست موفق.
- `compileall`: موفق.
- بازپخش داده V27 با Builder جدید Summary: ۵۴ از ۵۴ نماد دارای Mode-A evidence و ۵۴ از ۵۴ دارای why_decision توضیح‌پذیر پس از تزریق Decision Attribution.
- Renderer برای هر ۵۴ Summary بخش Mode A را تولید کرد.
- `verify_final_device.py`: PASS؛ System Preflight، Manifest، هش‌ها و بررسی محور M موفق.
- اجرای واقعی GUI روی Android/Pydroid3 در این محیط انجام نشده است؛ این تست PASS اعلام نمی‌شود.

## محدودیت‌ها
- V27 خروجی تاریخی است؛ فیلد `unit_contract_details` در آن موجود نیست. اصلاح جدید در تولید Mode A بعدی جزئیات را در صورت وجود در نتیجه Orchestrator عبور می‌دهد؛ داده تاریخی بازسازی یا جعل نمی‌شود.
- این نسخه Shadow است و اعتبارسنجی معاملاتی/Walk-forward محسوب نمی‌شود.
- سه محور معوق بدون تغییر باقی مانده‌اند.

## سیاست انتشار
`SHADOW_ONLY=true`, `TRADING_VALIDATED=false`, `fh_weight=0.20`, `lambda=0.25`, `config_version=54` حفظ می‌شوند. Trend AI همچنان تشخیصی است و اثر مستقیم روی امتیاز نهایی ندارد.
