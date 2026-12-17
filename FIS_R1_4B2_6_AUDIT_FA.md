# ممیزی FIS R1.4 B2.6 — SHADOW

## دامنه
- خط مبنا: B2.5
- داده عملی: V23 شامل ۵۹ نماد در هر یک از چهار پوشه `trend`، `trend_ai`، `out_A` و `summary`.
- ZIPهای ورودی سالم و قابل بازکردن بودند.

## یافته V23
- پوشش نمادها: ۵۹/۵۹ در هر چهار پوشه؛ اختلاف عضویت وجود ندارد.
- هر ۵۹ فایل `out_A` دارای `unit_contract` خالی بودند.
- هر ۵۹ Summary در وضعیت `RESTRICTED` قرار داشتند.
- `value_integrity=UNKNOWN` در ۵۹ مورد؛ `weight_regime=UNKNOWN` و `industry_profile=UNKNOWN` در ۵۸ مورد.
- این وضعیت‌ها به‌عنوان مانع مقایسه حفظ شدند؛ هیچ‌کدام به‌صورت مصنوعی PASS نشدند.
- دو مورد اختلاف سهمی که مالک پروژه خطای کاربر اعلام کرد، از دامنه عیب‌یابی سیستم خارج شدند.

## اصلاح انجام‌شده
- `orchestrator.py`: تولید `unit_contract` از Field Rules و `unit_contract_details` برای ممیزی Override و تبدیل.
- `output_contract.py`: اعلام `unit_contract_details` به‌عنوان فیلد اختیاری معتبر در قرارداد Mode A.
- `comparison_session.py`: انتقال صریح `universe_run_id` از L1 به Trend/Mode+ با سیاست fail-closed برای تعارض یا فقدان شناسه.
- `core_base.py`: Build ID جدید B2.6.
- `system_preflight.py`: اولویت Manifest جدید B2.6.
- تست‌های رگرسیون برای قرارداد واحد عادی، Override معتبر و Override نامعتبر اضافه شدند.

## محدودیت و عدم تغییر
- هیچ وزن، Threshold، فرمول اقتصادی، امتیاز، تصمیم، رتبه یا سیاست Trend AI تغییر نکرد.
- `fh_weight=0.20` و `lambda=0.25` ثابت ماندند.
- محور M1..M999 و پذیرش M مستقل تغییر نکرد.
- Trend AI همچنان `DIAGNOSTIC_ONLY` است.
- `SHADOW_ONLY`; `TRADING_VALIDATED=false`.
