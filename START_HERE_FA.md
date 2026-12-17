# شروع سریع — FIS FAIR SCORING SHADOW R1.2

این بسته نسخه مستقل Shadow است و امتیاز تولیدی را تغییر نمی‌دهد.

## فایل‌های مهم
- `FIS_FAIR_SCORING_STATUS_FA.md`: گزارش وضعیت و یافته‌های ممیزی.
- `FIS_FAIR_SCORING_CONTRACT.json`: قرارداد حاکمیتی امتیازدهی منصفانه.
- `FIS_MASTER_FACTOR_FLAG_THRESHOLD_REGISTRY.json`: رجیستری تلفیقی عوامل، اثرها، آستانه‌ها و پرچم‌ها.
- `FIS_FAIR_SCORING_FORENSIC_AUDIT.json`: ممیزی ایستا و خروجی‌های واقعی.
- `FIS_DIVIDEND_REWARD_AUDIT.json`: ممیزی تقسیم سود.
- `FIS_EFFECT_RUNTIME_RECONCILIATION.json`: تطبیق اثرهای رجیستری با مسیرهای واقعی اجرا.
- `dividend_reward_engine.py`: موتور شواهد تقسیم سود؛ فقط Shadow.
- `FIS_FAIR_SCORING_REMEDIATION_MATRIX.json`: نقشه اصلاحات و وضعیت هر مورد.

## اجرای تست‌ها
```bash
python -m compileall -q .
python RUN_FINAL_FULL_TESTS.py
python verify_final_device.py
```

## بازسازی ممیزی با داده‌های ورودی
پس از قرار دادن پوشه‌های `out_A`، `summary` و `trend_ai` کنار فایل‌های سیستم:
```bash
python build_fair_scoring_artifacts.py --out-a-root ./out_A --summary-root ./summary --trend-root ./trend_ai
```

## محدودیت‌ها
- اجرای دستگاه Android/Pydroid3 باید روی دستگاه انجام شود.
- این نسخه مجوز تولیدی ندارد.
- موتور تقسیم سود هیچ امتیازی به final_score اضافه نمی‌کند تا داده و کالیبراسیون تأیید شوند.
