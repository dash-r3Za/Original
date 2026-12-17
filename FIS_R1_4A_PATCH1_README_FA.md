# FIS R1.4-A Shadow Lineage Patch 1

**Parent:** FIS-FAIR-SCORING-SHADOW-R1.3-20261207  
**Authority:** SHADOW_ONLY_OWNER_APPROVAL_REQUIRED_FOR_PRODUCTION  
**Purpose:** تکمیل شواهد و انتساب اثر؛ بدون تغییر منطق اقتصادی تولیدی.

## تغییرات انجام‌شده

1. `FactorEvent.mark_score_applied()` اضافه شد. این متد فقط پس از mutation واقعی امتیاز، `applied_to_score` و `applied_impact` را ثبت می‌کند و before/after/delta/target را در metadata نگه می‌دارد.
2. فراخوانی ثبت اثر واقعی برای مراحل Pipeline که امتیاز را تغییر می‌دهند اضافه شد: canonical gate، policy، missing-data، risk، growth-recovery، opportunity booster و clamp.
3. PolicyEngine اکنون trace قانون را با `rule_id`, `threshold_id`, `effect_id`, مقدار مشاهده‌شده و modifier قبل/بعد نگه می‌دارد. Pipeline نیز delta هر ماژول و delta وزن‌دار آن را در trace سیاست ثبت می‌کند.
4. اجزای RiskEngine دارای lineage افزوده‌اند: شناسه مؤلفه، ورودی‌های خام، آستانه‌های مرتبط، شناسه‌های Effect و توضیح روشن اینکه شناسه رجیستری «مرجع» است یا اثر عددی مستقل. این تغییر ادعای اثر مستقیم جدید ایجاد نمی‌کند.
5. در RiskEngine مقدار واقعی ROE استفاده‌شده برای امتیازدهی (real یا nominal) در raw_value ثبت می‌شود و هر دو مقدار nominal/used در source_values باقی می‌مانند.
6. Effect verifier برای انتظار تک‌فیلدی ساختاری مانند `{max_stars: 2}` در برابر مشاهده scalar `2` نرمال‌سازی امن دارد؛ دیکشنری چندفیلدی حدس زده نمی‌شود و `NOT_COMPARABLE` می‌گیرد.
7. پنج تست جدید برای telemetry امتیاز، diagnostic guard، مقایسه ساختاری و Policy rule trace اضافه شد.

## آنچه تغییر نکرده است

- هیچ وزن تولیدی، فرمول امتیازدهی، مقدار آستانه یا تنظیمات اقتصادی تغییر نکرده است.
- قرارداد M1..M999، داده‌های تاریخی، خروجی‌های قدیمی و Manifest اصلی R1.3 دست‌نخورده‌اند.
- هیچ اثر جدیدی به final_score اضافه نشده است؛ فقط ردیابی اثرهایی که قبلاً اعمال می‌شدند دقیق‌تر شده است.
- Dividend Shadow و Trend AI در این Patch وارد امتیاز تولیدی نشده‌اند.

## آزمون‌ها

- `pytest -q`: **291 passed, 0 failed**.
- `python -m compileall -q .`: **PASS**.
- پنج تست جدید Patch1: **5 passed**.
- آزمون Android/Pydroid3 و Walk-forward اقتصادی همچنان خارج از دامنه این Patch و pending هستند.

## محدودیت مهم

Lineage اضافه‌شده برای اجزای RiskEngine ارتباط محاسباتی و رجیستری را روشن می‌کند، اما برای برخی مؤلفه‌ها Effect ID صرفاً مرجع رجیستری/تشخیصی است، نه یک delta مستقل. اثر نهایی هر مؤلفه همچنان از وزن‌دهی ریسک و `risk_total` عبور می‌کند. این Patch عمداً آن‌ها را به‌عنوان پاداش/جریمه مستقل دوباره اعمال نمی‌کند.

## وضعیت انتشار

Shadow only. برای استفاده تولیدی نیازمند تأیید مالک، آزمون کامل Pipeline روی داده‌های واقعی و اعتبارسنجی اقتصادی OOS است.

## اعتبارسنجی تکمیلی و سناریوهای رشد

- بازاجرای 56 نماد با annual_inflation اصلی هر خروجی انجام شد؛ امتیاز بازاجرای R1.3 با out_A اصلی در 56/56 نماد برابر بود.
- R1.3 baseline در برابر Patch1 در 56/56 نماد، final_score، decision، module scores و score-trail delta یکسان داشت.
- سه سناریوی Shadow جریمه رشد (Current / Both Horizons Negative / Cap 50) با اجرای کامل Pipeline و تورم اصلی مقایسه شدند. جزئیات و محدودیت‌ها در گزارش فارسی و پوشه `VALIDATION_RERUN_56` آمده است.
