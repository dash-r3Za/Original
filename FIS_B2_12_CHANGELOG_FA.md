# تغییرات FIS R1.4B2.12 Final Shadow

- تکمیل ممیزی مستقل سه محور `weight_regime`، `industry_profile` و `value_integrity` بر پایه out_A؛ بدون استنتاج از Trend AI.
- افزودن طبقه‌بندی وضعیت هر نماد و خلاصه سطح مجموعه به Comparison Gate و Summary.
- محاسبه بردار ترکیبی Shadow رژیم تورمی و Prior صنعت با قفل سلامت مالی روی ۰٫۲۰؛ این بردار به final_score اعمال نمی‌شود.
- تفکیک «طبقه‌بندی معتبر صنعت» از «اعتبارسنجی وزن صنعت»؛ وزن‌های Prior با وضعیت `APPLIED_UNVALIDATED` باقی می‌مانند.
- بازسازی و کنترل اثر `lambda=0.25` در بردار وزن مؤثر؛ هیچ وزن یا آستانه تولیدی در B2.12 تغییر نکرده است.
- افزودن سه ستون وضعیت محورهای فوق به جدول مقایسه چندسهم.
- افزودن ستون مستقل `تصمیم A` در کنار تصمیم Trend AI.
- افزودن `source_reconciliation` در Summary برای مقایسه امتیاز و تصمیم out_A با آخرین دوره Trend AI، بدون ادغام یا جایگزینی دو منبع.
- حفظ `SHADOW_ONLY=true`، `TRADING_VALIDATED=false`، `config_version=54`، `fh_weight=0.20`، `lambda=0.25` و عدم اثر مستقیم Trend AI بر final score.
- افزودن تست‌های رگرسیون محورهای سه‌گانه و ثبت ماژول جدید در Module Registry و Preflight.
