# gui_analysis.py (v44.10 – M-period identity propagation fix – Fix: ذخیره AI بدون ناوبری به جدول امتیازات)
"""
میکسین اجرای تحلیل‌های سبد و روند + مدیریت Progress
سازگار با orchestrator v3.72 و gui_display v48.16

اصلاحات این نسخه:
- GA-006 (NEW): رفع ناوبری ناخواسته به جدول امتیازات پس از «ذخیره AI».
  حالا در حالت export_ai_after=True، پس از ذخیره فایل، از صفحه خارج
  نمی‌شود و کاربر در صفحهٔ ورودی می‌ماند.
- GA-005: افزودن دکمه «ذخیره AI» به صفحهٔ اول حالت روند سهم.
- GA-001 تا GA-004 از v44.7 حفظ شده است.
"""

import threading
import traceback
import tkinter as tk
from tkinter import ttk, messagebox
import logging
from typing import Optional

from core_base import RawStockData
from orchestrator import (
    FISAnalyzer,
    analyze_portfolio,
    analyze_portfolio_with_peer,
)
from gui_helpers import fa, _canonical_score

logger = logging.getLogger(__name__)

# app71: version metadata
MODULE_VERSION = "v1.0.3-FINAL"  # FINAL: explicit generic M and canonical monthly period input


class AnalysisMixin:
    """میکسین اجرای تحلیل‌های سبد و روند + مدیریت Progress"""

    # ===================================================================
    # Helpers
    # ===================================================================
    @staticmethod
    def _extract_score(value, default=None):
        """استخراج ایمن امتیاز از dict یا عدد خام."""
        if isinstance(value, dict):
            val = value.get('score')
            if val is None:
                val = value.get('value')
            value = val
        if value is None:
            return default
        try:
            return float(value)
        except (TypeError, ValueError):
            logger.warning("Non-numeric score value encountered: %s", value)
            return default

    def _enforce_single_score(self, report: dict) -> Optional[float]:
        """
        اعمال قرارداد ONE FINAL SCORE:
        - source کانونیک: score_pipeline.final_score / final_score_canonical
        - سایر مقادیر فقط diagnostic هستند و در consensus وارد نمی‌شوند.
        در صورت خطا یا نبود canonical score، 0.0 برگردانده می‌شود.
        """
        if not isinstance(report, dict) or report.get('status') != 'ok':
            # ✅ GA-002: ثبت خطا با جزئیات
            if isinstance(report, dict):
                logger.error(
                    "Cannot enforce single score: status=%s, error=%s",
                    report.get('status'),
                    report.get('metadata', {}).get('error', report.get('error')),
                )
            else:
                logger.error("Cannot enforce single score: invalid report type %s", type(report))
            # IMP-06 (audit-2026-09-30): return error sentinel as None.
            return None

        try:
            canonical = _canonical_score(report)
        except ValueError as e:
            logger.warning("Canonical score missing/error: %s", e)
            # IMP-06 (audit-2026-09-30): return error sentinel as None.
            return None

        diagnostic_paths = [
            ('report.final_score', report.get('final_score')),
            ('decision_trace.final_score',
             (report.get('decision_trace') or {}).get('final_score')
             if isinstance(report.get('decision_trace'), dict) else None),
            ('final_decision.final_score',
             (report.get('final_decision') or {}).get('final_score')
             if isinstance(report.get('final_decision'), dict) else None),
        ]
        for name, raw in diagnostic_paths:
            if raw is None:
                continue
            val = self._extract_score(raw)
            if val is not None and abs(val - canonical) > 0.01:
                logger.warning(
                    "Diagnostic score mismatch (%s=%s, canonical=%s)",
                    name, val, canonical
                )

        return canonical

    @staticmethod
    def _canonical_trend_period_key(value):
        """Validate/normalize an explicit GUI M-period label.

        The selected tab's M label is the period identity. It is never
        derived from analysis, publication, ingestion, or file timestamps.
        """
        if not isinstance(value, str):
            raise ValueError("شناسه دوره باید از نوع متن باشد")
        raw = value
        try:
            import re
            from period_semantics import is_valid_period_key, period_ordinal
            if ((raw != "M" and re.fullmatch(r"M[1-9][0-9]{0,2}", raw) is None)
                    or not is_valid_period_key(raw, "financial_period")):
                raise ValueError("شناسه دوره ماهانه باید M یا M1 تا M999 باشد: " + repr(value))
            ordinal = period_ordinal(raw, "financial_period")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("اعتبارسنجی شناسه دوره ناموفق بود") from exc
        if raw == "M":
            return raw  # valid generic M identity; no ordinal is inferred
        if not isinstance(ordinal, int) or ordinal < 1:
            raise ValueError("شناسه دوره ماهانه معتبر نیست: " + repr(value))
        return raw

    def _get_inflation(self):
        try:
            return float(self.infl.get()) / 100.0
        except Exception:
            messagebox.showerror(fa("خطا"), fa("نرخ تورم نامعتبر"))
            return None

    def _ensure_single_thread(self):
        if self._analysis_thread and self._analysis_thread.is_alive():
            # P7-TOAST: هشدار
            try:
                self._toast(fa("تحلیل قبلی هنوز در حال اجراست"), kind="warning")
            except Exception:
                messagebox.showwarning(fa("هشدار"), fa("تحلیل قبلی هنوز در حال اجراست."))
            return False
        return True

    def _start_analysis(self):
        self.btn_run.configure(state=tk.DISABLED)
        self._analysis_thread = None
        # P7-TOAST
        try:
            self._toast(fa("تحلیل آغاز شد..."), kind="info", duration_ms=1500)
        except Exception:
            pass

    def _finish_analysis(self):
        self.btn_run.configure(state=tk.NORMAL)
        self._analysis_thread = None

    # ===================================================================
    # Portfolio Analysis
    # ===================================================================
    def _run_portfolio(self):
        if not self._ensure_single_thread():
            return
        infl = self._get_inflation()
        if infl is None:
            return

        stocks_raw = self._extract_all_rows()
        if not stocks_raw:
            # P7-TOAST
            try:
                self._toast(fa("حداقل یک نماد با داده‌های ضروری وارد کنید"), kind="warning")
            except Exception:
                messagebox.showwarning(fa("هشدار"), fa("حداقل یک نماد با داده‌های ضروری وارد کنید"))
            return

        # D-7: industry preserved through pipeline (see industry_profile.py)
        stocks_raw = [dict(row) for row in stocks_raw]

        self._start_analysis()
        self._show_progress(0, "در حال تحلیل...")

        def task():
            try:
                # ✅ PATCH-73c (Cycle 2, F-07): progress callback به GUI.
                # در worker thread اجرا می‌شود؛ هرگونه تعامل با Tk از
                # صف thread-safe عبور می‌کند و فقط در main thread اجرا می‌شود.
                def progress_cb(completed: int, total: int) -> None:
                    pct = int(completed / max(total, 1) * 100)
                    message = f"{completed}/{total} سهم"
                    try:
                        self._post_to_ui(self._update_progress, pct, message)
                    except Exception:
                        # اگر root در حال تخریب باشد، بی‌صدا رد شود
                        pass

                # ADR-001: peer enrichment owned by orchestrator.
                # GUI only reads result['peer_diagnostic'].
                results = analyze_portfolio_with_peer(
                    stocks_raw, infl, progress_callback=progress_cb
                )
                # فقط نتایج موفق را اعتبارسنجی امتیاز می‌کنیم
                for res in results:
                    if not isinstance(res, dict):
                        continue
                    if res.get('status') != 'ok':
                        continue
                    _ = self._enforce_single_score(res)
                self._post_to_ui(self._on_portfolio_done, results)
            except Exception:
                self._post_to_ui(self._on_analysis_error, traceback.format_exc())

        self._analysis_thread = threading.Thread(target=task, daemon=True)
        self._analysis_thread.start()

    def _on_portfolio_done(self, results):
        self._close_progress()
        self._finish_analysis()
        self.stocks_data_backup = [
            {k: e.get().strip() for k, e in ed.items()} for ed in self.entries
        ]
        # P7-TOAST
        try:
            n_ok = sum(1 for r in results if isinstance(r, dict) and r.get('status') == 'ok')
            self._toast(fa(f"تحلیل کامل شد — {n_ok}/{len(results)} سهم موفق"),
                        kind="success", duration_ms=2800)
        except Exception:
            pass
        self._build_portfolio_results(results)

    def _on_analysis_error(self, error_msg):
        self._close_progress()
        self._finish_analysis()
        logger.error(error_msg)
        messagebox.showerror(fa("خطا"), fa("خطای تحلیل رخ داد. جزئیات در لاگ ثبت شد."))

    # ===================================================================
    # Trend Analysis
    # ===================================================================
    # ✅ GA-005 (NEW): دکمه ذخیره AI در صفحهٔ اول
    def _run_trend_and_export_ai(self):
        """
        ✅ GA-005: اجرای تحلیل روند و ذخیره خودکار خروجی AI.
        این متد توسط دکمهٔ «ذخیره AI» در صفحهٔ اول (حالت روند) فراخوانی می‌شود.
        """
        self._run_trend(export_ai_after=True)

    def _run_trend(self, export_ai_after: bool = False):
        """
        اجرای تحلیل روند.

        Args:
            export_ai_after: اگر True باشد، پس از اتمام موفق تحلیل،
                خروجی AI به‌طور خودکار ذخیره می‌شود و کاربر در صفحهٔ ورودی می‌ماند.
                (پیش‌فرض False برای سازگاری با فراخوانی‌های موجود)
        """
        if not self._ensure_single_thread():
            return
        sym = self.entries[0].get('symbol', tk.StringVar()).get().strip() if self.entries else ""
        if not sym:
            messagebox.showwarning(fa("هشدار"), fa("نماد را در دوره اول وارد کنید."))
            return
        infl = self._get_inflation()
        if infl is None:
            return

        self.trend_data_backup = [
            {k: e.get().strip() for k, e in ed.items()} for ed in self.entries
        ]

        periods = min(
            self.n_stocks.get(),
            len(getattr(self, 'period_defs', [])),
            len(self.entries)
        )
        if periods <= 0:
            messagebox.showwarning(fa("هشدار"), fa("هیچ دوره معتبری برای تحلیل روند وجود ندارد."))
            return

        all_periods_data = []
        for i in range(periods):
            data_row = self._extract_row_data(i)
            # D-7: shallow copy (industry preserved)
            data_row = dict(data_row) if isinstance(data_row, dict) else data_row
            all_periods_data.append(data_row)

        if all_periods_data:
            first_sym = all_periods_data[0].get('symbol')
            for i, pd in enumerate(all_periods_data):
                if pd.get('symbol') != first_sym:
                    messagebox.showerror(
                        fa("خطا"),
                        fa(f"نماد در دورهٔ {i+1} ('{pd.get('symbol')}') با دورهٔ اول ('{first_sym}') یکسان نیست.")
                    )
                    return

        self._start_analysis()
        self._show_progress(0, "در حال تحلیل روند...")

        def task():
            try:
                analyzer = FISAnalyzer(annual_inflation=infl)
                trend_results = []
                last_percent = -10
                seen_period_keys = set()
                for i, period_data in enumerate(all_periods_data):
                    period_info = (
                        self.period_defs[i] if i < len(getattr(self, 'period_defs', []))
                        else {'name': f'دوره {i+1}', 'type': 'monthly'}
                    )
                    # The M label selected for this input tab is the
                    # authoritative period identity. Carry it into the
                    # analysis BEFORE data_sufficiency and serialization.
                    # Operational timestamps are metadata only.
                    period_key = self._canonical_trend_period_key(
                        period_info.get('name')
                    )
                    if period_key in seen_period_keys:
                        raise ValueError(
                            f"شناسه دوره تکراری برای {sym}: {period_key}"
                        )
                    seen_period_keys.add(period_key)
                    stock = RawStockData(symbol=sym)
                    stock.period_key = period_key
                    _unknown_input_fields = []
                    # GA-001: unknown input fields are retained as explicit
                    # validation evidence; they are never silently discarded.
                    for k, v in period_data.items():
                        if k == '_fresh_fields' or v is None:
                            continue
                        if hasattr(stock, k):
                            setattr(stock, k, v)
                        else:
                            _unknown_input_fields.append(str(k))
                            logger.warning(
                                "Ignoring unknown field '%s' for trend period %s",
                                k, period_info['name']
                            )

                    report = analyzer.analyze_single(stock)
                    if isinstance(report, dict):
                        report['input_validation'] = {
                            'status': 'WARNING' if _unknown_input_fields else 'PASS',
                            'unknown_fields_ignored': sorted(set(_unknown_input_fields)),
                            'unknown_field_count': len(set(_unknown_input_fields)),
                            'note': 'Unknown fields are not mapped to scoring inputs; review aliases/schema before relying on this period.' if _unknown_input_fields else None,
                        }

                    if isinstance(report, dict) and report.get('status') == 'ok':
                        final_score = self._enforce_single_score(report)
                    else:
                        final_score = None

                    # ✅ GA-004: defensive checks برای ساختار گزارش
                    if not isinstance(report, dict):
                        report = {}
                    modules = report.get('module_scores', {})
                    if not isinstance(modules, dict):
                        modules = {}
                    profitability = self._extract_score(modules.get('profitability'))
                    growth = self._extract_score(modules.get('growth'))
                    valuation = self._extract_score(modules.get('valuation'))
                    financial_health = self._extract_score(modules.get('financial_health'))
                    momentum = self._extract_score(modules.get('momentum'))

                    valuation_data = modules.get('valuation')
                    if isinstance(valuation_data, dict):
                        coverage = self._extract_score(valuation_data.get('coverage'))
                    else:
                        coverage = None

                    delta = None
                    if i > 0 and trend_results[-1]['score'] is not None and final_score is not None:
                        delta = round(final_score - trend_results[-1]['score'], 1)

                    conf_raw = report.get('confidence', {})
                    if not isinstance(conf_raw, dict):
                        conf_raw = {}
                    confidence_breakdown = conf_raw.get('confidence_breakdown', {})
                    if not isinstance(confidence_breakdown, dict):
                        confidence_breakdown = {}

                    confidence_score = self._extract_score(conf_raw.get('confidence_score'))
                    stability = self._extract_score(confidence_breakdown.get('stability'))
                    data_trust = self._extract_score(confidence_breakdown.get('data_trust'))

                    cls_raw = report.get('classification', {})
                    if not isinstance(cls_raw, dict):
                        cls_raw = {}
                    classification_label = cls_raw.get('label')

                    narr_raw = report.get('narrative', {})
                    if isinstance(narr_raw, str):
                        narr_raw = {'executive_summary': narr_raw}
                    elif not isinstance(narr_raw, dict):
                        narr_raw = {}
                    narrative_path = narr_raw.get('narrative_path', '')
                    narrative_strengths = narr_raw.get('strengths_text', [])
                    narrative_weaknesses = narr_raw.get('weaknesses_text', [])
                    narrative_classification = narr_raw.get('classification_narrative', '')
                    narrative_executive_summary = narr_raw.get('executive_summary', '')
                    narrative_investment_thesis = narr_raw.get('investment_thesis', '')
                    one_liner = narr_raw.get('story_title', '')
                    narrative_key_risks = narr_raw.get('key_risks', [])
                    narrative_key_opportunities = narr_raw.get('key_opportunities', [])
                    narrative_watch_list = narr_raw.get('watch_list', [])
                    narrative_why_not = narr_raw.get('why_not', [])
                    narrative_strategic_outlook = narr_raw.get('strategic_outlook', '')
                    narrative_consistency_warnings = narr_raw.get('consistency_warnings', [])

                    anomaly_details = []
                    data_pipeline = report.get('data_pipeline') if isinstance(report, dict) else {}
                    if isinstance(data_pipeline, dict):
                        normalized = data_pipeline.get('normalized')
                        if isinstance(normalized, dict):
                            anomaly_details = normalized.get('anomaly_details', [])
                            if not isinstance(anomaly_details, list):
                                anomaly_details = []

                    interaction = report.get('interaction', {}) if isinstance(report, dict) else {}
                    if not isinstance(interaction, dict):
                        interaction = {}
                    harmony_index = interaction.get('harmony_index')

                    fd_raw = report.get('final_decision', {}) if isinstance(report, dict) else {}
                    if not isinstance(fd_raw, dict):
                        fd_raw = {}
                    stars_count = fd_raw.get('stars_count')
                    stars_display = fd_raw.get('stars_display')

                    risk = report.get('risk', {}) if isinstance(report, dict) else {}
                    if not isinstance(risk, dict):
                        risk = {}
                    risk_level = risk.get('risk_level')

                    trend_results.append({
                        'period': period_key,
                        'score': final_score,
                        'evidence_score': report.get('evidence_score') if isinstance(report, dict) else None,
                        'analysis_stability': stability,
                        'data_trust': data_trust,
                        'profitability': profitability,
                        'growth': growth,
                        'valuation': valuation,
                        'financial_health': financial_health,
                        'momentum': momentum,
                        'coverage': coverage,
                        'one_liner': one_liner,
                        'flag_impacts': report.get('flags', []) if isinstance(report, dict) else [],
                        'classification': classification_label,
                        'delta': delta,
                        'confidence_score': confidence_score,
                        'stars_count': stars_count,
                        'stars_display': stars_display,
                        'full_trace': report.get('full_trace', []) if isinstance(report, dict) else [],
                        'decision_trace': report.get('decision_trace', {}) if isinstance(report, dict) else {},
                        'narrative_path': narrative_path,
                        'narrative_strengths': narrative_strengths,
                        'narrative_weaknesses': narrative_weaknesses,
                        'narrative_classification': narrative_classification,
                        'narrative_executive_summary': narrative_executive_summary,
                        'narrative_investment_thesis': narrative_investment_thesis,
                        'narrative_key_risks': narrative_key_risks,
                        'narrative_key_opportunities': narrative_key_opportunities,
                        'narrative_watch_list': narrative_watch_list,
                        'narrative_why_not': narrative_why_not,
                        'narrative_strategic_outlook': narrative_strategic_outlook,
                        'narrative_consistency_warnings': narrative_consistency_warnings,
                        'anomaly_details': anomaly_details,
                        'harmony_index': harmony_index,
                        'opportunity_state': report.get('opportunity_state', {}) if isinstance(report, dict) else {},
                        'causal_audit': report.get('causal_audit', {}) if isinstance(report, dict) else {},
                        'risk_level': risk_level,
                        'input_validation_warnings': sorted(set(_unknown_input_fields)),
                        'full_report': report
                    })
                    percent = int((i + 1) / periods * 100)
                    if percent - last_percent >= 5:
                        last_percent = percent
                        self._post_to_ui(
                            self._update_progress, percent,
                            f"دوره {period_info['name']} از {periods}"
                        )
                # ✅ GA-005: پاس دادن flag به on_done
                self._post_to_ui(self._on_trend_done, sym, trend_results, export_ai_after)
            except Exception:
                self._post_to_ui(self._on_analysis_error, traceback.format_exc())

        self._analysis_thread = threading.Thread(target=task, daemon=True)
        self._analysis_thread.start()

    def _on_trend_done(self, sym, results, export_ai_after: bool = False):
        """
        ✅ GA-005 + GA-006: callback پس از اتمام تحلیل روند.

        Args:
            export_ai_after: اگر True باشد:
                * فایل AI ذخیره می‌شود
                * جدول امتیازات نمایش داده **نمی‌شود**
                  (کاربر در صفحهٔ ورودی می‌ماند)
            اگر False باشد:
                * رفتار عادی: نمایش جدول امتیازات

        Note (GA-006):
            در نسخهٔ قبلی، پس از ذخیره AI، متد _show_trend_results هم
            فراخوانی می‌شد و کاربر بی‌دلیل به جدول امتیازات منتقل می‌شد.
            حالا این رفتار اصلاح شده است.
        """
        self._close_progress()
        self._finish_analysis()
        self.trend_sym_cache = sym
        self.trend_results_cache = results

        _unknown_input_count = sum(
            len(set(r.get('input_validation_warnings') or []))
            for r in results if isinstance(r, dict)
        )
        if _unknown_input_count:
            try:
                self._toast(
                    fa(f"هشدار: {_unknown_input_count} فیلد ناشناخته نادیده گرفته شد؛ جزئیات در خروجی هر دوره ثبت شد."),
                    kind="warning", duration_ms=5000
                )
            except Exception:
                pass

        # P7-TOAST: نمایش موفقیت تحلیل روند (وقتی AI export نمی‌خواهیم)
        if not export_ai_after:
            try:
                n = len(results)
                self._toast(fa(f"تحلیل روند {sym} کامل شد ({n} دوره)"),
                            kind="success", duration_ms=2500)
            except Exception:
                pass

        if export_ai_after:
            # ✅ فقط ذخیره فایل AI — بدون ناوبری به جدول امتیازات
            try:
                self._export_trend_for_ai(sym, results)
            except Exception as e:
                logger.error("GA-005: auto AI export failed: %s", e, exc_info=True)
                messagebox.showerror(
                    fa("خطا"),
                    fa(f"ذخیره خودکار AI ناموفق بود: {e}")
                )
            # ⛔ عمداً return می‌کنیم تا _show_trend_results اجرا نشود
            return

        # حالت عادی: نمایش جدول امتیازات
        self._show_trend_results(sym, results)

    # ===================================================================
    # Progress Window
    # ===================================================================
    def _create_progress_window(self):
        if self.progress_win and self.progress_win.winfo_exists():
            return
        self.progress_win = tk.Toplevel(self.root)
        self.progress_win.title(fa("در حال تحلیل..."))
        self.progress_win.geometry("400x150")
        self.progress_win.resizable(False, False)
        self.progress_win.transient(self.root)
        self.progress_win.grab_set()
        self.progress_win.protocol("WM_DELETE_WINDOW", lambda: None)
        self.progress_var = tk.DoubleVar()
        self.progress_bar = ttk.Progressbar(
            self.progress_win, variable=self.progress_var, maximum=100
        )
        self.progress_bar.pack(pady=30, padx=30, fill=tk.X)
        self.progress_label = tk.Label(self.progress_win, text="", font=("Tahoma", 10))
        self.progress_label.pack()

    def _show_progress(self, percent, message=""):
        self._create_progress_window()
        self.progress_var.set(percent)
        self.progress_label.config(text=fa(message) if message else "")
        self.progress_win.update_idletasks()

    def _update_progress(self, percent, message=""):
        if self.progress_win and self.progress_win.winfo_exists():
            self.progress_var.set(percent)
            self.progress_label.config(text=fa(message) if message else "")
            self.progress_win.update_idletasks()

    def _close_progress(self):
        if self.progress_win and self.progress_win.winfo_exists():
            self.progress_win.destroy()
        self.progress_win = None
