# دفتر مرجع موارد باز FIS — مبنای B2.9

**نسخه مبنا:** FIS R1.4B2.8 SHADOW — 2026-12-12  
**وضعیت:** برنامه‌ریزی و ردیابی؛ هیچ ادعای بسته‌شدن بدهی یا اعتبار معاملاتی ایجاد نمی‌کند.

## قاعده عدم گم‌شدن موارد

این فایل و `FIS_B2_9_MASTER_BACKLOG_20261212.json` مرجع پیگیری مرحله بعد هستند. مانیفست B2.8 و رجیستری canonical همچنان اسناد منبع محسوب می‌شوند؛ وضعیت‌های آن‌ها در این افزونه بازنویسی نشده‌اند. شناسه‌های DBT و MX باید در تمام نسخه‌های بعدی حفظ شوند.

## دروازه‌های باز صریح B2.8

### P0
- [ ] Producer-side raw formula and percentage denominator for revenue_growth_1m/3m/5m/9m still require source-level verification; owner meaning is now codified but data producer formula is not independently proven.
- [ ] Shadow scoring changes for missing-horizon negative-growth penalty and real 1m/5m blending require controlled multi-symbol counterfactual, walk-forward and OOS economic validation before operational adoption.

### P1
- [ ] Comprehensive GUI unit guard and explicit confirmation for percent/ratio and monetary scale remain incomplete.
- [ ] One Run ID is not yet proven across all independent Mode A, Trend AI and Summary workflows.
- [ ] A canonical calculation_hash field is not defined; current artifacts expose calculation_id and output_hash.
- [ ] Comparison Gate axes that remain UNKNOWN are not promoted to PASS.
- [ ] Android/Pydroid3 independent runtime validation remains NOT_RUN.

## نقشه‌راه B2.9

۵۴ محور کاری B29-01 تا B29-54 در فایل JSON همراه ثبت شده‌اند. این شماره‌ها شناسه‌های برنامه‌اند و جایگزین شناسه‌های اصلی DBT/MX نمی‌شوند.

## موارد باز رجیستری canonical

### DBT

- [ ] **DBT-035** — score_attribution غیرفعال در Runtime — به‌دلیل history_store | وضعیت منبع: `ACCEPTED_AS_DEBT` | اولویت منبع: `P0`
- [ ] **DBT-041** — history_store.enabled=False | وضعیت منبع: `ACCEPTED_AS_DEBT` | اولویت منبع: `ثبت‌نشده`
- [ ] **DBT-045** — history_store disabled — no trend evidence | وضعیت منبع: `ACCEPTED_AS_DEBT` | اولویت منبع: `ثبت‌نشده`
- [ ] **DBT-054** — dividend_yield_nominal=1.11 outlier در telise | وضعیت منبع: `ACCEPTED_AS_DEBT` | اولویت منبع: `P1`
- [ ] **DBT-055** — engines_part2 config keys not in DEFAULT_CONFIG | وضعیت منبع: `ACCEPTED_AS_DEBT` | اولویت منبع: `ثبت‌نشده`
- [ ] **DBT-060** — 37 DBTs from session history not recoverable | وضعیت منبع: `UNKNOWN_NOT_RECOVERABLE` | اولویت منبع: `ثبت‌نشده`
- [ ] **DBT-061** — roe_to_pe — nominal ROE misleading (88% inflation) | وضعیت منبع: `REVISE_DEFINITION` | اولویت منبع: `P2`
- [ ] **DBT-062** — peg_relative — wrong growth metric + PE/EPS mismatch | وضعیت منبع: `REJECT_INPUT_UNRELIABLE` | اولویت منبع: `ثبت‌نشده`
- [ ] **DBT-063** — shadow_executor.py schema mismatch | وضعیت منبع: `ACCEPTED_AS_DEBT` | اولویت منبع: `P2`
- [ ] **DBT-071** — Config hash unresolvable from artifact (config_snapshot mismatch) | وضعیت منبع: `ACCEPTED_AS_DEBT` | اولویت منبع: `P2`
- [ ] **DBT-072** — Period semantics inconsistency across modules | وضعیت منبع: `ACCEPTED_AS_DEBT` | اولویت منبع: `P1`

### Matrix-only

- [ ] **MX-ARCH-01** — منبع: `ARCH-01` | verdict: `DEFERRED_TO_PHASE_14` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-ARCH-02** — منبع: `ARCH-02` | verdict: `PARTIAL_DEFERRED` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-ARCH-03** — منبع: `ARCH-03` | verdict: `PARTIAL_DEFERRED` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-CAL-01** — منبع: `CAL-01` | verdict: `BLOCKED_BY_DATA` | disposition: `BLOCKED_BY_DATA` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-CAL-02** — منبع: `CAL-02` | verdict: `BLOCKED_BY_DATA` | disposition: `BLOCKED_BY_DATA` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-CAL-04** — منبع: `CAL-04` | verdict: `BLOCKED_BY_DATA` | disposition: `BLOCKED_BY_DATA` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-CAL-05** — منبع: `CAL-05` | verdict: `BLOCKED_BY_DATA` | disposition: `BLOCKED_BY_DATA` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-CAL-07** — منبع: `CAL-07` | verdict: `BLOCKED_BY_DATA` | disposition: `BLOCKED_BY_DATA` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-CFG-CANON** — منبع: `CFG-CANON` | verdict: `PARTIAL_DEFERRED` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-DATA-08** — منبع: `DATA-08` | verdict: `DEFERRED_TO_PHASE_14` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-DEC-08** — منبع: `DEC-08` | verdict: `PARTIAL` | disposition: `PARTIAL` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-GOV-07** — منبع: `GOV-07` | verdict: `DEFERRED_TO_PHASE_14` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-GOV-F7** — منبع: `GOV-F7` | verdict: `CONFIRMED_GAP` | disposition: `CONFIRMED_REAL` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-HIST-07** — منبع: `HIST-07` | verdict: `DEFERRED_TO_PHASE_14` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-NEG-TEST** — منبع: `NEG-TEST` | verdict: `DEFERRED_TO_PHASE_14` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-OUT-09** — منبع: `OUT-09` | verdict: `ACCEPTED_AS_DEBT` | disposition: `ACCEPTED_AS_DEBT` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-OUT-10** — منبع: `OUT-10` | verdict: `DEFERRED_TO_PHASE_14` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-PEER-07** — منبع: `PEER-07` | verdict: `DEFERRED_TO_PHASE_14` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-QA-01** — منبع: `QA-01` | verdict: `SCOPE_LIMITED` | disposition: `SCOPE_LIMITED` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-QA-04** — منبع: `QA-04` | verdict: `OPEN` | disposition: `OPEN` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-QA-05** — منبع: `QA-05` | verdict: `REQUIRES_RUNTIME` | disposition: `NEEDS_RUNTIME` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-QA-07** — منبع: `QA-07` | verdict: `PARTIAL` | disposition: `PARTIAL` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-QA-10** — منبع: `QA-10` | verdict: `DEFERRED_TO_PHASE_14` | disposition: `DEFERRED_TO_PHASE_15` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-TRUST-01** — منبع: `TRUST-01` | verdict: `CONFIRMED_GAP` | disposition: `CONFIRMED_REAL` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-TRUST-02** — منبع: `TRUST-02` | verdict: `CONFIRMED_GAP` | disposition: `CONFIRMED_REAL` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-TRUST-03** — منبع: `TRUST-03` | verdict: `CONFIRMED_GAP` | disposition: `CONFIRMED_REAL` | reconciliation: `MISSING_FROM_LATEST`
- [ ] **MX-TRUST-04** — منبع: `TRUST-04` | verdict: `ACCEPTED_BY_DESIGN` | disposition: `ACCEPTED_BY_DESIGN` | reconciliation: `MISSING_FROM_LATEST`

## تعارض‌ها و شکاف‌های تاریخی که نباید محو شوند

- **DBT-035 / ATTR-05:** بدهی پذیرفته‌شده در DBT و رفتار پذیرفته‌شده بر اساس طراحی در Matrix؛ این دو گزاره مترادف نیستند.
- **DBT-057 / CI-01, CI-03, CI-04:** در DBT بسته ثبت شده، اما Matrix حل‌نشده و چهار شکاف پوشش دارد؛ بازبینی وضعیت `CLOSED_WITH_GAPS` لازم است.
- **DBT-064 / DATA-02, DATA-03:** تشخیص هویت دوره پیاده‌سازی شده، اما اعتبارسنجی کامل Point-in-Time همچنان بدهی جداگانه است.
- **DBT-060:** ۳۷ مورد تاریخی بازیابی‌ناپذیر؛ وضعیت `UNKNOWN_NOT_RECOVERABLE` حفظ می‌شود و هیچ closure فرضی مجاز نیست.
- ۱۱ مورد موکول‌شده به فاز ۱۵، ۵ مورد مسدود به‌علت داده، QAهای باز/نیازمند Runtime و TRUSTهای دارای شکاف در JSON همراه با شناسه اصلی نگهداری شده‌اند.

## سیاست بستن مورد

۱. تغییر کد به‌تنهایی کافی نیست؛ تست مرتبط باید اضافه و اجرا شود.  
۲. موارد اقتصادی به Counterfactual، Walk-Forward و OOS نیاز دارند.  
۳. موارد Android/Pydroid3 فقط با اجرای واقعی روی دستگاه بسته می‌شوند.  
۴. موارد مسدود به‌علت داده تا زمان فراهم‌شدن داده، باز و مسدود می‌مانند.  
۵. وضعیت `ACCEPTED_AS_DEBT` به‌معنای رفع‌شده نیست.

## محدودیت‌های ثابت انتشار

`SHADOW_ONLY=true`، `TRADING_VALIDATED=false`، `config_version=54`، `fh_weight=0.20`، `lambda=0.25`. Trend AI و Business Trend اثر مستقیم بر `final_score` ندارند. UNKNOWN به PASS و missing به صفر تبدیل نمی‌شود.
