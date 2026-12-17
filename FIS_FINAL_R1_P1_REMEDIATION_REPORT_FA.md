# گزارش اصلاحات FIS FINAL R1-P1

## نتیجه

اصلاحات مورد توافق در بسته R1 اعمال شدند. پرچم‌ها دست‌نخورده باقی ماندند و هیچ ستون جدیدی به جدول مقایسه اضافه نشد.

## اصلاحات

| بخش | اصلاح | نتیجه مورد انتظار |
|---|---|---|
| Dominant Drivers | Backfill فقط روی پنجره فعال ۵ دوره‌ای انجام می‌شود و همان ردیف‌های Backfill‌شده به موتور عوامل غالب می‌رسند | حذف وضعیت اشتباه `no_eligible_periods` |
| Dominant Drivers | تعداد دوره‌های واجد شرایط و پوشش گزارش می‌شود؛ یک دوره با وضعیت `single_period_only` مشخص می‌شود | جلوگیری از ادعای روند چنددوره‌ای با یک مشاهده |
| Business Trend | پنجره روند بنیادی از temporal validity شاخص مستقل شد | عدم مسدودشدن تحلیل بنیادی به‌علت مشکل آلفای شاخص |
| History | ۲ دوره PRELIMINARY، ۳ دوره LIMITED، ۴+ STANDARD | سهم کوتاه‌تاریخچه از تحلیل کلی حذف نمی‌شود |
| M-axis | فاصله‌های M حفظ می‌شوند و در محاسبه Theil-Sen از فاصله واقعی ordinal استفاده می‌شود | عدم فشرده‌سازی M5 و M7 به دو دوره متوالی |
| Gold | Summary تصمیم اعتبار `trend_ai.vs_gold` را canonical projection می‌کند | حذف اختلاف رتبه‌پذیری بین Trend AI و Summary |
| Artifact Audit | Build/version/date variance فقط اطلاعات provenance است | عدم رد خروجی صرفاً به‌دلیل قدیمی‌بودن نسخه |
| Improvement | چهار محور magnitude/breadth/persistence/fundamental confirmation و برچسب‌های محافظه‌کارانه | عدم صدور HEALTHY_IMPROVEMENT با شواهد ناقص |

## موارد ثابت

فرمول امتیاز، وزن‌ها، آستانه‌ها، Lambda، fh_weight، CONFIG_VERSION و نفوذ Trend در final_score تغییر نکرده‌اند. وضعیت انتشار همچنان SHADOW ONLY است.

## تست‌ها

- pytest: 261 passed
- compileall: PASS
- آزمون‌های اختصاصی: dominant-driver، تاریخچه ۲/۳/۴ دوره‌ای، استقلال temporal gate، Gold projection، Build variance و ranking دو دوره در کنار پنج دوره
- Android/Pydroid3: هنوز نیازمند تست روی دستگاه کاربر
