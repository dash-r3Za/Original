# تغییرات FIS R1.4B2.11

- رفع Projection ناقص Unit Contract Details به Mode A.
- اتصال Decision Attribution و Score Attribution مربوط به out_A به Summary.
- افزودن بخش mode_a_evidence و trend_diagnostics.temporal_significance به JSON و گزارش متنی Summary.
- افزودن ستون‌های مستقل out_A و trend_ai در جدول مقایسه چندسهم، شامل پنج امتیاز ماژولی، Conviction و پشتوانه زمانی روند.
- بارگذاری out_A مستقل از trend_ai؛ مقادیر مفقود بدون استنتاج باقی می‌مانند.
- افزودن تست‌های رگرسیون برای انتقال شواهد، عدم استنتاج مقادیر مفقود و نمایش Summary.
- به‌روزرسانی اولویت Manifest در System Preflight.
- بدون تغییر در وزن‌های تولید، آستانه‌های اقتصادی، قراردادهای ورودی تأییدشده و سه محور معوق.
