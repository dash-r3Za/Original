# B2.8 Canonical Registry Reconciliation

- Registry entries: 9.
- `MONTHLY_ORDINAL_PERIOD_CONTRACT.json`: updated to v1.1.0 and registry digest synchronized.
- `ANALYSIS_SUMMARY_CONTRACT.json`: updated to v1.8.2-R1-M-OBSERVED-SEQUENCE; obsolete old-period-semantics issue removed; registry version/digest synchronized.
- `FIS_DEBT_REGISTRY_canonical.json`: current file digest synchronized; content version remains v1.0.0.
- Missing package references retained transparently, not fabricated: `FIS_OWNER_DECISION_RECORD_2026-11-16.md`, `STAGE_10_FINAL_CLOSURE.md`, `STAGE_11_METHODOLOGY_PREP.md`. Their expected digests remain in the registry but cannot be verified from this archive.
- Historical predecessor references `FIS_DEBT_REGISTRY.json` and `FIS_DEBT_REGISTRY_v16.json` are also absent from this package; recorded as unavailable historical references.

نتیجه: دو ناسازگاری digest قابل‌تطبیق و یک تعارض معنایی قرارداد Summary اصلاح شد. سه مرجع مرجع‌بالادستی که فایل‌شان در ورودی‌های این بسته وجود نداشت، عمداً باز و آشکار باقی ماندند؛ هیچ سند حاکمیتی از روی حدس بازسازی نشد.
