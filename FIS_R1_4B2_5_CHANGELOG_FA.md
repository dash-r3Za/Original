# تغییرات FIS R1.4 B2.5 — SHADOW

**Build:** `FIS-54.0.0-BUILD-20261211-R1.4B2.5-SHADOW`  
**Parent:** `FIS_R1_4B2_4_SHADOW_20261210`  
**Authority:** `SHADOW_ONLY`  
**TRADING_VALIDATED:** `false`

## اصلاحات واقعی کد

1. **ICR صفر و منفی** — `field_rules.py` و `core_base.py`: مقدارهای صفر و منفی دیگر پیش از Analyzer به‌عنوان anomaly حذف یا به صفر تبدیل نمی‌شوند. شاخه امتیاز ۱۰ موجود در `analyzers.py` اکنون قابل دسترسی است؛ Risk Engine نیز مقدار واقعی را دریافت می‌کند. در `derived_metrics.py` سهم ICR در `financial_strength` به بازه معتبر صفر تا یک محدود شد. هیچ وزن یا Threshold تغییر نکرد.
2. **Universe Run ID مشترک** — `orchestrator.py`: یک شناسه در ابتدای اجرای سبد ساخته و به همه نتایج همان Batch متصل می‌شود.
3. **Snapshot قابل ردیابی‌تر** — `universe_snapshot.py`: UUID مستقل جایگزین Run ID نمی‌شود؛ نبود شناسه مشترک باعث توقف Snapshot می‌شود. شناسه Snapshot به هش ورودی و خروجی هر عضو وابسته است. `input_hash`، `calculation_id`، `output_hash`، `config_hash`، `trace_id` و `system_build_id` در اعضای Snapshot ذخیره می‌شوند.
4. **ردیابی افق رشد ناقص** — وضعیت عدم محاسبه جریمه در نبود ۳ماهه یا ۹ماهه اکنون در خروجی نهایی قابل مشاهده است. سیاست امتیازدهی عمداً تغییر نکرده و نقص افزایش امتیاز در اثر حذف افق همچنان باز است.
5. **حفظ دقت داده‌های نرمال‌شده** — `orchestrator.py`: زیردرخت `data_pipeline` از گردکردن نمایشی دو رقم اعشار مستثنا شد؛ نسبت‌هایی مانند `0.005` بدون تبدیل به `0.01` در شواهد خروجی حفظ می‌شوند.
6. **نسخه و انتشار** — `universe_snapshot` به Module Registry اضافه شد؛ Preflight ابتدا Manifest نسخه B2.5 را انتخاب می‌کند.

## مواردی که عمداً تغییر نکردند

- وزن‌ها، `fh_weight=+0.20`، `lambda=0.25`، فرمول‌های اصلی امتیاز و Thresholdهای تصمیم تغییر نکردند.
- `Trend AI` همچنان تشخیصی است و به امتیاز نهایی متصل نشده است.
- هیچ ادعای اعتبار معاملاتی یا انتشار Production ایجاد نشده است.

## بدهی‌های باز

- نقص P0 جریمه رشد با افق ناقص؛ فقط Trace آن اصلاح شد.
- تعیین معنای قراردادی رشد ۱/۳/۵/۹ماهه در برابر YoY و روش صحیح تعدیل تورم.
- Unit Guard جامع و تأیید واحد/مقیاس در ورودی GUI.
- اتصال یک Run ID واحد در کل زنجیره Mode A، Trend AI و Summary؛ B2.5 فعلاً Batch مربوط به out_A و Snapshot را پوشش می‌دهد.
- تعریف رسمی `calculation_hash`؛ در کد فعلی `calculation_id` و `output_hash` وجود دارد، نه فیلدی با نام `calculation_hash`.
- رفع موانع Comparison Gate؛ تا آن زمان رتبه رسمی مجاز نیست.
- آزمون واقعی Android/Pydroid3 و اعتبارسنجی مستقل اقتصادی/OOS انجام نشده است.
