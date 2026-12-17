# وضعیت ممیزی و اصلاحات FIS Fair Scoring — R1.2 Shadow

## حکم اجرایی
این بسته یک شاخه مستقل ممیزی و زیرساخت Shadow است. امتیاز تولیدی، وزن‌ها، فرمول‌ها، آستانه‌های تصمیم و Trend Adjustment تغییر نکرده‌اند. R1.2 هنوز مجوز انتشار تولیدی یا رتبه‌بندی رسمی ندارد.

## مبنای نسخه
- والد: `FIS-FINAL-SHADOW-R1.1-20261207`
- نسخه جدید: `FIS-FAIR-SCORING-SHADOW-R1.2-20261207`
- وضعیت: `SHADOW_ONLY`
- نسخه مادر و Hashهای 177 فایل immutable بدون تغییر مانده‌اند.

## ممیزی رجیستری جاری
| نوع | تعداد |
|---|---:|
| Metric | 45 |
| Effect | 104 |
| Threshold | 170 |
| گروه Dedup | 26 |
| شناسه پرچم تعریف‌شده مستقیم در کد | 12 |
| شناسه پرچم مشاهده‌شده در out_A | 19 |
| شناسه پرچم تلفیقی | 22 |
| رکورد رجیستری جامع ساخته‌شده | 341 |

رجیستری قبلی `factor_master_registry.json` تاریخ تولید 2026-11-13 دارد؛ برای همین، R1.2 یک رجیستری تلفیقی جدید بر اساس رجیستری‌های زنده و خروجی‌های فعلی ساخته است.

## رفتار پرچم‌ها در 56 خروجی out_A
- 148 رخداد پرچم ثبت شده است.
- 19 شناسه متمایز در خروجی دیده شده است.
- 148 از 148 رخداد `diagnostic_only=true` دارند.
- 148 از 148 رخداد `impact=0` دارند.
- مجموع `active_flags` برابر صفر است.
- در هر 56 خروجی، `after_interaction == after_flags` است.

این نتیجه فقط می‌گوید خود FlagEngine مستقیماً امتیاز را تغییر نمی‌دهد. به معنی بی‌اثر بودن همه عوامل اقتصادی نیست؛ برای نمونه، ریسک DPS/EPS از مسیر RiskEngine و `risk_components.dividend` به ریسک و امتیاز منتقل شده است.

### شناسه‌های مشاهده‌شده و تعداد رخداد
| Flag ID | تعداد |
|---|---:|
| normalized_warning_data_consistency_warning | 38 |
| debt_high | 18 |
| high_roe_high_debt | 18 |
| eps_positive_cfo_weak | 13 |
| sodavari_real3 | 10 |
| normalized_warning_data_anomaly | 9 |
| high_margin_low_cash | 9 |
| sodavari_real2 | 9 |
| growth_stability_low | 5 |
| ev_ebit_critical | 4 |
| data_anomaly_operating_margin_q | 3 |
| data_anomaly_ev_ebit | 3 |
| normalized_warning_dps_exceeds_eps | 2 |
| data_anomaly_net_margin_q | 2 |
| data_anomaly_interest_coverage_ratio | 1 |
| pfcf_bahrani | 1 |
| data_anomaly_roa | 1 |
| data_anomaly_revenue_quarterly | 1 |
| normalized_warning_roa_greater_than_roe | 1 |

## وضعیت آستانه‌ها
- 170 آستانه در رجیستری جاری وجود دارد.
- هر 170 مورد با وضعیت `uncalibrated` ثبت شده‌اند.
- 147 مورد `industry_awareness=false` دارند.
- 148 مورد `regime_awareness=false` دارند.
- 48 آستانه در اسکن literal کد، ارجاع اجرایی صریح پیدا نکردند.
- 86 آستانه در فایل‌های اجرایی (به‌جز رجیستری‌ها و ابزار ممیزی) ارجاع literal نداشتند.

نبود ارجاع literal به‌تنهایی اثبات نمی‌کند آستانه مرده است؛ ممکن است مصرف پویا یا قراردادی داشته باشد. این موارد باید با AST/Runtime و تست مسیر بررسی شوند.

## یافته مهم تقسیم سود
### مسیرهای واقعی موجود
1. `DPS/EPS`: RiskEngine آن را به‌صورت پیوسته در `risk_components.dividend` محاسبه و در ریسک تجمیع می‌کند.
2. `Payout Ratio`: آستانه‌های 90% و 100% در RiskEngine بارگذاری شده‌اند، اما در محاسبه risk score مصرف نمی‌شوند.
3. RecommendationEngine: آستانه بالاتر از 100% برای محدودیت ستاره استفاده می‌شود.
4. `payout_quality`: در DerivedMetrics با آستانه پیکربندی 80% محاسبه می‌شود، اما مصرف‌کننده مستقیم امتیاز برای آن پیدا نشد.
5. `dividend_yield_nominal` و `real_dividend_yield`: محاسبه می‌شوند، اما مصرف‌کننده مستقیم امتیاز برای آن‌ها پیدا نشد.
6. پرچم‌های Payout غیرواقعی با آستانه‌های 200% و 500% تشخیصی هستند؛ در نمونه out_A فعال نشده‌اند.

### شواهد 56 خروجی out_A
- 7 سهم Payout بالاتر از 80% دارند.
- 2 سهم Payout بالاتر از 90% دارند.
- 2 سهم Payout بالاتر از 100% دارند.
- 1 سهم DPS/EPS بالاتر از 120% و 150% دارد.
- همان یک سهم (`seshomal`) مؤلفه ریسک تقسیم سود بحرانی با `component_score=100` و `final_effect=10` دارد.
- محدودیت ستاره تقسیم سود برای دو سهم `seshomal` و `shekarbon` ثبت شده است.
- میانگین `payout_quality` برابر 0.7194 است.
- میانگین بازده نقدی اسمی 5.98% است.
- میانگین بازده نقدی واقعی محاسبه‌شده منفی 43.63% است؛ این عدد با تورم ورودی 88% محاسبه شده و تا تکمیل شواهد منشأ/دوره نباید به‌عنوان شاهد قطعی پاداش استفاده شود.

### تناقض/شکاف در تقسیم سود
- آستانه 80% در DerivedMetrics کیفیت payout را کاهش می‌دهد.
- آستانه‌های 90% و 100% در رجیستری RiskEngine وجود دارند، اما در RiskEngine risk score مصرف نمی‌شوند.
- آستانه 100% در RecommendationEngine محدودیت ستاره ایجاد می‌کند.
- آستانه‌های 200% و 500% برای هشدار تشخیصی تعریف شده‌اند.
- DPS/EPS به‌صورت جداگانه در ریسک اثر دارد.

این چندمسیره بودن باید به یک سیاست اقتصادی واحد تبدیل شود تا یک علت واحد دوبار جریمه نشود و پاداش مثبت تقسیم سود پایدار نیز اضافه شود.

## داده Trend AI و تورم
- 103 فایل Trend AI و 668 رکورد دوره‌ای بررسی شدند.
- هر 103 نماد حداقل سه مشاهده DPS دارند.
- پوشش DPS، قیمت و real_dividend_yield در 668 از 668 رکورد وجود دارد.
- محور M در هر 103 نماد از نظر ترتیب و تکرار معتبر بود؛ هیچ محور نامعتبر یافت نشد.
- تعداد مقادیر یکتای DPS در تاریخچه: 36 نماد یک مقدار، 58 نماد دو مقدار و 9 نماد سه مقدار.

در 668 رکورد، منشأ ثبت‌شده تورم `user_input_from_gui`، وضعیت provenance برابر `UNVERIFIED_USER_INPUT`، و `annual_inflation_as_of` و `annual_inflation_source_series_id` خالی است.

این یافته به معنای بی‌منشأ بودن ورودی تورم نیست. سیاست ورودی دستی FIS، تأیید مالک را می‌پذیرد؛ اما Runtime Manifest فعلی این تأیید و مشخصات منبع/دوره را به‌صورت قابل حسابرسی ثبت نکرده است. باید وضعیت `MANUAL_VERIFIED`، مرجع منبع و دوره مرجع M به‌درستی ثبت شوند.

## اصلاحات واقعاً انجام‌شده در R1.2
- ایجاد `fis_fairness_audit.py` برای ممیزی AST و خروجی.
- ایجاد `FIS_MASTER_FACTOR_FLAG_THRESHOLD_REGISTRY.json` با 341 رکورد تلفیقی.
- ایجاد `FIS_FAIR_SCORING_CONTRACT.json`.
- ایجاد `dividend_reward_engine.py` برای شواهد پاداش تقسیم سود، بدون اثر امتیازی.
- ایجاد `FIS_DIVIDEND_REWARD_AUDIT.json`.
- ایجاد `FIS_EFFECT_RUNTIME_RECONCILIATION.json` برای اختلاف اثرهای رجیستری و مسیر واقعی اجرا.
- ایجاد ماتریس اصلاحات و تست‌های Shadow.

## عمداً انجام‌نشده
- هیچ پرچمی به‌صورت مستقیم به امتیاز وصل نشده است.
- هیچ وزن یا فرمول تولیدی تغییر نکرده است.
- هیچ آستانه تولیدی تغییر نکرده است.
- هیچ پاداش عددی تقسیم سود به final_score افزوده نشده است.
- Trend Adjustment همچنان خارج از final_score است.

علت: داده‌های فعلی برای طراحی سیاست پاداش و کالیبراسیون وزن/آستانه کافی نیستند؛ به‌خصوص پوشش نقدی قابل‌مقایسه، منشأ/دوره هر فیلد و نتایج تاریخی آینده‌نگر باید تکمیل شود.

## تست‌ها
- Pytest: 278 PASS
- Compileall: PASS
- System Preflight: 22/22 PASS
- Final Smoke: PASS
- M identity: PASS
- Android/Pydroid3 روی دستگاه کاربر: هنوز نیازمند اجراست.
- Walk-forward و اعتبارسنجی اقتصادی خارج از نمونه: باز است.

## مرحله بعد
1. تعیین قرارداد و منشأ/دوره تمام فیلدهای تقسیم سود و تورم.
2. تکمیل نگاشت Factor → Effect → Risk/Module → Final Score برای تمام عوامل.
3. رفع وضعیت‌های نادرست `branch_reachable` در رجیستری و اتصال واقعی Effect IDs.
4. تعیین سیاست مالکیت اقتصادی و Dedup برای Payout، DPS/EPS، Cash Coverage و Dividend Quality.
5. کالیبراسیون پاداش مثبت تقسیم سود در Shadow با داده تاریخی و peer/industry.
6. آزمون Dilution، Counterfactual، Monotonicity و Walk-forward.
