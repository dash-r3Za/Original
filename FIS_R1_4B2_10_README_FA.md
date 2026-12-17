# FIS R1.4B2.10 — Shadow Candidate

این بسته نسخه کاندید Shadow بعد از B2.9 است. تمرکز اصلی آن اصلاح مبنای رشد واقعی و جریمه رشد، جداسازی پایداری از Growth، رتبه‌بندی مقایسه‌ای بین‌صنعتی با وزن مشترک، جلوگیری از رتبه‌بندی بین دوره‌های M6/M7، و تکمیل زنجیره Run ID / Calculation Hash است.

## فایل‌های مهم
- `FIS_B2_10_IMPLEMENTATION_REPORT_FA.md`: گزارش فنی و نتایج بازپخش V25.
- `FIS_B2_10_MASTER_BACKLOG_20261213.json`: وضعیت ۲۰ اصلاح و موارد باز.
- `FIS_B2_10_WEIGHT_SENSITIVITY_AUDIT_V25.json`: ممیزی حساسیت وزن صنعت‌محور در برابر وزن مشترک.
- `FIS_B2_10_V25_REPLAY_AUDIT.json`: آمار بازپخش ۶۶ سهم.
- `FIS_B2_10_REPLAY_V25.py`: اسکریپت بازتولید بازپخش V25.
- `FIS_B2_10_SHADOW_CANDIDATE_MANIFEST.json`: قرارداد یکپارچگی فایل‌های Candidate.

## اجرای بازپخش
```bash
python FIS_B2_10_REPLAY_V25.py --input /path/to/خروجیv25.zip --output-dir ./B2_10_V25_REPLAY
```

## قیود انتشار
- `SHADOW_ONLY=true`
- `TRADING_VALIDATED=false`
- `config_version=54`
- `fh_weight=0.20`
- `lambda=0.25`
- وزن‌های تولیدی و آستانه‌ها تغییر نکرده‌اند.
- امتیاز مشترک و رتبه سراسری فقط تشخیصی هستند؛ Comparison Gate همچنان باید PASS شود.

برای جزئیات باز، به Backlog و گزارش پیاده‌سازی مراجعه شود.
