# شروع سریع — FIS R1.4B2.3 Shadow

1. این بسته را در یک پوشه مستقل استخراج کنید؛ روی نسخه فعال قبلی جایگزین نکنید.
2. ابتدا `FIS_R1_4B2_3_CHANGELOG_FA.md` و `FIS_R1_4B2_3_AUDIT_FA.md` را بخوانید.
3. اجرای آزمون کامل: `python -m pytest -q`
4. بررسی کامپایل: `python -m compileall -q .`
5. اجرای Preflight مطابق روال موجود پروژه: `python system_preflight.py`
6. نتیجه Preflight و گزارش تست را نگه دارید.

این بسته Shadow است. تغییرات امتیازدهی تولیدی، وزن‌ها و Thresholdها در آن انجام نشده‌اند.

## بازسازی Gate برای خروجی‌های موجود

برای ساخت Summaryهای Shadow با Gate تازه، بدون دست‌کاری فایل‌های منبع:

```bash
python refresh_summary_comparison_gate.py --trend-dir /path/to/trend_ai --summary-dir /path/to/summary --output-dir /path/to/summary_gate_refresh_shadow
```

فقط فایل‌های Summary در پوشه خروجی نوشته می‌شوند. امتیازها و رتبه‌ها تغییر نمی‌کنند. Gate برابر RESTRICTED یا UNKNOWN هرگز به PASS ارتقا داده نمی‌شود.
