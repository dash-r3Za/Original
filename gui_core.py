# PATCH p213_015: rename _f file handle
# PATCH p213_014: fix _fh_local shadowing
# PATCH p213_013: ensure font constants
# PATCH p213_012: ensure _fh_local helper
# PATCH p213_011: btn_font definition
# PATCH p213_010: auto-recompute alpha
# PATCH p213_008: benchmark field
# gui_core.py (v51.24 – C-05: trend folder skip filter)
"""
FIS GUI Core – نسخه ۵۱.۲۳

اصلاحات این نسخه:
- GC-007 (FIX): دکمهٔ «راه‌اندازی مجدد» حالا حالت فعلی (سبد سهام / روند سهم)
  را حفظ می‌کند. قبلاً همیشه به حالت سبد سهام برمی‌گشت.

اصلاحات نسخه‌های قبلی (حفظ‌شده):
- GC-006: دکمه «ذخیره AI» در نوار ابزار حالت روند سهم در صفحهٔ اول.
- GC-005: بررسی os.path.isdir قبل از os.listdir.
- GC-004: ثبت خطا برای تاریخ نامعتبر در _extract_row_data.
- GC-003: تولید پویای field_order از field_rules.
- GC-002: مدیریت timezone برای last_update.
- GC-001: ثبت هشدار برای مقادیر غیرعددی در _extract_row_data.
"""

import math
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import json
import os
import re
import logging
import queue
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional

from gui_helpers import (
    fa, fix_entry_text, NumericKeypad, BIWEEKLY_FIELDS,
    _is_valid_stock_dict, _is_trend_or_period_file, safe_asksaveasfilename
)
from core_base import ConfigManager, parse_numeric
from field_rules import get_field_rules, FieldUnit

logger = logging.getLogger(__name__)

MODULE_VERSION = "v51.52-B2.9-UNIT-CONFIRMATION"  # B2.9: explicit input-unit labels and confirmation


def _field_unit_suffix(rule):
    """Human-readable entry-unit contract for GUI labels."""
    if rule is None:
        return ""
    unit = getattr(getattr(rule, "unit", None), "value", "")
    unit_type = str(getattr(rule, "unit_type", "") or "").lower()
    if unit == "decimal_ratio":
        return "(درصد)" if unit_type == "percent" else "(نسبت اعشاری)"
    if unit == "ratio":
        return "(ضریب؛ بدون درصد)"
    if unit == "billion_toman":
        return "(میلیارد تومان)"
    if unit == "toman":
        return "(تومان)"
    if unit == "count":
        return "(تعداد)"
    return ""

# ========================================================================
# Fonts & Colors
# ========================================================================
FONT_FAMILY = "Tahoma"
FONT_SIZE_XS = 5
FONT_SIZE_SM = 6
FONT_SIZE_MD = 7
FONT_SIZE_LG = 8
FONT_SIZE_XL = 9

ENTRY_FONT_SIZE = 6
LABEL_FONT_SIZE = 7
BTN_FONT_SIZE = 7
PORTFOLIO_TAB_FONT_SIZE = 5

def _f(size=FONT_SIZE_MD, bold=False):
    return (FONT_FAMILY, size, "bold") if bold else (FONT_FAMILY, size)

# PATCH p213_012 (REAL FIX): canonical font factory alias.
# The p213_012 header claims "_fh_local helper added", but the
# definition was never inserted. This patch closes that gap.
# Convention:
#   - `_fh_local`     -> canonical font factory (used by UI widgets)
#   - `_f`            -> backward-compat alias (legacy callers)
#   - `_fh` / `_fh_*` -> file handles only
_fh_local = _f

COLORS = {
    'primary': '#2196F3', 'primary_dark': '#1976D2', 'danger': '#e74c3c',
    'danger_dark': '#c0392b', 'warning': '#e67e22', 'success': '#27ae60',
    'info': '#2980b9', 'purple': '#8e44ad', 'dark': '#2c3e50',
    'grey': '#546e7a', 'light_grey': '#e0e0e0', 'bg': '#f0f0f0',
    'white': '#ffffff', 'text_dark': '#2c3e50', 'locked_bg': '#e8f5e9',
    'readonly_bg': '#e0e0e0', 'inherited_bg': '#fff8e1'
}

def _normalize_monthly_period_key(raw_value):
    """Accept explicitly supplied generic M or canonical M1..M999 identity.

    No whitespace trimming, case folding, zero-padding repair, or date inference
    is permitted at the GUI boundary. Blank input remains None.
    """
    if raw_value is None or raw_value == "":
        return None
    if not isinstance(raw_value, str):
        raise ValueError("شناسه دوره باید متن باشد")
    raw = raw_value
    try:
        import re
        if raw != "M" and re.fullmatch(r"M[1-9][0-9]{0,2}", raw) is None:
            raise ValueError
        from period_semantics import is_valid_period_key, period_ordinal
        if not raw.startswith("M") or not is_valid_period_key(raw, "financial_period"):
            raise ValueError
        ordinal = period_ordinal(raw, "financial_period")
        if raw != "M" and (not isinstance(ordinal, int) or ordinal < 1):
            raise ValueError
        return raw
    except Exception as exc:
        raise ValueError(
            "شناسه دوره باید M یا M1 تا M999 و مطابق دوره گزارش باشد؛ "
            "تاریخ جایگزین شناسه دوره نیست."
        ) from exc


def _resolve_state_period_key(state):
    """Resolve only an explicitly stored M identity or an M-labelled tab."""
    data = getattr(state, "data", {}) or {}
    explicit = data.get("period_key") if isinstance(data, dict) else None
    if explicit not in (None, ""):
        return _normalize_monthly_period_key(explicit)

    period_info = getattr(state, "period_info", {}) or {}
    label = period_info.get("name") if isinstance(period_info, dict) else None
    if label in (None, ""):
        return None
    try:
        return _normalize_monthly_period_key(label)
    except ValueError:
        # Ordinary portfolio row labels are not M identifiers.
        return None


def _resolve_shared_period_key(period_defs, state=None):
    """Resolve the shared current M for a portfolio row.

    Explicit row metadata wins. Otherwise the existing M-period axis
    (period_defs, maintained by the GUI's M-period tabs) supplies the latest
    declared M to every symbol row. Gaps are preserved: M1,M2,M4 resolves to
    M4, never to a compressed/re-numbered M3. No dates or run counters enter.
    """
    explicit = _resolve_state_period_key(state) if state is not None else None
    if explicit:
        return explicit
    if not isinstance(period_defs, (list, tuple)) or not period_defs:
        return None

    ordinals = []
    seen = set()
    generic_m_seen = False
    for item in period_defs:
        if not isinstance(item, dict):
            raise ValueError("ساختار محور دوره‌های M نامعتبر است")
        name = item.get("name")
        try:
            key = _normalize_monthly_period_key(name)
        except ValueError as exc:
            raise ValueError(f"برچسب نامعتبر در محور M: {name!r}") from exc
        if key in seen:
            raise ValueError(f"شناسه دوره تکراری در محور M: {key}")
        seen.add(key)
        if key == "M":
            generic_m_seen = True
            continue
        ordinal = int(key[1:])
        if ordinals and ordinal <= ordinals[-1]:
            raise ValueError("ترتیب محور M نامعتبر است؛ ترتیب اصلی نباید جابه‌جا شود")
        ordinals.append(ordinal)
    if generic_m_seen and (ordinals or len(seen) > 1):
        raise ValueError("شناسه عمومی M قابل ترکیب با محور ترتیبی M1..M999 نیست")
    return "M" if generic_m_seen else (f"M{ordinals[-1]}" if ordinals else None)


def _resolve_portfolio_period_key(period_defs, state=None):
    """Resolve portfolio identity without turning the bootstrap M1 tab into evidence.

    A default single M1 tab is only a GUI bootstrap. If the owner has not
    supplied/persisted an explicit period identity, use the valid generic M
    label rather than silently asserting that the snapshot is the first period.
    """
    explicit = _resolve_state_period_key(state) if state is not None else None
    if explicit:
        return explicit
    bootstrap_only = (
        isinstance(period_defs, (list, tuple)) and len(period_defs) == 1
        and isinstance(period_defs[0], dict)
        and period_defs[0].get("name") == "M1"
    )
    if bootstrap_only:
        return "M"
    return _resolve_shared_period_key(period_defs, state)


def _build_gui_mandatory_fields(field_rules):
    """Return visible-input requirements; M identity is supplied by context.

    period_key remains required by the Mode-A data-sufficiency/decision gate,
    but is not a GUI field and therefore cannot be a mandatory Entry.
    """
    return [
        key for key, rule in field_rules.items()
        if rule.required and key not in ("symbol", "period_key")
    ]


def _get_system_version():
    try:
        return f"FIS v{ConfigManager.get_instance().version}"
    except Exception as e:
        logger.error(f"Failed to get system version: {e}")
        return "FIS Unknown"


def _app31_build_window_metadata(bench_used, by_label,
                                 s1, s3, s5, b1, b3, b5):
    """app31 (Stage 2): build per-window metadata dict for one symbol.

    Pure function: no I/O, no state. Takes computed returns + panel
    label rows and returns the metadata block attached to
    result.window_metadata.

    Args:
        bench_used: {wk: [from_label, to_label] or None} from _bench_used
        by_label:   {label: panel_row} for this symbol (may be empty)
        s1,s3,s5:   stock returns per window (or None)
        b1,b3,b5:   benchmark returns per window (or None)

    Returns:
        {wk: {from_period, to_period, from_date, to_date,
              stock_return_window, benchmark_return_window,
              gold_return_window, status}}
    """
    _returns = {'1m': (s1, b1), '3m': (s3, b3), '5m': (s5, b5)}
    _out = {}
    for _wk in ('1m', '3m', '5m'):
        _wl = bench_used.get(_wk) if isinstance(bench_used, dict) else None
        _sr, _br = _returns[_wk]
        if not _wl:
            _out[_wk] = {
                'from_period': None,
                'to_period': None,
                'from_date': None,
                'to_date': None,
                'stock_return_window': _sr,
                'benchmark_return_window': _br,
                'gold_return_window': None,
                'status': 'window_unavailable',
            }
            continue
        _frm = _wl[0] if len(_wl) >= 2 else None
        _to = _wl[1] if len(_wl) >= 2 else None
        _fr = by_label.get(_frm) if isinstance(by_label, dict) else None
        _tr = by_label.get(_to) if isinstance(by_label, dict) else None
        _fd = _fr.get('date') if isinstance(_fr, dict) else None
        _td = _tr.get('date') if isinstance(_tr, dict) else None
        _out[_wk] = {
            'from_period': _frm,
            'to_period': _to,
            'from_date': _fd,
            'to_date': _td,
            'stock_return_window': _sr,
            'benchmark_return_window': _br,
            'gold_return_window': None,
            'status': 'recorded',
        }
    return _out

# ========================================================================
# ScrollableNotebook
# ========================================================================
class ScrollableNotebook(tk.Frame):
    def __init__(self, parent, tab_font, columns=3, **kwargs):
        super().__init__(parent, **kwargs)
        self.configure(bg=COLORS['bg'])
        self.tab_font = tab_font
        self.columns = columns
        self.tabs_data = []
        self.current_tab = None
        self._callbacks = {}
        self._next_id = 0

        self.tab_frame = tk.Frame(self, bg=COLORS['bg'])
        self.tab_frame.pack(fill=tk.X, pady=(2, 0))
        self.content_area = tk.Frame(self, bg=COLORS['white'])
        self.content_area.pack(fill=tk.BOTH, expand=True)

    def add(self, child, text="", **kwargs):
        tab_id = self._next_id
        self._next_id += 1
        row = len(self.tabs_data) // self.columns
        col = len(self.tabs_data) % self.columns

        btn = tk.Button(self.tab_frame, text=text, font=self.tab_font,
                        bg=COLORS['light_grey'], fg=COLORS['text_dark'],
                        relief="raised", bd=1, padx=8, pady=2,
                        command=lambda tid=tab_id: self.select(tid))
        btn.grid(row=row, column=col, padx=2, pady=2, sticky="ew")

        for c in range(self.columns):
            self.tab_frame.columnconfigure(c, weight=1)

        self.tabs_data.append((btn, child, tab_id, text))
        child.pack_forget()

        if len(self.tabs_data) == 1:
            self.select(tab_id)

        return tab_id

    def select(self, tab_id=None):
        if tab_id is None:
            return self.current_tab
        for idx, (_, _, tid, _) in enumerate(self.tabs_data):
            if tid == tab_id:
                if self.current_tab is not None:
                    old_idx = self._find_index(self.current_tab)
                    if old_idx is not None:
                        old_btn, old_frame, _, _ = self.tabs_data[old_idx]
                        old_btn.configure(bg=COLORS['light_grey'], fg=COLORS['text_dark'])
                        old_frame.pack_forget()

                btn, frame, _, _ = self.tabs_data[idx]
                btn.configure(bg=COLORS['primary'], fg="white")
                frame.pack(in_=self.content_area, fill=tk.BOTH, expand=True)
                self.current_tab = tab_id

                for cb in self._callbacks.get("<<NotebookTabChanged>>", []):
                    cb()
                return

    def _find_index(self, tab_id):
        for idx, (_, _, tid, _) in enumerate(self.tabs_data):
            if tid == tab_id:
                return idx
        return None

    def forget(self, tab_id):
        idx = self._find_index(tab_id)
        if idx is None:
            return
        btn, frame, _, _ = self.tabs_data[idx]
        btn.destroy()
        frame.destroy()
        del self.tabs_data[idx]

        for widget in self.tab_frame.winfo_children():
            widget.destroy()
        for i, (_, child, tid, text) in enumerate(self.tabs_data):
            row = i // self.columns
            col = i % self.columns
            new_btn = tk.Button(self.tab_frame, text=text, font=self.tab_font,
                                bg=COLORS['light_grey'], fg=COLORS['text_dark'],
                                relief="raised", bd=1, padx=8, pady=2,
                                command=lambda t=tid: self.select(t))
            new_btn.grid(row=row, column=col, padx=2, pady=2, sticky="ew")
            self.tabs_data[i] = (new_btn, child, tid, text)

        if self.current_tab is not None and self._find_index(self.current_tab) is None:
            self.current_tab = None
            if self.tabs_data:
                self.select(self.tabs_data[0][2])

    def tabs(self):
        return [tid for _, _, tid, _ in self.tabs_data]

    def index(self, tab_id):
        idx = self._find_index(tab_id)
        return idx if idx is not None else 0

    def bind(self, sequence, callback, add=None):
        if sequence == "<<NotebookTabChanged>>":
            self._callbacks.setdefault("<<NotebookTabChanged>>", []).append(callback)

    def select_by_index(self, idx):
        if 0 <= idx < len(self.tabs_data):
            self.select(self.tabs_data[idx][2])

# ========================================================================
# File Manager
# ========================================================================
class FileManager:
    SCHEMA_VERSION = 2
    APP_VERSION = _get_system_version()

    @staticmethod
    def _get_metadata(source="manual"):
        config = ConfigManager.get_instance()
        return {
            "application_version": FileManager.APP_VERSION,
            "config_version": config.version if hasattr(config, 'version') else 50,
            "schema_version": FileManager.SCHEMA_VERSION,
            "created": datetime.now().isoformat(),
            "source": source
        }

    @staticmethod
    def _check_schema_compatibility(metadata: dict, parent=None) -> bool:
        schema_ver = metadata.get('schema_version', 0)
        if not isinstance(schema_ver, (int, float)):
            schema_ver = 0
        if schema_ver > FileManager.SCHEMA_VERSION:
            if parent is not None:
                messagebox.showerror(
                    fa("نسخه ناسازگار"),
                    fa("این فایل با نسخهٔ جدیدتری از FIS ذخیره شده و قابل بارگذاری نیست.")
                )
            return False
        return True

    @staticmethod
    def save_single(data: dict, parent=None) -> bool:
        sym = re.sub(r'[<>:"/\\|?*]', '_', data.get('symbol', 'stock') or 'stock')
        path = safe_asksaveasfilename(
            defaultextension=".json",
            filetypes=[("JSON", "*.json")],
            initialfile=f"{sym}.json",
            parent=parent
        )
        if not path:
            return False
        try:
            export = {
                "_metadata": FileManager._get_metadata(),
                "data": data,
                "_fresh_fields": data.get('_fresh_fields', [])
            }
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(export, f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            messagebox.showerror(fa("خطا"), fa(f"ذخیره ناموفق: {e}"))
            return False

    @staticmethod
    def load_single(parent=None) -> Optional[dict]:
        path = filedialog.askopenfilename(
            filetypes=[("JSON", "*.json")],
            parent=parent
        )
        if not path:
            return None
        try:
            with open(path, 'r', encoding='utf-8') as f:
                content = json.load(f)

            metadata = content.get('_metadata', {})
            if not FileManager._check_schema_compatibility(metadata, parent):
                return None

            data = content.get('data')
            if data is None:
                data = content
            fresh_fields = content.get('_fresh_fields', [])

            if isinstance(data, dict):
                if 'stocks' in data:
                    stocks = data.get('stocks', [])
                    if stocks and _is_valid_stock_dict(stocks[0]):
                        stocks[0]['_fresh_fields'] = stocks[0].get('_fresh_fields', fresh_fields)
                        return stocks[0]
                if _is_valid_stock_dict(data):
                    data['_fresh_fields'] = data.get('_fresh_fields', fresh_fields)
                    return data
            elif isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and _is_valid_stock_dict(item):
                        item['_fresh_fields'] = item.get('_fresh_fields', fresh_fields)
                        return item
            messagebox.showwarning(fa("خطا"), fa("فرمت فایل معتبر نیست."))
            return None
        except Exception as e:
            messagebox.showerror(fa("خطا"), fa(f"بارگذاری ناموفق: {e}"))
            return None

    @staticmethod
    def save_global(entries: List[Dict], period_defs: List[Dict], parent=None) -> bool:
        all_data = []
        for i, ed in enumerate(entries):
            period_data = {}
            for k, e in ed.items():
                try:
                    period_data[k] = e.get().strip()
                except Exception:
                    period_data[k] = ''
            if i < len(period_defs):
                period_data['_period_type'] = period_defs[i]['type']
                period_data['_period_name'] = period_defs[i]['name']
            period_data['_fresh_fields'] = getattr(
                ed.get('_state'), 'fresh_fields', []
            ) if hasattr(ed.get('_state'), 'fresh_fields') else []
            all_data.append(period_data)

        sym = entries[0]['symbol'].get().strip() if entries else "trend"
        sym = re.sub(r'[<>:"/\\|?*]', '_', sym) if sym else "trend"
        path = safe_asksaveasfilename(
            defaultextension=".json",
            filetypes=[("JSON", "*.json")],
            initialfile=f"{sym}_trend.json",
            parent=parent
        )
        if not path:
            return False
        try:
            export = {
                "_metadata": FileManager._get_metadata(source="trend_manual"),
                "periods": all_data
            }
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(export, f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            messagebox.showerror(fa("خطا"), fa(f"ذخیره ناموفق: {e}"))
            return False

    @staticmethod
    def load_global_files(parent=None) -> List[Dict]:
        file_paths = filedialog.askopenfilenames(
            title=fa("فایل‌های JSON روند را انتخاب کنید"),
            filetypes=[("JSON", "*.json")],
            parent=parent
        )
        if not file_paths:
            return []

        loaded_data = []
        for path in file_paths:
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    content = json.load(f)

                metadata = content.get('_metadata', {}) if isinstance(content, dict) else {}
                if isinstance(content, dict) and not FileManager._check_schema_compatibility(metadata, parent):
                    continue

                if isinstance(content, dict):
                    data = content.get('periods')
                    if data is None:
                        data = content.get('data')
                    if data is None:
                        data = content
                    fresh_fields = content.get('_fresh_fields', [])
                    if isinstance(data, dict) and _is_valid_stock_dict(data):
                        data['_fresh_fields'] = data.get('_fresh_fields', fresh_fields)
                        loaded_data.append(data)
                    elif isinstance(data, list):
                        for item in data:
                            if isinstance(item, dict) and _is_valid_stock_dict(item):
                                item['_fresh_fields'] = item.get('_fresh_fields', fresh_fields)
                                loaded_data.append(item)
                elif isinstance(content, list):
                    for item in content:
                        if isinstance(item, dict) and _is_valid_stock_dict(item):
                            item['_fresh_fields'] = item.get('_fresh_fields', [])
                            loaded_data.append(item)
            except Exception as e:
                messagebox.showerror(fa("خطا"), f"خواندن {os.path.basename(path)} ناموفق: {e}")
                continue
        return loaded_data

    @staticmethod
    def load_folder(folder: str, mode: str) -> tuple:
        # ✅ GC-005: بررسی وجود پوشه قبل از listdir
        if not os.path.isdir(folder):
            return [], []
        files = [f for f in os.listdir(folder) if f.lower().endswith('.json')]
        if not files:
            return [], []
        files.sort()
        new_data = []
        errors = []

        skip_patterns = ['_trend', '_trend_ai', '_period']

        for fname in files:
            if mode == "portfolio":
                if any(p in fname.lower() for p in skip_patterns):
                    continue

            try:
                with open(os.path.join(folder, fname), 'r', encoding='utf-8') as f:
                    content = json.load(f)

                if mode == "portfolio" and _is_trend_or_period_file(content):
                    continue

                if isinstance(content, dict):
                    metadata = content.get('_metadata', {})
                    if not FileManager._check_schema_compatibility(metadata):
                        errors.append({"file": fname, "error": "schema not supported"})
                        continue
                    data = content.get('data')
                    if data is None:
                        data = content
                    fresh_fields = content.get('_fresh_fields', [])
                    if isinstance(data, dict):
                        if 'stocks' in data:
                            for stock in data.get('stocks', []):
                                if _is_valid_stock_dict(stock):
                                    stock['_fresh_fields'] = stock.get('_fresh_fields', fresh_fields)
                                    new_data.append(stock)
                        elif _is_valid_stock_dict(data):
                            data['_fresh_fields'] = data.get('_fresh_fields', fresh_fields)
                            new_data.append(data)
                    elif isinstance(data, list):
                        valid = [item for item in data if _is_valid_stock_dict(item)]
                        for item in valid:
                            item['_fresh_fields'] = item.get('_fresh_fields', fresh_fields)
                        if valid:
                            new_data.extend(valid)
                elif isinstance(content, list):
                    valid = [item for item in content if _is_valid_stock_dict(item)]
                    for item in valid:
                        item['_fresh_fields'] = item.get('_fresh_fields', [])
                    if valid:
                        new_data.extend(valid)
            except Exception as e:
                errors.append({"file": fname, "error": str(e)})

        return new_data, errors

    @staticmethod
    def load_trend_folder(folder: str) -> tuple:
        # ✅ GC-005: بررسی وجود پوشه قبل از listdir
        if not os.path.isdir(folder):
            return [], []
        files = [f for f in os.listdir(folder) if f.lower().endswith('.json')]
        if not files:
            return [], []
        files.sort()

        # C-05: skip non-trend artifacts (mirrors load_folder's rigor).
        # These files exist in the same folder as *_trend_ai.json but
        # are projections of OTHER artifacts (analysis_summary,
        # comparison_session output). Parsing them here produces
        # redundant work + ambiguous errors.
        _TREND_SKIP_PATTERNS = (
            '_analysis_summary',
            '_comparison_summary',
            '_period_summary',
        )
        files = [
            f for f in files
            if not any(p in f.lower() for p in _TREND_SKIP_PATTERNS)
        ]
        if not files:
            return [], []

        new_periods = []
        errors = []
        first_symbol = None

        for fname in files:
            path = os.path.join(folder, fname)
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    content = json.load(f)

                metadata = content.get('_metadata', {}) if isinstance(content, dict) else {}
                if isinstance(content, dict) and not FileManager._check_schema_compatibility(metadata):
                    errors.append({"file": fname, "error": "schema not supported"})
                    continue

                extracted = []
                if isinstance(content, dict):
                    periods = content.get('periods')
                    if isinstance(periods, list):
                        extracted.extend(periods)
                    else:
                        data = content.get('data')
                        if data is None:
                            data = content
                        if isinstance(data, dict) and _is_valid_stock_dict(data):
                            extracted.append(data)
                        elif isinstance(data, list):
                            for item in data:
                                if isinstance(item, dict) and _is_valid_stock_dict(item):
                                    extracted.append(item)
                elif isinstance(content, list):
                    for item in content:
                        if isinstance(item, dict) and _is_valid_stock_dict(item):
                            extracted.append(item)

                for period_data in extracted:
                    if isinstance(period_data, dict):
                        sym = period_data.get('symbol')
                        if sym:
                            sym = str(sym).strip()
                            period_data['symbol'] = sym
                            if first_symbol is None:
                                first_symbol = sym
                        elif first_symbol:
                            period_data['symbol'] = first_symbol
                        period_data['_fresh_fields'] = period_data.get('_fresh_fields', [])
                        new_periods.append(period_data)
            except Exception as e:
                errors.append({"file": fname, "error": str(e)})

        for p in new_periods:
            if not p.get('symbol') and first_symbol:
                p['symbol'] = first_symbol

        return new_periods, errors

# ========================================================================
# TabState & TabManager
# ========================================================================
class TabState:
    def __init__(self):
        self.entries: Dict[str, tk.Entry] = {}
        self.data: Dict[str, str] = {}
        self.period_info: Dict[str, str] = {'name': '', 'type': 'monthly'}
        self.locked_fields: set = set()
        self.inherited_fields: set = set()
        self.fresh_fields: set = set()
        self.tab_widget = None

class TabManager:
    def __init__(self, notebook, mode: str,
                 delete_callback=None, keypad_callback=None,
                 rename_callback=None):
        self.notebook = notebook
        self.mode = mode
        self.delete_callback = delete_callback
        self.keypad_callback = keypad_callback
        self.rename_callback = rename_callback
        self.tabs: List[TabState] = []

    def clear(self):
        """Remove and destroy every tab widget before rebuilding the notebook.

        ``ttk.Notebook.forget`` only detaches a tab; it does not destroy the
        tab frame or its descendants.  Repeated trend-period loads therefore
        left the old Entry/Canvas/Scrollbar trees alive.  Resolve each tab
        widget, detach it from the notebook, and explicitly destroy it so Tk
        can release the complete widget tree.
        """
        tab_widgets = {
            str(state.tab_widget): state.tab_widget
            for state in self.tabs
            if getattr(state, "tab_widget", None) is not None
        }

        try:
            tab_ids = tuple(self.notebook.tabs())
        except tk.TclError:
            tab_ids = ()

        for tab_id in tab_ids:
            widget = tab_widgets.get(str(tab_id))
            if widget is None:
                try:
                    widget = self.notebook.nametowidget(tab_id)
                except (tk.TclError, KeyError, AttributeError):
                    widget = None

            try:
                self.notebook.forget(tab_id)
            except tk.TclError:
                # Continue cleanup; the widget may already have been detached.
                pass

            if widget is not None:
                try:
                    if widget.winfo_exists():
                        widget.destroy()
                except tk.TclError:
                    # A parent teardown may already have destroyed this tab.
                    pass

        # Drop Python references to child widgets as well as the Tk widgets.
        for state in self.tabs:
            try:
                state.entries.clear()
            except Exception:
                pass
            state.tab_widget = None
        self.tabs.clear()

    def add_tab(self, period_name, period_type, index, data=None, symbol_value=None,
                is_locked=False, on_entry_focus=None):
        if data and data.get('symbol'):
            tab_text = str(data['symbol'])
        else:
            tab_text = f"{fa(period_name)} {fa('(ماهانه)')}"

        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text=tab_text)
        state = TabState()
        state.period_info = {'name': period_name, 'type': period_type}
        state.tab_widget = tab
        if data:
            state.data = data.copy()
            if '_fresh_fields' in data:
                state.fresh_fields = set(data.get('_fresh_fields', []))

        bb = tk.Frame(tab, bg="#d9d9d9")
        bb.pack(fill=tk.X, pady=2)
        self._build_tab_toolbar(bb, index, state, on_entry_focus)

        cvs = tk.Canvas(tab, highlightthickness=0, bg=COLORS['bg'])
        sb = tk.Scrollbar(tab, orient=tk.VERTICAL, command=cvs.yview)
        sframe = tk.Frame(cvs, bg=COLORS['bg'])
        sframe.bind("<Configure>", lambda e: cvs.configure(scrollregion=cvs.bbox("all")))
        cvs.create_window((0, 0), window=sframe, anchor="nw")
        cvs.configure(yscrollcommand=sb.set)
        cvs.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        # ✅ GC-003: تولید پویای field_order از field_rules در صورت امکان
        field_order = self._dynamic_field_order()

        for j in range(0, len(field_order), 2):
            row = tk.Frame(sframe, bg=COLORS['bg'])
            row.pack(pady=1, fill=tk.X, padx=3)
            for k in range(2):
                if j + k >= len(field_order):
                    break
                lbl, key, req = field_order[j + k]
                frm = tk.Frame(row, bg=COLORS['bg'])
                frm.pack(side=tk.LEFT, padx=2, expand=True, fill=tk.X)
                var = tk.StringVar()
                ent = tk.Entry(frm, font=_fh_local(ENTRY_FONT_SIZE), width=8, justify="right",
                               relief="solid", bd=1, textvariable=var)
                ent.pack(side=tk.RIGHT, padx=(24, 2))
                ent.locked = False
                ent._field_key = key
                if on_entry_focus:
                    ent.bind('<FocusIn>', on_entry_focus)
                if key == 'symbol':
                    ent.bind('<FocusOut>', lambda e, entry=ent: fix_entry_text(entry), add='+')
                    if is_locked and symbol_value:
                        var.set(symbol_value)
                        ent.configure(state='readonly', readonlybackground=COLORS['readonly_bg'])
                        ent.locked = True
                elif key == 'industry':
                    # Phase 3.5b: industry locked in trend mode tab >0,
                    # propagated from tab 0 via _update_locked_fields_for_tab
                    if is_locked:
                        ent.configure(state='readonly', readonlybackground=COLORS['readonly_bg'])
                        ent.locked = True
                elif is_locked and period_type == "biweekly" and key not in BIWEEKLY_FIELDS:
                    ent.configure(state='readonly', readonlybackground=COLORS['locked_bg'])
                    ent.locked = True
                    state.locked_fields.add(key)
                ent.bind('<Return>', lambda e: e.widget.tk_focusNext().focus_set())
                tk.Label(frm, text=fa(lbl), font=_fh_local(LABEL_FONT_SIZE, bold=True), anchor="e",
                         width=18, bg=COLORS['bg'], fg=COLORS['text_dark'], justify='right').pack(
                    side=tk.RIGHT, padx=(0, 12))
                state.entries[key] = ent
                if state.data and key in state.data:
                    var.set(state.data[key])

        self.tabs.append(state)
        return state

    def _dynamic_field_order(self):
        """تولید لیست فیلدها بر اساس field_rules و ترتیب منطقی."""
        try:
            cfg = ConfigManager.get_instance()
            rules = get_field_rules(cfg)
            # ترتیب دلخواه با حفظ توالی منطقی
            preferred_order = [
    # app_fix_03: reordered — prod_growth & sales_vol_growth moved up to row ~6
    

        'symbol',
        'industry',
        'period_key',
        'price',
        'pe',
        'pe_industry',
        'dps',
        'eps',
        'gross_margin_ttm',
        'ttm_operating_margin',
        'net_margin_ttm',
        'p_fcf_company',
        'ev_ebit',
        'debt_to_asset',
        'debt_to_equity',  # app_fix_04b: promote to input field
        'interest_coverage_ratio',
        'revenue_growth_1m',
        'revenue_growth_3m',
        'revenue_growth_5m',
        'revenue_growth_9m',
        'revenue_growth_yoy',
        'momentum_1m',
        'momentum_3m',
        'momentum_6m',
        'momentum_12m',
        'rev_growth_1',
        'rev_growth_2',
        'rev_growth_3',
        'rev_growth_4',
        'rev_growth_5',
        'prod_growth_1',
        'prod_growth_2',
        'prod_growth_3',
        'prod_growth_4',
        'prod_growth_5',
        'sales_vol_growth_1',
        'sales_vol_growth_2',
        'sales_vol_growth_3',
        'sales_vol_growth_4',
        'sales_vol_growth_5',
        'ps_ratio',
        'pb',
        'roe',
        'roa',
        'net_margin_q',
        'operating_margin_q',
        'revenue_quarterly',
        'operating_cash_flow',
        'last_update',
    
            ]
            field_order = []
            for key in preferred_order:
                if key == "period_key":
                    # M1..M999 is the financial-period identity, not a separate
                    # portfolio input. Carry it from the authoritative period
                    # context / persisted metadata; do not ask users to duplicate it.
                    continue
                if key in rules:
                    display = rules[key].display_name
                    unit_suffix = _field_unit_suffix(rules[key])
                    if unit_suffix:
                        display = f"{display} {unit_suffix}"
                    required = rules[key].required
                    field_order.append((display, key, required))
            return field_order
        except Exception as e:
            logger.error("Failed to build dynamic field order: %s", e)
            # Fallback به ترتیب سخت‌کد قبلی
            _fallback_fields = [
                ("نماد", "symbol", False),
                ("قیمت", "price", True),
                ("P/E", "pe", True), ("P/E صنعت", "pe_industry", True),
                ("EPS", "eps", True), ("DPS", "dps", False),
                ("حاشیه سود ناخالص", "gross_margin_ttm", False),
                ("حاشیه سود عملیاتی", "ttm_operating_margin", False),
                ("حاشیه سود خالص", "net_margin_ttm", False),
                ("P/FCF شرکت", "p_fcf_company", False),
                ("EV/EBIT", "ev_ebit", False),
                ("بدهی/دارایی", "debt_to_asset", False),
                ("بدهی/حقوق صاحبان", "debt_to_equity", False),  # app_fix_04b
                ("پوشش بهره", "interest_coverage_ratio", False),
                ("رشد درآمد 1م", "revenue_growth_1m", False),
                ("رشد درآمد 3م", "revenue_growth_3m", False),
                ("رشد درآمد 5م", "revenue_growth_5m", False),
                ("رشد درآمد 9م", "revenue_growth_9m", False),
                ("مومنتوم 1م", "momentum_1m", False),
                ("مومنتوم 3م", "momentum_3m", False),
                ("مومنتوم 6م", "momentum_6m", False),
                ("مومنتوم 12م", "momentum_12m", False),
                ("رشد تولید 1", "prod_growth_1", False),
                ("رشد تولید 2", "prod_growth_2", False),
                ("رشد تولید 3", "prod_growth_3", False),
                ("رشد تولید 4", "prod_growth_4", False),
                ("رشد تولید 5", "prod_growth_5", False),
                ("فروش عددی 1", "sales_vol_growth_1", False),
                ("فروش عددی 2", "sales_vol_growth_2", False),
                ("فروش عددی 3", "sales_vol_growth_3", False),
                ("فروش عددی 4", "sales_vol_growth_4", False),
                ("فروش عددی 5", "sales_vol_growth_5", False),
                ("فروش ریالی 1", "rev_growth_1", False),
                ("فروش ریالی 2", "rev_growth_2", False),
                ("فروش ریالی 3", "rev_growth_3", False),
                ("فروش ریالی 4", "rev_growth_4", False),
                ("فروش ریالی 5", "rev_growth_5", False),
                ("P/S", "ps_ratio", False), ("P/B", "pb", False),
                ("ROE", "roe", True), ("ROA", "roa", False),
                ("حاشیه خالص فصل", "net_margin_q", False),
                ("حاشیه عملیاتی فصل", "operating_margin_q", False),
                ("درآمد کل فصل", "revenue_quarterly", False),
                ("جریان نقد عملیاتی", "operating_cash_flow", False),
                ("تاریخ داده (YYYY-MM-DD)", "last_update", False),
            ]
            if self.mode == "trend":
                _fallback_fields = [x for x in _fallback_fields if x[1] != "period_key"]
            return _fallback_fields

    def _build_tab_toolbar(self, parent, idx, state, on_entry_focus=None):
           # app46b: one size smaller than the app-wide btn_font
        _app46_base = _fh_local(BTN_FONT_SIZE, bold=True)
        try:
            _app46_base = (FONT_FAMILY, max(4, _app46_base[1] - 1))
        except Exception:
            _app46_base = _fh_local(BTN_FONT_SIZE, bold=True)
        btn_font = _app46_base
        tk.Button(parent, text=fa("ذخیره "), font=btn_font, bg=COLORS['success'], fg="white",
                  command=lambda s=state: self._save_tab_data(s)).pack(side=tk.LEFT, padx=2)
        tk.Button(parent, text=fa("بارگذاری"), font=btn_font, bg=COLORS['warning'], fg="white",
                  command=lambda s=state: self._load_tab_data(s)).pack(side=tk.LEFT, padx=2)
        tk.Button(parent, text=fa("پاک کردن"), font=btn_font, bg="#f44336", fg="white",
                  command=lambda s=state: self._clear_tab_data(s)).pack(side=tk.LEFT, padx=2)
        if self.mode == "trend" and self.delete_callback:
            tk.Button(parent, text=fa("حذف دوره"), font=btn_font, bg=COLORS['danger_dark'], fg="white",
                      command=lambda i=idx: self.delete_callback(i)).pack(side=tk.LEFT, padx=2)
        if self.mode == "trend" and self.rename_callback:
            tk.Button(parent, text=fa("تغییر"), font=btn_font, bg=COLORS['info'], fg="white",
                      command=lambda i=idx, s=state: self._edit_period_label(i, s)).pack(side=tk.LEFT, padx=2)
        if self.keypad_callback:
            tk.Button(parent, text="⌨", font=btn_font, bg="#607d8b", fg="white",
                      command=self.keypad_callback).pack(side=tk.LEFT, padx=2)

    def _edit_period_label(self, idx, state):
        """[app1] Rename period tab label."""
        from tkinter import simpledialog
        current = state.period_info.get('name', '')
        new_label = simpledialog.askstring(
            fa("تغییر نام دوره"),
            fa("نام جدید دوره:"),
            initialvalue=current,
            parent=self.notebook
        )
        if new_label is None:
            return
        new_label = new_label.strip()
        if not new_label or new_label == current:
            return
        state.period_info['name'] = new_label
        if state.tab_widget is not None:
            try:
                self.notebook.tab(state.tab_widget, text=fa(new_label))
            except Exception:
                pass
        if self.rename_callback:
            try:
                self.rename_callback(idx, new_label)
            except Exception:
                pass

    def _rename_tab_dialog(self, state):
        """app1b: prompt user for new tab name and update the tab."""
        from tkinter import simpledialog
        # find current tab text (defensive)
        current = ""
        try:
            _idx = self.tabs.index(state)
            _tab_ids = self.notebook.tabs()
            if _idx < len(_tab_ids):
                current = self.notebook.tab(_tab_ids[_idx], "text") or ""
        except Exception:
            pass
        new_label = simpledialog.askstring(
            fa("تغییر نام دوره"),
            fa("نام نمایشی جدید برای این زبانه:"),
            initialvalue=current,
        )
        if new_label is None:
            return
        new_label = new_label.strip()
        if not new_label:
            return
        try:
            _idx = self.tabs.index(state)
            _tab_ids = self.notebook.tabs()
            if _idx < len(_tab_ids):
                self.notebook.tab(_tab_ids[_idx], text=new_label)
        except Exception:
            pass

    def _save_tab_data(self, state):
        data = {}
        for k, e in state.entries.items():
            try:
                data[k] = e.get().strip()
            except Exception:
                data[k] = ''
        data['_fresh_fields'] = list(state.fresh_fields)
        FileManager.save_single(data, parent=self.notebook.winfo_toplevel())

    def _load_tab_data(self, state):
        data = FileManager.load_single(parent=self.notebook.winfo_toplevel())
        if data:
            self._populate_tab(state, data)

    def _clear_tab_data(self, state):
        for key, e in state.entries.items():
            try:
                if self.mode == "trend" and key == 'symbol':
                    continue
                e.delete(0, tk.END)
            except Exception:
                pass
            if key != 'symbol':
                TabManager._unlock_entry(e)

        if self.mode == "trend":
            symbol_entry = state.entries.get('symbol')
            symbol_val = symbol_entry.get().strip() if symbol_entry else ''
            state.data = {'symbol': symbol_val} if symbol_val else {}
        else:
            state.data = {}

        state.locked_fields.clear()
        state.inherited_fields.clear()
        state.fresh_fields.clear()

    @staticmethod
    def _populate_tab(state, data):
        for key, ent in state.entries.items():
            TabManager._unlock_entry(ent)
            if key in data and data[key] is not None:
                TabManager._set_entry_value(ent, str(data[key]))
        state.locked_fields.clear()
        state.inherited_fields.clear()
        state.fresh_fields = set(data.get('_fresh_fields', []))
        state.data = data.copy()

    @staticmethod
    def _unlock_entry(ent):
        try:
            ent.configure(state='normal', readonlybackground=COLORS['white'])
            ent.locked = False
        except Exception:
            pass

    @staticmethod
    def _set_entry_value(ent, value):
        try:
            ent.configure(state='normal')
            ent.delete(0, tk.END)
            ent.insert(0, str(value))
        except Exception:
            pass

    def save_all_entries(self):
        result = []
        for state in self.tabs:
            data = {}
            for k, e in state.entries.items():
                try:
                    data[k] = e.get().strip()
                except Exception:
                    data[k] = state.data.get(k, '')
            data['_fresh_fields'] = list(state.fresh_fields)
            state.data = data
            result.append(data)
        return result

    def get_entries_list(self):
        return [state.entries for state in self.tabs]

# ========================================================================
# Main Application Core
# ========================================================================
def _m_period_sort_key(label):
    """Sort shared ordinal M labels numerically (M2 before M10)."""
    import re as _re_msort
    _value = str(label).strip() if label is not None else ""
    _match = _re_msort.fullmatch(r"M([1-9]\d{0,2})", _value)
    return (0, int(_match.group(1))) if _match else (1, _value)


class FISAppCore:
    def __init__(self, root):
        self.root = root
        self.system_version = _get_system_version()
        self.config = ConfigManager.get_instance()
        self.field_rules = get_field_rules(self.config)
        # period_key is a financial-period identity carried by authoritative
        # context/persisted metadata, not a visible portfolio Entry. The
        # pipeline still enforces it for decision-grade Mode-A output.
        self.mandatory_fields = _build_gui_mandatory_fields(self.field_rules)
        self.root.title(fa(f"{self.system_version} – Decision Intelligence Platform"))
        self.root.geometry("480x800")
        self.root.minsize(320, 480)
        self.root.bind('<Escape>', lambda e: self._exit_app())
        self.root.bind('<Configure>', self._on_window_resize)

        self.mode = tk.StringVar(value="portfolio")
        self.n_stocks = tk.IntVar(value=1)
        self.infl = tk.DoubleVar(value=88.0)
        self.infl_entry = None
        # PATCH p213_008: benchmark field
        self.benchmark = tk.DoubleVar(value=0.0)
        self.benchmark_entry = None

        self.period_defs = [{'name': 'M1', 'type': 'monthly'}]
        self.m_counter = 1
        self.w_counter = 0

        self.tab_manager = None
        self.entries = []
        self.data = [{}]
        self.stocks_data_backup = []
        self.trend_data_backup = None
        self.cur_res = []

        self.progress_win = None
        self.last_tab_index = 0
        self._analyzer = None
        self.selected_symbol = None
        self._is_landscape = True
        self._orientation_locked = False
        self._view_mode = "input"
        self._keypad = None
        self._analysis_thread = None
        self.search_status_label = None

        # All worker-to-Tk communication is marshalled through this queue.
        # The polling callback is scheduled only by the Tk main thread.
        self._ui_dispatch_queue = queue.Queue()
        self._ui_dispatch_closed = False
        self._trend_chart_resources = []
        self.root.after(40, self._drain_ui_dispatch_queue)

        self._setup_android_behavior()
        self._build_input()

    def _post_to_ui(self, callback, *args, **kwargs):
        """Thread-safe UI dispatch; safe to call from analysis workers."""
        if getattr(self, "_ui_dispatch_closed", False):
            return False
        try:
            self._ui_dispatch_queue.put_nowait((callback, args, kwargs))
            return True
        except Exception:
            logger.exception("Failed to enqueue UI callback")
            return False

    def _drain_ui_dispatch_queue(self):
        """Execute queued callbacks on the Tk main thread."""
        if getattr(self, "_ui_dispatch_closed", False):
            return
        processed = 0
        while processed < 50:
            try:
                callback, args, kwargs = self._ui_dispatch_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback(*args, **kwargs)
            except Exception:
                logger.exception("UI-dispatched callback failed: %r", callback)
            processed += 1
        try:
            if self.root.winfo_exists():
                self.root.after(40, self._drain_ui_dispatch_queue)
        except Exception:
            self._ui_dispatch_closed = True

    def _dispose_trend_chart_resources(self):
        """Release TkAgg widgets and Matplotlib figures before view teardown."""
        resources = getattr(self, "_trend_chart_resources", [])
        self._trend_chart_resources = []
        for canvas, figure in resources:
            try:
                widget = canvas.get_tk_widget()
                if widget.winfo_exists():
                    widget.destroy()
            except Exception:
                pass
            try:
                figure.clear()
            except Exception:
                pass
            try:
                canvas.figure = None
            except Exception:
                pass

    def _setup_android_behavior(self):
        try:
            self.root.attributes('-fullscreen', True)
        except Exception:
            pass
        self.root.protocol("WM_DELETE_WINDOW", self._exit_app)

    def _on_window_resize(self, event=None):
        if self._keypad and self._keypad.winfo_exists() and self._keypad.winfo_viewable():
            self._keypad.update_position()
        if self._orientation_locked:
            return
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        if w > 0 and h > 0:
            new_landscape = w >= h
            if new_landscape != self._is_landscape:
                self._is_landscape = new_landscape
                if getattr(self, '_view_mode', 'input') == "comparison":
                    return
                if hasattr(self, 'cur_res') and self.cur_res and self.mode.get() == "portfolio":
                    self._build_portfolio_results(self.cur_res)
                elif hasattr(self, 'trend_results_cache') and self.mode.get() == "trend":
                    self._show_trend_results(self.trend_sym_cache, self.trend_results_cache)

    def _exit_app(self):
        if self._analysis_thread and self._analysis_thread.is_alive():
            messagebox.showwarning(fa("هشدار"), fa("تحلیل در حال انجام است. لطفاً صبر کنید."))
            return
        if messagebox.askyesno(fa("خروج"), fa("آیا مطمئن هستید؟")):
            self.root.destroy()

    def _clear(self):
        self._dispose_trend_chart_resources()
        for w in self.root.winfo_children():
            try:
                w.destroy()
            except Exception:
                logger.exception("Failed to destroy GUI widget during view cleanup")

    def _toggle_keypad(self):
        if not self._keypad or not self._keypad.winfo_exists():
            self._keypad = NumericKeypad(self.root)
        if self._keypad.winfo_viewable():
            self._keypad.hide()
        else:
            focused = self.root.focus_get()
            if isinstance(focused, tk.Entry):
                target = focused
            else:
                target = None
                try:
                    if self.tab_manager and self.tab_manager.tabs:
                        tab_idx = self.notebook.index(self.notebook.select())
                        if tab_idx < len(self.tab_manager.tabs):
                            target = self.tab_manager.tabs[tab_idx].entries.get('price')
                except Exception:
                    pass
            self._keypad.show(target_entry=target)

    def _on_entry_focus(self, event):
        if self._keypad and self._keypad.winfo_exists() and self._keypad.winfo_viewable():
            self._keypad.target_entry = event.widget

    def _on_benchmark_entered(self):
        """PATCH p213_008: save entered benchmark value to file."""
        import json as _json
        try:
            value = float(self.benchmark.get())
        except Exception:
            return
        if value <= 0:
            return
        try:
            path = self._find_data_file('FIS_BENCHMARK_DATA.json')
            if path and os.path.isfile(path):
                with open(path, 'r', encoding='utf-8') as _fh:
                    data = _json.load(_fh)
            else:
                return
            per = data.get('per_period', {})
            labels = sorted((k for k in per if _m_period_sort_key(k)[0] == 0), key=_m_period_sort_key)
            if labels and per.get(labels[-1]) == value:
                # app9: force recompute when comp file lacks metadata
                _force_rc = False
                try:
                    _cmp_probe = self._find_data_file(
                        'FIS_INDEX_COMPARISON_MONTHLY.json'
                    )
                    if not _cmp_probe:
                        _force_rc = True
                    else:
                        with open(_cmp_probe, 'r', encoding='utf-8') as _chp:
                            _cd9 = _json.load(_chp)
                        if (not _cd9.get('method')
                                or not _cd9.get('basis')):
                            _force_rc = True
                except Exception:
                    _force_rc = True
                if _force_rc:
                    self._recompute_alpha_after_benchmark()
                return  # unchanged
            next_label = data.get('next_period') or ('M' + str(len(per) + 1))
            # snapshot old value to history
            data.setdefault('history', []).append({
                'label': labels[-1] if labels else next_label,
                'level': per.get(labels[-1]) if labels else None,
            })
            per[next_label] = value
            data['per_period'] = per
            # app_F22a_b: next_period fix via m_count (not len(per))
            # Prior bug: len(per) counted O aliases + orphan M12,
            # producing M12/M13 jumps. Now: max contiguous M index + 1.
            _m_ints = sorted(
                int(_k[1:]) for _k in per.keys()
                if isinstance(_k, str)
                and _k.startswith('M')
                and _k[1:].isdigit()
            )
            _next_idx = (_m_ints[-1] + 1) if _m_ints else 1
            data['next_period'] = 'M' + str(_next_idx)
            data['generated_at_utc'] = datetime.now(timezone.utc).isoformat()
            with open(path, 'w', encoding='utf-8') as _fh:
                _json.dump(data, _fh, ensure_ascii=False, indent=2)
            self._toast(f'شاخص جدید ثبت شد: {value:,.0f}', kind='success')
            # PATCH p213_010: auto-recompute alpha
            self._recompute_alpha_after_benchmark()
        except Exception as _e:
            import logging
            logging.getLogger(__name__).error(f'benchmark save failed: {_e}')

    def _on_gold_entered(self):
        """app42: save gold level to FIS_GOLD_DATA.json.

        Mirrors _on_benchmark_entered but for gold. No recompute here;
        gold_alpha is computed on-the-fly by gui_display when rendering
        the comparison table.
        """
        try:
            import json as _json
            from datetime import datetime as _dt, timezone as _tz
            _val = self.gold.get()
            if not _val:
                return
            try:
                value = float(str(_val).replace(',', '').strip())
            except (ValueError, TypeError):
                return
            if value <= 0:
                return
            # app_F19 (2026-11-08): R-05 — use _find_data_file like
            # benchmark does. Prior hardcoded path could diverge from
            # actual file location when CWD differs from data folder.
            path = self._find_data_file('FIS_GOLD_DATA.json') or 'FIS_GOLD_DATA.json'
            data = {}
            if os.path.isfile(path):
                try:
                    with open(path, 'r', encoding='utf-8') as _fh:
                        data = _json.load(_fh)
                except Exception:
                    data = {}
            if not isinstance(data, dict):
                data = {}
            per = data.get('per_period', {})
            if not isinstance(per, dict):
                per = {}
            labels = sorted((k for k in per if _m_period_sort_key(k)[0] == 0), key=_m_period_sort_key)
            if labels and per.get(labels[-1]) is not None:
                _last = per.get(labels[-1])
                if isinstance(_last, (int, float)) and abs(float(_last) - value) < 1e-9:
                    return
            next_label = data.get('next_period') or ('M' + str(len(per) + 1))
            data.setdefault('history', []).append({
                'label': labels[-1] if labels else next_label,
                'level': per.get(labels[-1]) if labels else None,
            })
            per[next_label] = value
            data['per_period'] = per
            # app_F22a_b: next_period fix via m_count (not len(per))
            # Prior bug: len(per) counted O aliases + orphan M12,
            # producing M12/M13 jumps. Now: max contiguous M index + 1.
            _m_ints = sorted(
                int(_k[1:]) for _k in per.keys()
                if isinstance(_k, str)
                and _k.startswith('M')
                and _k[1:].isdigit()
            )
            _next_idx = (_m_ints[-1] + 1) if _m_ints else 1
            data['next_period'] = 'M' + str(_next_idx)
            data['generated_at_utc'] = _dt.now(_tz.utc).isoformat()
            with open(path, 'w', encoding='utf-8') as _fh:
                _json.dump(data, _fh, ensure_ascii=False, indent=2)
            try:
                self._toast(f'طلا جدید ثبت شد: {value:,.0f}', kind='success')
            except Exception:
                pass
        except Exception as _e:
            import logging
            logging.getLogger(__name__).error(f'gold save failed: {_e}')

    @staticmethod
    def _get_last_5_m_labels(panel_rows):
        """Return up to the latest five valid M labels when at least two exist.

        Partial windows are intentional: 1m uses two, 3m four, and 5m
        five latest available M observations. Numeric M ordering is retained;
        unexpected label jumps do not block a window. O-prefix remains rejected.
        """
        import re as _re21b
        if not isinstance(panel_rows, list) or not panel_rows:
            return None
        _valid = []
        for _r in panel_rows:
            if not isinstance(_r, dict):
                continue
            _lbl = _r.get('label')
            if not isinstance(_lbl, str):
                continue
            _m = _re21b.match(r'^M([1-9]\d{0,2})$', _lbl.strip())
            if _m:
                _valid.append((int(_m.group(1)), _lbl))
            # app_F22d: O-alias rejected (owner 2026-11-09: complete removal).
            # Non-M labels (O*, W*, etc.) silently skipped. Rationale:
            # F22a migrated all panels to M-only; any O label appearing
            # here indicates stale data. Skip is safer than silent convert.
        if len(_valid) < 2:
            return None
        _valid.sort(key=lambda x: x[0])
        _last5 = _valid[-5:]
        return [_lbl for _ord, _lbl in _last5]

    @staticmethod
    def _get_benchmark_window_metadata(benchmark_periods):
        """Return benchmark windows over latest 2/4/5 available M observations.

        Original M labels are retained for symbol/benchmark alignment. A
        numeric label jump does not make an otherwise available window fail.
        """
        import re as _re_bm
        valid = {}
        if isinstance(benchmark_periods, dict):
            for key, value in benchmark_periods.items():
                if (isinstance(key, str)
                        and _re_bm.fullmatch(r'M[1-9]\d{0,2}', key)
                        and isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        and value > 0):
                    valid[int(key[1:])] = (key, float(value))
        if not valid:
            return {
                '1m': {'from': None, 'to': None, 'benchmark_return': None},
                '3m': {'from': None, 'to': None, 'benchmark_return': None},
                '5m': {'from': None, 'to': None, 'benchmark_return': None},
            }
        ordered = [valid[k] for k in sorted(valid)]
        output = {}
        for name, observations in (("1m", 2), ("3m", 4), ("5m", 5)):
            window = ordered[-observations:] if len(ordered) >= observations else []
            if window:
                first_key, first_value = window[0]
                last_key, last_value = window[-1]
                output[name] = {
                    'from': first_key,
                    'to': last_key,
                    'benchmark_return': round(last_value / first_value - 1.0, 6),
                }
            else:
                output[name] = {
                    'from': None, 'to': ordered[-1][0],
                    'benchmark_return': None,
                }
        return output

    @staticmethod
    def _index_ranking_eligible(trust_status, price_alignment_status):
        """Ranking requires verified source trust and verified price alignment."""
        return trust_status == "VERIFIED" and price_alignment_status == "ALIGNED"

    @staticmethod
    def _find_data_file(filename):
        """app9: locate a data file in CWD or immediate subfolder.

        Order: CWD first, then sorted subfolders (skip dotfiles).
        Returns absolute path if found, else None.
        """
        import os as _os9
        cwd = _os9.getcwd()
        direct = _os9.path.join(cwd, filename)
        if _os9.path.isfile(direct):
            return direct
        try:
            for entry in sorted(_os9.listdir(cwd)):
                if entry.startswith('.'):
                    continue
                d = _os9.path.join(cwd, entry)
                if not _os9.path.isdir(d):
                    continue
                candidate = _os9.path.join(d, filename)
                if _os9.path.isfile(candidate):
                    return candidate
        except OSError:
            pass
        return None

    def _rebuild_alpha_manual(self):
        """app_F19: save benchmark + gold fields, then rebuild alpha.

        Prior behavior (app10): only called _recompute_alpha_after_benchmark
        with whatever files were already on disk. If user entered new
        benchmark/gold values in the fields but didn't press Enter,
        those values were LOST.

        New behavior (R-04): save both fields first (idempotent — same
        value is a no-op). Then rebuild. Then apply postprocess.
        """
        try:
            # app_F19 (R-04): save benchmark first (idempotent)
            try:
                self._on_benchmark_entered()
            except Exception as _e_sb:
                logger.warning(
                    "app_F19: benchmark save failed (non-fatal): %s",
                    _e_sb)
            # app_F19 (R-04): save gold second (idempotent)
            try:
                self._on_gold_entered()
            except Exception as _e_sg:
                logger.warning(
                    "app_F19: gold save failed (non-fatal): %s",
                    _e_sg)
            # Original rebuild
            self._recompute_alpha_after_benchmark()
            _cmp_path = self._find_data_file(
                'FIS_INDEX_COMPARISON_MONTHLY.json'
            )
            if _cmp_path and os.path.isfile(_cmp_path):
                try:
                    self._toast(
                        'بازسازی آلفا انجام شد',
                        kind='success', duration_ms=2500
                    )
                except Exception:
                    pass
            else:
                try:
                    self._toast(
                        'بازسازی ناموفق — فایل داده پیدا نشد',
                        kind='warning', duration_ms=3500
                    )
                except Exception:
                    pass
        except Exception as _e10:
            import logging as _lg10
            _lg10.getLogger(__name__).error(
                'app10: manual rebuild failed: %s', _e10
            )
            try:
                self._toast(
                    f'خطا در بازسازی: {_e10}',
                    kind='error', duration_ms=4000
                )
            except Exception:
                pass

        # app61: postprocess index (normalize windows + schema v4) [app_F14]
        try:
            import json as _j61
            _p61 = self._find_data_file('FIS_INDEX_COMPARISON_MONTHLY.json')
            if _p61 and os.path.isfile(_p61):
                with open(_p61, 'r', encoding='utf-8') as _fh61:
                    _d61 = _j61.load(_fh61)
                if isinstance(_d61, dict):
                    _M61 = {'mordad':'M4','tir':'M3','ordibehsht':'M1',
                    'khordad':'M2','shahrivar':'M5',
                    'O1':'M1','O2':'M2','O3':'M3','O4':'M4','O5':'M5'}
                    _w61 = _d61.get('windows') or _d61.get('window_definitions') or {}
                    if isinstance(_w61, dict):
                        for _wk61 in ('1m','3m','5m'):
                            _we61 = _w61.get(_wk61)
                            if isinstance(_we61, dict):
                                for _f61 in ('from','to'):
                                    _v61 = _we61.get(_f61)
                                    if isinstance(_v61, str) and _v61 in _M61:
                                        _we61[_f61] = _M61[_v61]
                    _d61['windows'] = _w61
                    _d61.pop('window_definitions', None)
                    _d61['schema_version'] = 'index_comparison_monthly/v4'
                    _d61['generator'] = 'gui_core.app61_v4'
                    _d61.setdefault('method', 'simple_excess_return')
                    _d61.setdefault('basis', 'price_return')
                    import tempfile as _tf61
                    _dir61 = os.path.dirname(_p61) or '.'
                    _fd61, _tmp61 = _tf61.mkstemp(dir=_dir61, prefix='.app61_', suffix='.json.tmp')
                    try:
                        with os.fdopen(_fd61, 'w', encoding='utf-8') as _f61w:
                            _j61.dump(_d61, _f61w, ensure_ascii=False, indent=2)
                        os.replace(_tmp61, _p61)
                    except Exception:
                        try:
                            os.unlink(_tmp61)
                        except Exception:
                            pass
        except Exception as _e61:
            import logging as _l61
            _l61.getLogger(__name__).warning('app61 postprocess failed: %s', _e61)

    def _sync_panel_from_trend_ai(self):
        """app_F22i: append missing periods from *_trend_ai.json to panel.

        SAFETY CHECKS (per independent review):
          1. Benchmark M<n> must exist for the target period
          2. Conflict detection: append-only; existing panel rows untouched
          3. score from final_score_canonical (not headline.final_score)
          4. Numeric sort (M10 > M9) via int(label[1:])

        All-or-nothing: if any safety check fails, skip that row.
        Non-fatal: any exception → log warning, continue.
        """
        import glob
        import json as _json_sync
        import shutil as _shutil_sync  # app_F22j: was missing; caused sync to fail
        try:
            _panel_path = self._find_data_file('FIS_PANEL_MONTHLY.json')
            if not _panel_path:
                return
            with open(_panel_path, 'r', encoding='utf-8') as _f:
                _panel = _json_sync.load(_f)
            _rows = _panel.get('panel', [])
            if not isinstance(_rows, list):
                return
            _existing = set()
            for _r in _rows:
                if isinstance(_r, dict):
                    _s = str(_r.get('symbol', '')).strip().upper()
                    _l = str(_r.get('label', '')).strip().upper()
                    if _s and _l:
                        _existing.add((_s, _l))
            # Load benchmark for M<n> availability check
            _bench_path = self._find_data_file('FIS_BENCHMARK_DATA.json')
            _bench_per = {}
            if _bench_path:
                try:
                    with open(_bench_path, 'r', encoding='utf-8') as _bf:
                        _bench = _json_sync.load(_bf)
                    _bench_per = _bench.get('per_period', {}) or {}
                except Exception:
                    _bench_per = {}
            _added = 0
            _skipped_no_bench = 0
            _skipped_conflict = 0
            # app_F22j: search trend_ai in CWD + recursive + _comparison_folder
            _trend_files = set()
            _search_dirs = [os.getcwd()]
            _cf = getattr(self, '_comparison_folder', None)
            if _cf and isinstance(_cf, str) and os.path.isdir(_cf):
                _search_dirs.append(_cf)
            for _d in _search_dirs:
                _trend_files.update(glob.glob(
                    os.path.join(_d, "*_trend_ai.json")))
                _trend_files.update(glob.glob(
                    os.path.join(_d, "**", "*_trend_ai.json"),
                    recursive=True))
            for _tp_path in sorted(_trend_files):
                try:
                    with open(_tp_path, 'r', encoding='utf-8') as _tf:
                        _data = _json_sync.load(_tf)
                except Exception:
                    continue
                _sym = str(_data.get('symbol', '')).strip().upper()
                if not _sym:
                    continue
                _periods = _data.get('periods', [])
                if not isinstance(_periods, list):
                    continue
                for _p in _periods:
                    if not isinstance(_p, dict):
                        continue
                    _lbl = str(_p.get('period', '')).strip().upper()
                    import re as _re_sync
                    if not _re_sync.match(r'^M[1-9]\d{0,2}$', _lbl):
                        continue
                    # Safety 2: conflict detection (append-only)
                    if (_sym, _lbl) in _existing:
                        _skipped_conflict += 1
                        continue
                    # Safety 1: benchmark M<n> must exist
                    if _lbl not in _bench_per:
                        _skipped_no_bench += 1
                        continue
                    # Extract price from key_metrics
                    _km = _p.get('key_metrics', {})
                    if not isinstance(_km, dict):
                        continue
                    _price = _km.get('price')
                    if not (isinstance(_price, (int, float))
                            and not isinstance(_price, bool)
                            and _price > 0):
                        continue
                    # Safety 3: score from final_score_canonical
                    _score = _p.get('final_score_canonical')
                    if not isinstance(_score, (int, float)):
                        _score = None
                    _md = _p.get('metadata', {})
                    if not isinstance(_md, dict):
                        _md = {}
                    _date = _md.get('analysis_date')
                    _rows.append({
                        'symbol': _sym,
                        'label': _lbl,
                        'price': float(_price),
                        'score': _score,
                        'date': _date,
                        'month': None,
                        'original_label': _lbl,
                        '_source': 'app_F22i_sync',
                        '_source_file': _tp_path,
                    })
                    _existing.add((_sym, _lbl))
                    _added += 1
            if _added > 0:
                # Safety 4: numeric sort per symbol (M10 > M9)
                def _sort_key(_r):
                    _s = str(_r.get('symbol', '')).strip().upper()
                    _l = str(_r.get('label', '')).strip().upper()
                    try:
                        _ord = int(_l[1:]) if _l.startswith('M') else 0
                    except (ValueError, IndexError):
                        _ord = 0
                    return (_s, _ord)
                _rows.sort(key=_sort_key)
                _panel['panel'] = _rows
                _panel['_sync_note'] = (
                    "app_F22i (2026-11-09): synced {} new periods from "
                    "trend_ai. skipped_no_bench={}, skipped_conflict={}. "
                    "Append-only, existing rows untouched.".format(
                        _added, _skipped_no_bench, _skipped_conflict
                    )
                )
                _bak = _panel_path + ".before_F22i"
                if not os.path.isfile(_bak):
                    _shutil_sync.copy2(_panel_path, _bak)
                with open(_panel_path, 'w', encoding='utf-8') as _pf:
                    _json_sync.dump(_panel, _pf, ensure_ascii=False, indent=2)
                import logging as _lg_sync
                _lg_sync.getLogger(__name__).info(
                    "app_F22i: appended %d rows to panel (skipped_no_bench=%d, "
                    "skipped_conflict=%d)",
                    _added, _skipped_no_bench, _skipped_conflict,
                )
        except Exception as _e_sync:
            import logging as _lg_err
            _lg_err.getLogger(__name__).warning(
                "app_F22i: panel sync failed (non-fatal): %s", _e_sync,
            )

    def _recompute_alpha_after_benchmark(self):
        """PATCH p213_010: rebuild FIS_INDEX_COMPARISON_MONTHLY.json
        by running p213_007 logic inline. Best-effort, non-fatal.
        """
        # app_F22i: sync panel from trend_ai before recompute
        try:
            self._sync_panel_from_trend_ai()
        except Exception as _e_sync_outer:
            import logging as _lg_outer
            _lg_outer.getLogger(__name__).warning(
                "app_F22i: sync call failed (non-fatal): %s", _e_sync_outer,
            )
        try:
            import json as _json
            _panel_path = self._find_data_file('FIS_PANEL_MONTHLY.json')
            if not _panel_path:
                import logging as _lg9p
                _lg9p.getLogger(__name__).warning(
                    'app9: FIS_PANEL_MONTHLY.json not found in CWD or '
                    'subfolders; alpha recompute skipped'
                )
                # M-03 (app8): surface to user, not just log
                try:
                    self._toast(
                        'پنل شاخص یافت نشد — بازسازی آلفا انجام نشد',
                        kind='warning', duration_ms=3500
                    )
                except Exception:
                    pass
                return
            with open(_panel_path, 'r', encoding='utf-8') as _fh:
                _panel = _json.load(_fh)

            # Patch6: compare active Trend AI prices against the Panel before
            # trusting either comparison path. Existing panel rows remain
            # immutable; conflicts are recorded and fail closed.
            _alignment_paths = set()
            _alignment_dirs = [os.getcwd()]
            _alignment_folder = getattr(self, '_comparison_folder', None)
            if isinstance(_alignment_folder, str) and os.path.isdir(_alignment_folder):
                _alignment_dirs.append(_alignment_folder)
            import glob as _glob_align
            for _ad in _alignment_dirs:
                _alignment_paths.update(_glob_align.glob(os.path.join(_ad, '**', '*_trend_ai.json'), recursive=True))
            try:
                from comparison_price_alignment import build_price_alignment_audit
                _alignment_audit = build_price_alignment_audit(_panel, sorted(_alignment_paths))
                _alignment_path = os.path.join(os.path.dirname(_panel_path) or '.', 'FIS_COMPARISON_PRICE_ALIGNMENT_AUDIT.json')
                with open(_alignment_path, 'w', encoding='utf-8') as _af:
                    _json.dump(_alignment_audit, _af, ensure_ascii=False, indent=2)
                _alignment_map = {
                    str(_ae.get('symbol', '')).strip().upper(): _ae
                    for _ae in (_alignment_audit.get('per_symbol') or [])
                    if isinstance(_ae, dict) and _ae.get('symbol')
                }
            except Exception as _alignment_error:
                _alignment_map = {}
                import logging as _align_log
                _align_log.getLogger(__name__).warning(
                    'Patch6 price alignment audit failed; comparisons will remain conservative: %s',
                    _alignment_error)

            _bench_path_rc = self._find_data_file('FIS_BENCHMARK_DATA.json')
            if not _bench_path_rc:
                import logging as _lg9b
                _lg9b.getLogger(__name__).warning(
                    'app9: FIS_BENCHMARK_DATA.json not found in CWD or '
                    'subfolders; alpha recompute skipped'
                )
                # M-03 (app8): surface to user
                try:
                    self._toast(
                        'داده شاخص یافت نشد — بازسازی آلفا انجام نشد',
                        kind='warning', duration_ms=3500
                    )
                except Exception:
                    pass
                return
            with open(_bench_path_rc, 'r', encoding='utf-8') as _fh:
                _bench_raw = _json.load(_fh)
            # app_F22d: O completely removed from _per construction.
            # Prior _m2m had two bugs:
            #   (a) copied only M1..M5, silently breaking 6+ period
            #       symbols (benchmark M5->M6 lookup failed -> None)
            #   (b) kept dead O mappings after F22a removed O keys
            #       from benchmark JSON
            # Now: copy ALL M-prefixed keys with numeric values,
            # allowing M6, M7, ..., M999 without further code change.
            _per = {}
            _bench_per = _bench_raw.get('per_period', {}) or {}
            for _mk, _mv in _bench_per.items():
                if (isinstance(_mk, str)
                        and _mk.startswith('M')
                        and _mk[1:].isdigit()
                        and isinstance(_mv, (int, float))
                        and not isinstance(_mv, bool)):
                    _per[_mk] = float(_mv)
            # recompute alpha
            # app_F21c: header benchmark_returns from 5-period canonical
            # (M4->M5, M3->M5, M1->M5). For 6+ period symbols, per-symbol
            # benchmark_labels_used will reflect their own last-5.
            def _bret(_from_lbl, _to_lbl):
                if _from_lbl in _per and _to_lbl in _per:
                    return round(_per[_to_lbl] / _per[_from_lbl] - 1.0, 6)
                return None

            # app_F21c: _window_semantics block (per R-03=A, ADR-026)
            _window_semantics = {
                "1m": "last-2 available M observations (1 observed transition)",
                "3m": "last-4 available M observations (3 observed transitions)",
                "5m": "last-5 available M observations (4 observed transitions)",
                "benchmark_alignment": "symbol M<n> -> benchmark M<n> by position",
                "per_symbol_dynamic": True,
                "nominal_assumption": (
                    "header windows.* describe M1..M5 (5-period symbols). "
                    "For 6+ period symbols, actual windows shift right by "
                    "(n_periods - 5). Consumers computing per-symbol alpha "
                    "should recompute benchmark_return from "
                    "FIS_BENCHMARK_DATA.per_period using the symbol's own "
                    "last-5 labels."
                ),
                "o_alias_deprecated_since": "2026-11-09 (owner directive: complete removal)",
                "note": "Symbols with >=2 periods are included; windows use the latest available M observations in numeric order. Unexpected label jumps are not treated as missing slots.",
            }

            def _map_panel_to_bm(_panel_lbl):
                """app_F21c: benchmark alignment via _map_panel_to_bm."""
                # app_F22d: O deprecated 2026-11-09; identity passthrough.
                # Prior F21c version converted 'O<n>' -> 'M<n>'. Since
                # F22a migrated all panels to M-only, O labels never
                # reach this function. Kept as identity for backward
                # compat with external callers that might still pass O.
                return _panel_lbl

            # Header windows follow the latest benchmark M, not a hard-coded
            # M5 ceiling. Per-symbol window_metadata remains authoritative for
            # symbols whose available history differs from the shared panel.
            _benchmark_windows = self._get_benchmark_window_metadata(_per)
            # group panel
            _by = {}
            for _r in _panel.get('panel', []):
                _s = str(_r.get('symbol', '')).strip().upper()
                if _s:
                    _by.setdefault(_s, []).append(_r)
            _results = []
            _skipped_lt5_count = 0
            _warn_path = self._find_data_file('FIS_SPLIT_ADJUSTMENT_AUDIT.json')
            _split = {}
            if not _warn_path:
                import logging as _lg13
                _lg13.getLogger(__name__).warning(
                    'app13: FIS_SPLIT_ADJUSTMENT_AUDIT.json not found '
                    'in CWD or subfolders; all symbols will be unverified'
                )
            if _warn_path and os.path.isfile(_warn_path):
                try:
                    with open(_warn_path, 'r', encoding='utf-8') as _fh:
                        _sd = _json.load(_fh)
                    for _e in _sd.get('per_symbol', []):
                        _sk = str(_e.get('symbol', '')).strip().upper()
                        if _sk:
                            _split[_sk] = _e.get('status')
                except Exception:
                    pass
            for _sym, _rows in _by.items():
                _by_label = {r.get('label'): r for r in _rows
                             if r.get('label')}
                def _ret(_m1, _m2):
                    _r1 = _by_label.get(_m1); _r2 = _by_label.get(_m2)
                    if not _r1 or not _r2: return None
                    _p1 = _r1.get('price'); _p2 = _r2.get('price')
                    if (isinstance(_p1, (int, float)) and _p1 > 0
                            and isinstance(_p2, (int, float)) and _p2 > 0):
                        return (_p2/_p1) - 1
                    return None
                # app_F21c: dynamic window computation
                # Owner M contract v1.1: use the last 2/4/5 AVAILABLE
                # observations. Unexpected M label jumps do not create
                # artificial unavailable windows; original labels remain
                # attached to the return metadata for audit.
                _last5_lbl = self._get_last_5_m_labels(_rows)
                if _last5_lbl is None:
                    # Fewer than two observations: no return window exists.
                    _skipped_lt5_count += 1
                    continue
                _w1_pair = ((_last5_lbl[-2], _last5_lbl[-1])
                            if len(_last5_lbl) >= 2 else (None, None))
                _w3_pair = ((_last5_lbl[-4], _last5_lbl[-1])
                            if len(_last5_lbl) >= 4 else (None, None))
                _w5_pair = ((_last5_lbl[0], _last5_lbl[-1])
                            if len(_last5_lbl) >= 5 else (None, None))
                _w1_from, _w1_to = _w1_pair
                _w3_from, _w3_to = _w3_pair
                _w5_from, _w5_to = _w5_pair

                _s1 = _ret(_w1_from, _w1_to) if _w1_from and _w1_to else None
                _s3 = _ret(_w3_from, _w3_to) if _w3_from and _w3_to else None
                _s5 = _ret(_w5_from, _w5_to) if _w5_from and _w5_to else None

                # Benchmark windows use the same available M observation labels.
                _b1_from = _map_panel_to_bm(_w1_from) if _w1_from else None
                _b1_to = _map_panel_to_bm(_w1_to) if _w1_to else None
                _b3_from = _map_panel_to_bm(_w3_from) if _w3_from else None
                _b3_to = _map_panel_to_bm(_w3_to) if _w3_to else None
                _b5_from = _map_panel_to_bm(_w5_from) if _w5_from else None
                _b5_to = _map_panel_to_bm(_w5_to) if _w5_to else None
                _b1 = (_bret(_b1_from, _b1_to) if _b1_from and _b1_to else None)
                _b3 = (_bret(_b3_from, _b3_to) if _b3_from and _b3_to else None)
                _b5 = (_bret(_b5_from, _b5_to) if _b5_from and _b5_to else None)

                _a1 = (_s1 - _b1) if (_s1 is not None and _b1 is not None) else None
                _a3 = (_s3 - _b3) if (_s3 is not None and _b3 is not None) else None
                _a5 = (_s5 - _b5) if (_s5 is not None and _b5 is not None) else None

                # app_F21c: per-symbol benchmark_labels_used
                _bench_used = {
                    '1m': [_b1_from, _b1_to] if (_b1_from and _b1_to) else None,
                    '3m': [_b3_from, _b3_to] if (_b3_from and _b3_to) else None,
                    '5m': [_b5_from, _b5_to] if (_b5_from and _b5_to) else None,
                }
                # app31 (Stage 2): build per-window metadata BEFORE
                # alpha computation so it can be attached to the
                # result row. Prior bug: _bench_used computed but
                # never persisted.
                _window_metadata_per_sym = _app31_build_window_metadata(
                    _bench_used, _by_label,
                    _s1, _s3, _s5,
                    _b1, _b3, _b5,
                )
                _split_status = _split.get(_sym)
                # app_F02 (2026-11-08): config-driven price integrity
                # classification. Replaces hardcoded _jump_threshold_11=0.9.
                # Fixes bug 3.2 (VERIFIED exemption). See ADR-026.
                _pi_cfg = self.config.get('price_integrity', default={}) or {}
                _suspect_thr = float(_pi_cfg.get('suspect_threshold', 0.50))
                _extreme_thr = float(_pi_cfg.get('extreme_threshold', 1.00))
                _iso_thr = float(_pi_cfg.get('isolation_ratio_threshold', 3.0))
                _min_trans_median = int(_pi_cfg.get('min_transitions_for_median', 3))

                # app_F06 (2026-11-08): skip-null with cumulative jump.
                # Before: null prices skipped; jumps between non-adjacent
                # periods lost. After: track last valid price, jump
                # from last-valid to next-valid even if intermediate null.
                # app_F22c (2026-11-09): dynamic labels via _last5_lbl.
                # Prior: hardcoded ['O1'..'O5'] which coincidentally worked
                # with O-panel but silently failed after F22a panel migration
                # (O->M). O-keyed _by_label lookups returned None -> jumps
                # empty -> all NORMAL -> SUSPECTED collapsed to REVIEW_REQUIRED.
                _months_order_11 = _last5_lbl if _last5_lbl else []
                _jumps_abs = []
                _prev_valid_price = None
                for _ji_11 in range(len(_months_order_11)):
                    _jp_11 = _by_label.get(_months_order_11[_ji_11])
                    if not _jp_11:
                        continue
                    _jv_11 = _jp_11.get('price')
                    if not (isinstance(_jv_11, (int, float))
                            and _jv_11 > 0):
                        continue
                    if _prev_valid_price is not None:
                        _jret_11 = _jv_11 / _prev_valid_price - 1
                        _jumps_abs.append(abs(float(_jret_11)))
                    _prev_valid_price = _jv_11

                # Compute max and median
                _max_abs_jump = max(_jumps_abs) if _jumps_abs else 0.0
                if len(_jumps_abs) >= _min_trans_median:
                    _sorted_j = sorted(_jumps_abs)
                    _n_j = len(_sorted_j)
                    if _n_j % 2 == 1:
                        _median_abs_jump = _sorted_j[_n_j // 2]
                    else:
                        _median_abs_jump = (_sorted_j[_n_j // 2 - 1] + _sorted_j[_n_j // 2]) / 2.0
                else:
                    _median_abs_jump = None

                if _median_abs_jump is not None and _median_abs_jump > 1e-9:
                    _isolation_ratio = _max_abs_jump / _median_abs_jump
                else:
                    _isolation_ratio = None

                # Determine return_pattern
                if _max_abs_jump < _suspect_thr:
                    _return_pattern = 'NORMAL'
                elif _max_abs_jump >= _extreme_thr:
                    _return_pattern = 'EXTREME'
                elif _isolation_ratio is not None and _isolation_ratio >= _iso_thr:
                    _return_pattern = 'LARGE_ISOLATED'
                else:
                    _return_pattern = 'LARGE_CONTINUOUS'

                # Determine trust_status (3-field model per ADR-026)
                if _split_status == 'SUSPECTED':
                    if _return_pattern == 'EXTREME':
                        _trust_status = 'SUSPECTED'
                        _trust_reason = 'audit_suspected;current_extreme'
                    elif _return_pattern == 'LARGE_ISOLATED':
                        _trust_status = 'SUSPECTED'
                        _trust_reason = 'audit_suspected;current_isolated'
                    elif _return_pattern == 'LARGE_CONTINUOUS':
                        _trust_status = 'REVIEW_REQUIRED'
                        _trust_reason = 'audit_suspected;current_continuous'
                    else:
                        _trust_status = 'REVIEW_REQUIRED'
                        _trust_reason = 'audit_suspected;current_normal'
                elif _split_status == 'VERIFIED':
                    # BUG 3.2 FIX: even VERIFIED symbols must check current data
                    if _return_pattern in ('EXTREME', 'LARGE_ISOLATED'):
                        _trust_status = 'SUSPECTED'
                        _trust_reason = 'audit_verified;current_suspicious'
                    elif _return_pattern == 'LARGE_CONTINUOUS':
                        _trust_status = 'REVIEW_REQUIRED'
                        _trust_reason = 'audit_verified;current_continuous'
                    else:
                        _trust_status = 'VERIFIED'
                        _trust_reason = 'audit_verified;current_normal'
                else:
                    if _return_pattern in ('EXTREME', 'LARGE_ISOLATED'):
                        _trust_status = 'SUSPECTED'
                        _trust_reason = 'no_audit;current_suspicious'
                    else:
                        # Absence of a split audit is missing evidence, not
                        # positive proof that the series is split-clean.
                        _trust_status = 'REVIEW_REQUIRED'
                        _trust_reason = 'split_audit_missing'

                _price_alignment = _alignment_map.get(_sym) or {}
                _price_alignment_status = _price_alignment.get('status')
                if _price_alignment_status != 'ALIGNED':
                    if _trust_status != 'SUSPECTED':
                        _was_verified = (_trust_status == 'VERIFIED')
                        _trust_status = 'REVIEW_REQUIRED'
                        if _price_alignment_status in ('MISMATCH', 'PARTIAL'):
                            _trust_reason = 'trend_panel_price_mismatch'
                        elif _price_alignment_status == 'AMBIGUOUS':
                            _trust_reason = 'trend_panel_price_alignment_ambiguous'
                        elif _was_verified:
                            _trust_reason = 'price_alignment_not_verified'

                # Ranking requires BOTH split/source trust and independently
                # verified Trend-AI/Panel price alignment. Missing alignment
                # evidence is not a pass.
                _eligible_for_ranking = self._index_ranking_eligible(
                    _trust_status, _price_alignment_status
                )

                # Map trust_status -> alpha_status (backward compat)
                if _trust_status == 'VERIFIED':
                    _alpha_status = 'verified'
                    _warn = None
                elif _trust_status == 'REVIEW_REQUIRED':
                    _alpha_status = 'unverified'
                    _warn = 'UNVERIFIED_DATA'
                elif _trust_status == 'SUSPECTED':
                    _alpha_status = 'suspected'
                    _warn = 'SUSPECTED_PRICE_JUMP'
                else:
                    _alpha_status = 'suspected'
                    _warn = 'INVALID_DATA'
                _last = _by_label.get(_last5_lbl[-1]) if _last5_lbl else None
                # PATCH-08b (D-05 Option A+): mask suspected alphas.
                #   suspected  : alpha=null, raw=X, usable=null
                #   unverified : alpha=X,    raw=X, usable=null
                #   verified   : alpha=X,    raw=X, usable=X
                def _shape_08(val, status):
                    if val is None:
                        return (None, None, None)
                    _raw08 = round(val, 6)
                    # app19: D-04 durability fix. Contract v1.3.0
                    # requires alpha = alpha_raw for ALL statuses.
                    # Data-quality distinction lives in 'warning'.
                    return (_raw08, _raw08, _raw08)
                _a1_pub, _a1_raw, _a1_use = _shape_08(_a1, _alpha_status)
                _a3_pub, _a3_raw, _a3_use = _shape_08(_a3, _alpha_status)
                _a5_pub, _a5_raw, _a5_use = _shape_08(_a5, _alpha_status)
                _results.append({
                    'symbol': _sym,
                    # app_F22k_v2 (2026-11-09): expose panel count + window labels
                    '_panel_period_count': len(_rows),
                    '_window_labels': list(_last5_lbl) if _last5_lbl else [],
                    # app31 (Stage 2): per-window metadata audit trail.
                    # Each alpha_*m value can now be traced back to its
                    # actual from_period / to_period / stock_return /
                    # benchmark_return per window.
                    'window_metadata': _window_metadata_per_sym,
                    'bench_used': _bench_used,
                    'score': _last.get('score') if _last else None,
                    'alpha_1m': _a1_pub,
                    'alpha_3m': _a3_pub,
                    'alpha_5m': _a5_pub,
                    'alpha_1m_raw': _a1_raw,
                    'alpha_3m_raw': _a3_raw,
                    'alpha_5m_raw': _a5_raw,
                    'alpha_1m_usable': _a1_use,
                    'alpha_3m_usable': _a3_use,
                    'alpha_5m_usable': _a5_use,
                    'warning': _warn,
                    'alpha_status': _alpha_status,
                    # app_F02 (2026-11-08): 3-field trust model (ADR-026)
                    'trust_status': _trust_status,
                    'return_pattern': _return_pattern,
                    'eligible_for_ranking': _eligible_for_ranking,
                    'trust_reason': _trust_reason,
                    'price_alignment_status': _price_alignment_status,
                    'price_alignment_mismatch_periods': list(_price_alignment.get('mismatch_periods') or []),
                    'price_alignment_trend_only_periods': list(_price_alignment.get('trend_only_periods') or []),
                    'max_abs_jump': round(_max_abs_jump, 4) if _max_abs_jump else None,
                    'median_abs_jump': round(_median_abs_jump, 4) if _median_abs_jump is not None else None,
                    'isolation_ratio': round(_isolation_ratio, 4) if _isolation_ratio is not None else None,
                })
            _trust_counts = {'VERIFIED': 0, 'REVIEW_REQUIRED': 0,
                            'SUSPECTED': 0, 'INVALID': 0}
            for _r in _results:
                _ts = _r.get('trust_status')
                if _ts in _trust_counts:
                    _trust_counts[_ts] += 1
            _out = {
                'schema_version': 'index_comparison_monthly/v4',
                'status': 'REBUILT_FROM_CURRENT_PANEL',
                '_r3_cache_policy': {
                    'previous_M5_cache_invalidated': True,
                    'active_panel_source': 'FIS_PANEL_MONTHLY.json',
                    'benchmark_axis': 'shared_M_ordinal',
                    'ranking_requires_price_alignment': True,
                },
                'generated_at_utc': datetime.now(timezone.utc).isoformat(),
                'generator': 'gui_core.auto_recompute',
                'index_name': 'TEDPIX',
                'benchmark': 'TEDPIX',
                'method': 'simple_excess_return',
                'basis': 'price_return',
                'windows': _benchmark_windows,
                '_windows_nominal_for_5_period_only': False,
                '_windows_nominal_note': (
                    "Header windows use the latest available observations "
                    "on the shared benchmark M-axis. Per-symbol window_metadata "
                    "remains authoritative where history is shorter or non-overlapping. "
                    "Unexpected M label jumps are audit metadata, not missing slots."
                ),
                '_window_semantics': _window_semantics,
                # app19: D-06 coverage block
                'coverage': {
                    '1m': {
                        'usable': sum(1 for r in _results if r.get('alpha_1m') is not None),
                        'total': len(_results),
                    },
                    '3m': {
                        'usable': sum(1 for r in _results if r.get('alpha_3m') is not None),
                        'total': len(_results),
                    },
                    '5m': {
                        'usable': sum(1 for r in _results if r.get('alpha_5m') is not None),
                        'total': len(_results),
                    },
                },
                'trust_distribution': _trust_counts,
                'price_alignment_audit_summary': (_alignment_audit.get('summary') if isinstance(locals().get('_alignment_audit'), dict) else {}),
                'skipped_lt2_periods': _skipped_lt5_count,
                'skipped_lt5_periods': _skipped_lt5_count,  # legacy field name; now means <2 usable periods
                '_window_dynamic': True,
                '_note': 'app_F21c/F21d + final comparison hardening: M-only labels; symbols with >=2 periods included; 1m/3m/5m windows require 2/4/5 consecutive periods respectively',
                'results': _results,
            }
            import tempfile as _tempfile_icm
            import os as _os_icm
            _target_path = 'FIS_INDEX_COMPARISON_MONTHLY.json'
            _abs_target = _os_icm.path.abspath(_target_path)
            _target_dir = _os_icm.path.dirname(_abs_target) or '.'
            _fd_icm, _tmp_path = _tempfile_icm.mkstemp(
                dir=_target_dir, prefix='.icm_', suffix='.json.tmp')
            try:
                with _os_icm.fdopen(_fd_icm, 'w', encoding='utf-8') as _fh:
                    # app60d: normalize windows + schema before write
                    _PERSIAN_MAP = {'mordad': 'M4', 'tir': 'M3',
                            'ordibehsht': 'M1', 'khordad': 'M2',
                            'shahrivar': 'M5',
                            'O1': 'M1', 'O2': 'M2', 'O3': 'M3',
                            'O4': 'M4', 'O5': 'M5'}
                    try:
                        if isinstance(_out, dict):
                            _win = _out.get('windows') or _out.get('window_definitions') or {}
                            if isinstance(_win, dict):
                                for _wk in ('1m', '3m', '5m'):
                                    _we = _win.get(_wk)
                                    if isinstance(_we, dict):
                                        for _fld in ('from', 'to'):
                                            _v = _we.get(_fld)
                                            if isinstance(_v, str) and _v in _PERSIAN_MAP:
                                                _we[_fld] = _PERSIAN_MAP[_v]
                            _out['windows'] = _win
                            _out.pop('window_definitions', None)
                            _out['schema_version'] = 'index_comparison_monthly/v4'
                            _out['generator'] = 'gui_core.app60d_v3'
                            _out.setdefault('method', 'simple_excess_return')
                            _out.setdefault('basis', 'price_return')
                    except Exception:
                        pass
                    _json.dump(_out, _fh, ensure_ascii=False, indent=2)
                _os_icm.replace(_tmp_path, _target_path)
            except Exception:
                try:
                    _os_icm.unlink(_tmp_path)
                except Exception:
                    pass
                raise
        except Exception as _e:
            import logging
            logging.getLogger(__name__).warning(f'auto-recompute alpha failed: {_e}')

    def _validate_inflation(self):
        try:
            infl_val = float(self.infl.get())
        except Exception:
            messagebox.showerror(fa("خطا"), fa("نرخ تورم نامعتبر است."))
            return False
        if not math.isfinite(infl_val):
            messagebox.showerror(fa("خطا"), fa("نرخ تورم نامعتبر است."))
            return False
        if infl_val < 0 or infl_val > 1000:
            messagebox.showerror(fa("خطا"), fa("نرخ تورم باید بین 0 تا 1000 درصد باشد."))
            return False
        return True

    def _validate_inputs(self):
        errors = []
        for i, state in enumerate(self.tab_manager.tabs if self.tab_manager else []):
            period_name = state.period_info.get('name', f'دوره {i+1}')
            if self.mode.get() == "portfolio":
                try:
                    period_name = state.entries.get('symbol', tk.StringVar()).get().strip() or f'سهم {i+1}'
                except Exception:
                    pass

            if self.mode.get() == 'portfolio':
                _hidden_period_key = state.data.get('period_key')
                if _hidden_period_key not in (None, ''):
                    try:
                        _normalize_monthly_period_key(_hidden_period_key)
                    except ValueError as exc:
                        errors.append(f"{period_name}: {exc}")

            for key, ent in state.entries.items():
                try:
                    raw = ent.get().strip()
                except Exception:
                    continue

                rule = self.field_rules.get(key)

                if rule is None:
                    if key == 'last_update':
                        # اعتبارسنجی تاریخ اختیاری
                        if raw:
                            try:
                                datetime.fromisoformat(raw)
                            except ValueError:
                                errors.append(f"{period_name}: تاریخ داده نامعتبر است (YYYY-MM-DD)")
                        continue
                    else:
                        errors.append(f"{period_name}: فیلد ناشناخته: {key}")
                        continue

                if key == 'period_key':
                    if not raw:
                        if rule.required and self.mode.get() != "trend":
                            errors.append(
                                f"{period_name}: شناسه دوره مالی (M1..M999) الزامی است؛ "
                                "تاریخ تحلیل جایگزین آن نیست."
                            )
                    else:
                        try:
                            _normalize_monthly_period_key(raw)
                        except ValueError as exc:
                            errors.append(f"{period_name}: {exc}")
                    continue

                if key == 'symbol' or rule.unit == FieldUnit.RAW:
                    continue

                if not raw:
                    if rule.required:
                        errors.append(f"{period_name}: {fa(rule.display_name)} الزامی است")
                    continue

                val = parse_numeric(raw)
                if val is None:
                    errors.append(
                        f"{period_name}: {fa(rule.display_name)} مقدار عددی معتبر نیست (ورودی: '{raw}')"
                    )
                    continue
                if not math.isfinite(val):
                    errors.append(
                        f"{period_name}: {fa(rule.display_name)} مقدار نامتناهی است"
                    )
                    continue

        return errors

    def _extract_row_data(self, idx):
        if idx >= len(self.entries):
            return None
        data = {}
        state = self.tab_manager.tabs[idx] if self.tab_manager and idx < len(self.tab_manager.tabs) else None
        fresh_fields = set(state.fresh_fields) if state else set()
        for k, e in self.entries[idx].items():
            raw_val = e.get().strip()
            if k == 'symbol':
                data[k] = raw_val if raw_val else None
                continue
            # Phase 3.5b: industry is a raw string, not numeric
            if k == 'industry':
                data[k] = raw_val if raw_val else None
                continue
            if k == 'period_key':
                data[k] = _normalize_monthly_period_key(raw_val)
                continue
            # Stage 5 app92: process date fields (analysis_date, last_update)
            if k in ('analysis_date', 'last_update'):
                if raw_val:
                    try:
                        dt = datetime.fromisoformat(raw_val)
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        val = dt
                    except ValueError:
                        logger.warning("Invalid date for field 'last_update' in row %d: '%s'", idx, raw_val)
                        val = None
                else:
                    val = None
                data[k] = val
                continue
            val = parse_numeric(raw_val)
            if val is not None and not math.isfinite(val):
                raise ValueError(f"Non-finite value for field '{k}' in row {idx}")
            # Empty form cells are ordinary missing data (None), not malformed
            # user input. Warn only when a non-empty token fails numeric parsing.
            if val is None and raw_val:
                logger.warning("Non-numeric value for field '%s' in row %d: '%s'", k, idx, raw_val)
            data[k] = val
            if val is not None and k not in getattr(state, 'inherited_fields', set()):
                prev_raw = state.data.get(k, '') if state else ''
                if raw_val != prev_raw:
                    fresh_fields.add(k)
        # M1..M999 is the financial-period ID. Keep it as internal metadata
        # even though it is intentionally not rendered as a separate portfolio
        # field. Prefer persisted explicit identity; a tab label is usable only
        # when it is itself a canonical M identifier. Never infer from dates.
        if state and 'period_key' not in data:
            # All portfolio symbols share the same current M position. Resolve
            # it from the existing M-period tabs; never from row number/date.
            _mode = self.mode.get() if hasattr(self, 'mode') else "portfolio"
            if _mode == "portfolio":
                data['period_key'] = _resolve_portfolio_period_key(
                    getattr(self, 'period_defs', []), state
                )
            else:
                data['period_key'] = _resolve_state_period_key(state)
        data['_fresh_fields'] = list(fresh_fields)
        if state:
            state.fresh_fields = fresh_fields
        return data

    def _extract_all_rows(self):
        rows = []
        rejected = []
        for i in range(len(self.entries)):
            row = self._extract_row_data(i)
            if not row or not row.get('symbol'):
                rejected.append(f"سطر {i+1}: نماد نامعتبر")
                continue
            missing = [f for f in self.mandatory_fields if row.get(f) is None]
            if missing:
                rejected.append(f"سطر {i+1}: فیلدهای اجباری ناقص ({', '.join(missing)})")
                continue
            rows.append(row)
        if rejected:
            messagebox.showwarning(fa("هشدار"), fa("برخی سطرها حذف شدند:\n") + "\n".join(rejected))
        if self.mode.get() == "trend" and rows:
            first_sym = rows[0].get('symbol')
            for i, row in enumerate(rows):
                if row.get('symbol') != first_sym:
                    messagebox.showerror(fa("خطا"), fa(f"نماد در دورهٔ {i+1} با دورهٔ اول یکسان نیست."))
                    return []
        return rows

    def _save_entries(self):
        if self.tab_manager:
            self.data = self.tab_manager.save_all_entries()
        elif self.entries:
            while len(self.data) < len(self.entries):
                self.data.append({})
            for i, ed in enumerate(self.entries):
                for k, e in ed.items():
                    try:
                        self.data[i][k] = e.get().strip()
                    except Exception:
                        pass

    def _change_stock_count(self, delta):
        if self.mode.get() == "trend":
            return
        current = self.n_stocks.get()
        new_val = current + delta
        if new_val >= 1:
            self._save_entries()
            self.n_stocks.set(new_val)
            self._update_tabs()

    def _on_mode_change(self):
        self._save_entries()
        self._orientation_locked = False
        if self.mode.get() == "trend":
            # The M-axis is shared context, not mode-local state. Preserve the
            # existing M1..M999 labels when switching from/to portfolio mode.
            if not self.period_defs:
                self.period_defs = [{'name': 'M1', 'type': 'monthly'}]
            self.m_counter = max(
                (int(p['name'][1:]) for p in self.period_defs
                 if isinstance(p, dict) and isinstance(p.get('name'), str)
                 and re.fullmatch(r'M[1-9]\d{0,2}', p['name'])),
                default=1,
            )
            self.n_stocks.set(1)
            # app20: w_counter kept but never incremented
        else:
            self.n_stocks.set(len(self.data) if self.data else 1)
        self.trend_data_backup = None
        self._build_input()

    def _add_monthly_period(self):
        if self.mode.get() != "trend":
            return
        self._save_entries()
        self.m_counter += 1
        self.period_defs.append({'name': f'M{self.m_counter}', 'type': 'monthly'})
        self.n_stocks.set(len(self.period_defs))
        self._update_tabs()
        # P7-TOAST
        try:
            self._toast(fa(f"دوره M{self.m_counter} اضافه شد"), kind="success")
        except Exception:
            pass

    # app20: biweekly creation removed (deprecated 2026-10-13)

    def _delete_period(self, idx):
        if self.mode.get() != "trend" or len(self.period_defs) <= 1:
            messagebox.showwarning(fa("هشدار"), fa("حداقل یک دوره باید باقی بماند."))
            return
        self._save_entries()
        del self.period_defs[idx]
        if idx < len(self.data):
            del self.data[idx]
        self._renumber_periods()
        self.n_stocks.set(len(self.period_defs))
        self._update_tabs()

    def _rename_period(self, idx, new_label):
        """[app1] Update period display name in state."""
        if idx >= len(self.period_defs):
            return
        self.period_defs[idx]['name'] = new_label

    def _renumber_periods(self):
        """Recalculate the next M counter without renaming existing periods.

        M identifiers are ordinal identities. Deleting M3 must leave M4 as M4;
        compressing the axis would silently change historical period identity.
        """
        ordinals = []
        for period in self.period_defs:
            if not isinstance(period, dict) or period.get('type') != 'monthly':
                continue
            name = period.get('name')
            if isinstance(name, str) and re.fullmatch(r'M[1-9]\d{0,2}', name):
                ordinals.append(int(name[1:]))
        self.m_counter = max(ordinals, default=0)

    def _load_folder(self):
        folder = filedialog.askdirectory(title=fa("پوشه JSON را انتخاب کنید"), parent=self.root)
        if not folder:
            return
        # P7-TOAST: بازخورد شروع
        try:
            self._toast(fa("در حال بارگذاری از پوشه..."), kind="info", duration_ms=1500)
        except Exception:
            pass

        if self.mode.get() == "trend":
            new_periods, errors = FileManager.load_trend_folder(folder)
            if errors:
                msg = "\n".join([f"{e['file']}: {e['error']}" for e in errors[:5]])
                messagebox.showwarning(fa("خطا در برخی فایل‌ها"), msg)
            if not new_periods:
                messagebox.showwarning(fa("هشدار"), fa("داده‌ای استخراج نشد."))
                return
            self._apply_loaded_trend_periods(new_periods)
            # P7-TOAST: موفقیت
            try:
                self._toast(fa(f"{len(new_periods)} دوره بارگذاری شد"), kind="success")
            except Exception:
                pass
        else:
            new_data, errors = FileManager.load_folder(folder, self.mode.get())
            if errors:
                msg = "\n".join([f"{e['file']}: {e['error']}" for e in errors[:5]])
                messagebox.showwarning(fa("خطا در برخی فایل‌ها"), msg)
            if not new_data:
                messagebox.showwarning(fa("هشدار"), fa("داده‌ای استخراج نشد."))
                return
            self._apply_loaded_data(new_data)

    def _apply_loaded_trend_periods(self, new_periods):
        self._save_entries()
        self.period_defs.clear()
        self.m_counter = 0

        # app567: filter out legacy W periods before processing.
        # app20b deprecated W. Previously raised ValueError on load,
        # crashing the GUI. We now filter + warn so legacy files
        # remain loadable (M periods still processed).
        import logging as _lg567
        _n_before_567 = len(new_periods)
        new_periods = [p for p in new_periods
                       if p.get('_period_type', 'monthly') == 'monthly']
        if len(new_periods) < _n_before_567:
            _lg567.getLogger(__name__).warning(
                "app567: dropped %d legacy W period(s); "
                "migrate with app21_migrate_w1.py",
                _n_before_567 - len(new_periods),
            )
        if not new_periods:
            _lg567.getLogger(__name__).error(
                "app567: all periods were legacy W — file not loaded"
            )
            return

        main_symbol = None
        for pd in new_periods:
            sym = pd.get('symbol')
            if sym and str(sym).strip():
                main_symbol = str(sym).strip()
                break

        for period_data in new_periods:
            ptype = period_data.get('_period_type', 'monthly')
            name = period_data.get('_period_name', '')
            if ptype == 'monthly':
                self.m_counter += 1
                # app_F22g (2026-11-09): M-only validation. W/O labels
                # rejected per ADR-002 + owner directive. Prior allowed
                # non-M names to leak into tab titles (e.g., 'W1').
                if not name:
                    name = f"M{self.m_counter}"
                elif not re.match(r'^M[1-9]\d{0,2}$',
                                  str(name).strip().upper()):
                    logger.warning(
                        "app_F22g: rejected non-M period label %r "
                        "-> renamed M%d",
                        name, self.m_counter,
                    )
                    name = f"M{self.m_counter}"
            else:
                # app567: unreachable (filtered above). Defensive
                # net for future regressions; never raises.
                continue
            self.period_defs.append({'name': name, 'type': ptype})

            if not period_data.get('symbol') and main_symbol:
                period_data['symbol'] = main_symbol
            elif period_data.get('symbol'):
                period_data['symbol'] = str(period_data['symbol']).strip()

        self.n_stocks.set(len(new_periods))
        self._update_tabs()

        for i, period_data in enumerate(new_periods):
            if self.tab_manager and i < len(self.tab_manager.tabs):
                TabManager._populate_tab(self.tab_manager.tabs[i], period_data)

        if main_symbol:
            for state in self.tab_manager.tabs:
                if 'symbol' in state.entries:
                    TabManager._set_entry_value(state.entries['symbol'], main_symbol)
                    state.entries['symbol'].configure(state='readonly', readonlybackground=COLORS['readonly_bg'])
                    state.entries['symbol'].locked = True

        # Phase 3.5b: propagate industry from first period that has it
        main_industry = None
        for pd in new_periods:
            ind = pd.get('industry')
            if ind and str(ind).strip():
                main_industry = str(ind).strip()
                break
        if main_industry:
            for state in self.tab_manager.tabs:
                if 'industry' in state.entries:
                    TabManager._set_entry_value(state.entries['industry'], main_industry)
                    state.entries['industry'].configure(
                        state='readonly',
                        readonlybackground=COLORS['readonly_bg'],
                    )
                    state.entries['industry'].locked = True

    def _apply_loaded_data(self, new_data):
        if self.mode.get() == "trend":
            self._apply_loaded_trend_periods(new_data)
            return

        self._save_entries()

        merged = {}
        order = []
        overwritten = []
        for d in self.data:
            sym = (d.get('symbol') or '').strip()
            if sym and sym not in merged:
                order.append(sym)
                merged[sym] = d

        for d in new_data:
            sym = (d.get('symbol') or '').strip()
            if sym:
                if sym in merged:
                    overwritten.append(sym)
                else:
                    order.append(sym)
                merged[sym] = d

        result = []
        for sym in order:
            if sym in merged:
                result.append(merged[sym])

        self.data = result
        self.n_stocks.set(len(self.data))
        self._update_tabs()

        if overwritten:
            # P7-TOAST: جایگزین messagebox
            try:
                n = len(overwritten)
                self._toast(fa(f"{n} نماد تکراری جایگزین شد"), kind="info", duration_ms=3000)
            except Exception:
                pass

    def _save_current_period(self):
        if not self.tab_manager or not self.tab_manager.tabs:
            return
        try:
            idx = self.notebook.index(self.notebook.select())
        except Exception:
            idx = 0
        if idx >= len(self.tab_manager.tabs):
            return
        state = self.tab_manager.tabs[idx]
        data = {}
        for k, e in state.entries.items():
            try:
                data[k] = e.get().strip()
            except Exception:
                data[k] = ''
        data['_fresh_fields'] = list(state.fresh_fields)
        FileManager.save_single(data, parent=self.root)

    def _save_global(self):
        if self.tab_manager:
            entries_list = [state.entries for state in self.tab_manager.tabs]
            if FileManager.save_global(entries_list, self.period_defs, parent=self.root):
                # P7-TOAST: جایگزین messagebox
                try:
                    self._toast(fa(f"{len(entries_list)} دوره ذخیره شد"), kind="success")
                except Exception:
                    pass

    def _load_global(self):
        loaded = FileManager.load_global_files(parent=self.root)
        if not loaded:
            return
        self._apply_loaded_trend_periods(loaded)

    def _restart_app(self):
        """
        ✅ GC-007 (FIX): راه‌اندازی مجدد در همان حالت فعلی (سبد یا روند).
        حالت، تعداد سهام/دوره‌ها، و داده‌ها پاک می‌شوند اما
        کاربر در همان تب (portfolio/trend) باقی می‌ماند.
        """
        if self._analysis_thread and self._analysis_thread.is_alive():
            return

        # ✅ حفظ حالت فعلی (portfolio یا trend)
        current_mode = self.mode.get()

        # پاک‌سازی داده‌های ورودی
        self.infl.set(88.0)

        if current_mode == "trend":
            # حالت روند: یک دورهٔ ماهانهٔ خالی
            self.n_stocks.set(1)
            self.period_defs = [{'name': 'M1', 'type': 'monthly'}]
            self.m_counter = 1
            # app20: w_counter kept but not reset (deprecated)
            self.data = [{}]
        else:
            # حالت سبد: یک سهم خالی
            self.n_stocks.set(1)
            self.data = [{}]

        self.stocks_data_backup = []
        self.trend_data_backup = None
        self.cur_res = []
        self.last_tab_index = 0

        if self._keypad:
            try:
                self._keypad.destroy()
            except Exception:
                pass
            self._keypad = None

        # ✅ self.mode.set(...) حذف شد — همان حالت فعلی حفظ می‌شود
        # _build_input خودش از self.mode.get() استفاده می‌کند
        self._build_input()

    def _set_mode(self, mode):
        if self.mode.get() != mode:
            self.mode.set(mode)
            self._on_mode_change()

    def _update_mode_buttons(self):
        if self.mode.get() == "portfolio":
            self.btn_portfolio.configure(bg=COLORS['primary'], fg="white", relief="sunken")
            self.btn_trend.configure(bg=COLORS['grey'], fg="white", relief="raised")
        else:
            self.btn_portfolio.configure(bg="#78909c", fg="white", relief="raised")
            self.btn_trend.configure(bg="#FF5722", fg="white", relief="sunken")
        self.btn_compare.configure(bg="#8e44ad", fg="white", relief="raised")

    # ══════════════════════════════════════════════════════════════
    # P7-TOAST: اعلان‌های سراسری سیستمی
    # ══════════════════════════════════════════════════════════════
    def _toast(self, message: str, kind: str = "success",
               duration_ms: int = 2200) -> None:
        """
        P7-TOAST: نمایش toast سراسری شبیه اعلان موبایل.

        kind:
          - 'success' (سبز): ✓ کپی شد، ذخیره شد
          - 'info'    (آبی):  ℹ اطلاع
          - 'warning' (نارنجی): ⚠ هشدار
          - 'error'   (سرخ):  ✗ خطای غیرمهلک

        ADR-001: صرفاً نمایش، بدون هیچ اثر روی score/decision.
        """
        import logging as _log
        _logger = _log.getLogger(__name__)

        colors = {
            'success': ('#27ae60', '✓'),
            'info':    ('#2980b9', 'ℹ'),
            'warning': ('#e67e22', '⚠'),
            'error':   ('#c0392b', '✗'),
        }
        bg, icon = colors.get(kind, colors['info'])

        try:
            # بستن toast قبلی (اگر باز است)
            old = getattr(self, '_toast_window', None)
            if old is not None:
                try:
                    old.destroy()
                except Exception:
                    pass
                self._toast_window = None

            toast = tk.Toplevel(self.root)
            toast.overrideredirect(True)
            try:
                toast.attributes('-topmost', True)
            except Exception:
                pass
            try:
                toast.attributes('-alpha', 0.95)
            except Exception:
                pass

            frame = tk.Frame(toast, bg=bg, bd=0, highlightthickness=0)
            frame.pack(fill=tk.BOTH, expand=True)

            tk.Label(
                frame,
                text=f"{icon}  {message}",
                font=("Tahoma", 9, "bold"),
                bg=bg, fg="white",
                padx=22, pady=12,
                justify="right",
                wraplength=420,
            ).pack()

            toast.update_idletasks()
            try:
                root_x = self.root.winfo_rootx()
                root_y = self.root.winfo_rooty()
                root_w = self.root.winfo_width()
            except Exception:
                root_x, root_y, root_w = 100, 100, 400

            toast_w = toast.winfo_reqwidth()
            x = root_x + max(10, (root_w - toast_w) // 2)
            y = root_y + 90
            toast.geometry(f"+{x}+{y}")

            self._toast_window = toast

            def _destroy():
                try:
                    toast.destroy()
                except Exception:
                    pass
                if getattr(self, '_toast_window', None) is toast:
                    self._toast_window = None

            self.root.after(duration_ms, _destroy)
            _logger.info(f"P7-TOAST: [{kind}] {message}")
        except Exception as e:
            _logger.error(f"P7-TOAST: failed: {e}", exc_info=True)

    def _confirm_input_units(self):
        """Require explicit user confirmation of the canonical input scales."""
        entered = []
        for state in (self.tab_manager.tabs if self.tab_manager else []):
            for key, entry in state.entries.items():
                try:
                    raw = entry.get().strip()
                except Exception:
                    raw = ""
                if raw and key in self.field_rules:
                    rule = self.field_rules[key]
                    if getattr(rule, "unit", None) in (
                        FieldUnit.DECIMAL_RATIO, FieldUnit.RATIO,
                        FieldUnit.TOMAN, FieldUnit.BILLION_TOMAN
                    ):
                        entered.append(key)
        if not entered:
            return True
        message = (
            "پیش از تحلیل، مقیاس ورودی‌ها را تأیید کنید:\n\n"
            "• فیلدهای درصدی: مقدار ۳۵ یعنی ۳۵٪؛ مقدار ۰٫۳۵ یعنی ۰٫۳۵٪.\n"
            "• نرخ تورم سالانه نیز به‌صورت درصد وارد می‌شود؛ مثلاً ۸۸ یعنی ۸۸٪.\n"
            "• نسبت‌های اعشاری مانند ROE/ROA: مقدار ۰٫۸۵ یعنی ۸۵٪.\n"
            "• ضرایب P/E، P/B، P/S و نسبت بدهی به حقوق صاحبان سهام: بدون علامت درصد.\n"
            "• قیمت، EPS و DPS: تومان.\n"
            "• درآمد فصلی و جریان نقد عملیاتی: میلیارد تومان.\n\n"
            "آیا واحد و مقیاس تمام مقادیر واردشده را بررسی و تأیید می‌کنید؟"
        )
        return bool(messagebox.askyesno(fa("تأیید واحد داده‌ها"), fa(message)))

    def run(self):
        if self._analysis_thread and self._analysis_thread.is_alive():
            return
        if not self._validate_inflation():
            return
        errors = self._validate_inputs()
        if errors:
            msg = "\n".join(errors[:15])
            messagebox.showerror(fa("خطای ورودی"), msg)
            return
        if not self._confirm_input_units():
            return
        if self.notebook:
            try:
                self.last_tab_index = self.notebook.index(self.notebook.select())
            except Exception:
                self.last_tab_index = 0
        self.btn_run.configure(state=tk.DISABLED)
        if self.mode.get() == "trend":
            self._run_trend()
        else:
            self._run_portfolio()

    def _build_input(self):
        self._save_entries()
        self._view_mode = "input"
        self._orientation_locked = False
        if self.mode.get() == "portfolio" and self.stocks_data_backup:
            self.data = self.stocks_data_backup
            self.stocks_data_backup = []
        self._clear()
        self.root.configure(bg=COLORS['bg'])
        self._build_header()
        self._build_toolbar()
        self._build_notebook()
        if self.mode.get() == "trend" and self.trend_data_backup:
            self._restore_trend_data(self.trend_data_backup)
            self.trend_data_backup = None
        try:
            if hasattr(self, 'last_tab_index') and self.last_tab_index < len(self.notebook.tabs()):
                self.notebook.select(self.last_tab_index)
        except Exception:
            pass

    def _build_header(self):
        top = tk.Frame(self.root, bg=COLORS['light_grey'])
        top.pack(fill=tk.X)
        r0 = tk.Frame(top, bg=COLORS['dark'], pady=4)
        r0.pack(fill=tk.X)
        mode_frame = tk.Frame(r0, bg=COLORS['dark'])
        mode_frame.pack(side=tk.RIGHT, padx=10)
        tk.Label(mode_frame, text=fa(" حالت تحلیل:"), font=_fh_local(FONT_SIZE_LG, bold=True),
                 bg=COLORS['dark'], fg="#ecf0f1").pack(side=tk.RIGHT, padx=5)

        self.btn_portfolio = tk.Button(mode_frame, text=fa(" سبد سهام"), font=_fh_local(BTN_FONT_SIZE, bold=True),
                                       bg=COLORS['primary'], fg="white", relief="raised", bd=2,
                                       padx=12, pady=4, activebackground=COLORS['primary_dark'],
                                       command=lambda: self._set_mode("portfolio"))
        self.btn_portfolio.pack(side=tk.RIGHT, padx=4)

        self.btn_trend = tk.Button(mode_frame, text=fa(" روند سهم"), font=_fh_local(BTN_FONT_SIZE, bold=True),
                                   bg=COLORS['grey'], fg="white", relief="raised", bd=2,
                                   padx=12, pady=4, activebackground="#37474f",
                                   command=lambda: self._set_mode("trend"))
        self.btn_trend.pack(side=tk.RIGHT, padx=4)

        self.btn_compare = tk.Button(mode_frame, text=fa(" مقایسه چند سهم"),
                                     font=_fh_local(BTN_FONT_SIZE, bold=True),
                                     bg="#8e44ad", fg="white", relief="raised", bd=2,
                                     padx=12, pady=4, activebackground="#6c3483",
                                     command=self._run_multi_trend)
        self.btn_compare.pack(side=tk.RIGHT, padx=4)

        self._update_mode_buttons()
        self.top_frame = top

    def _build_toolbar(self):
        # PATCH p213_011: btn_font definition
        # app47: make the r3 buttons (run / restart / +monthly /
        # save-all / load-all / save-AI) one size smaller than the
        # standard BTN_FONT_SIZE, per user request.
        try:
            _app47_size = max(4, int(BTN_FONT_SIZE) - 1)
        except Exception:
            _app47_size = 5
        btn_font = _fh_local(_app47_size)
        top = self.top_frame
        r1 = tk.Frame(top, bg=COLORS['light_grey'])
        r1.pack(pady=1, fill=tk.X)
        infl_frame = tk.Frame(r1, bg=COLORS['light_grey'])
        infl_frame.pack(side=tk.RIGHT, padx=5)
        # app15b: smaller font for inflation field
        tk.Label(infl_frame, text=fa("تورم %:"),
                 font=("Tahoma", 5, "bold"),
                 bg=COLORS['light_grey']).pack(side=tk.RIGHT)
        self.infl_entry = tk.Entry(infl_frame, textvariable=self.infl,
                                   font=("Tahoma", 5), width=5,
                                   justify='right', state='normal')
        self.infl_entry.pack(side=tk.RIGHT, padx=3)
        self.infl_entry.bind('<FocusIn>', self._on_entry_focus)
        # PATCH p213_008: benchmark field
        bench_frame = tk.Frame(r1, bg=COLORS['light_grey'])
        bench_frame.pack(side=tk.RIGHT, padx=5)
        # app15: smaller font + narrower entry for benchmark
        tk.Label(bench_frame, text=fa('شاخص کل:'),
                 font=("Tahoma", 5, "bold"),
                 bg=COLORS['light_grey']).pack(side=tk.RIGHT)
        self.benchmark_entry = tk.Entry(bench_frame,
                                         textvariable=self.benchmark,
                                         font=("Tahoma", 5), width=8,
                                         justify='right', state='normal')
        self.benchmark_entry.pack(side=tk.RIGHT, padx=3)
        self.benchmark_entry.bind('<FocusIn>', self._on_entry_focus)
        self.benchmark_entry.bind('<Return>',
                                   lambda e: self._on_benchmark_entered())
        # app10: manual rebuild-alpha button
        self.btn_rebuild_alpha = tk.Button(
            bench_frame, text='\u27F3', font=btn_font,
            bg=COLORS['info'], fg='white',
            padx=6, pady=0,
            command=self._rebuild_alpha_manual
        )
        self.btn_rebuild_alpha.pack(side=tk.RIGHT, padx=2)
        # PATCH p213_008: load last benchmark value
        # PATCH p213_015: rename _fh_local file handle
        try:
            import json as _json
            _path = 'FIS_BENCHMARK_DATA.json'
            if os.path.isfile(_path):
                with open(_path, 'r', encoding='utf-8') as _fh:
                    _d = _json.load(_fh)
                _per = _d.get('per_period', {})
                if _per:
                    _labels = sorted((k for k in _per if _m_period_sort_key(k)[0] == 0), key=_m_period_sort_key)
                    _last = _per.get(_labels[-1])
                    if isinstance(_last, (int, float)):
                        self.benchmark.set(float(_last))
        except Exception:
            pass

        # app42: gold input field next to benchmark
        if not hasattr(self, 'gold'):
            self.gold = tk.StringVar()
        _gold_frame = tk.Frame(r1, bg=COLORS['light_grey'])
        _gold_frame.pack(side=tk.RIGHT, padx=5)
        tk.Label(_gold_frame, text=fa('طلا:'),
                 font=("Tahoma", 5, "bold"),
                 bg=COLORS['light_grey']).pack(side=tk.RIGHT)
        self.gold_entry = tk.Entry(_gold_frame,
                                   textvariable=self.gold,
                                   font=("Tahoma", 5), width=8,
                                   justify='right', state='normal')
        self.gold_entry.pack(side=tk.RIGHT, padx=3)
        self.gold_entry.bind('<FocusIn>', self._on_entry_focus)
        self.gold_entry.bind('<Return>',
                             lambda e: self._on_gold_entered())
        try:
            import json as _json_g
            _gpath = 'FIS_GOLD_DATA.json'
            if os.path.isfile(_gpath):
                with open(_gpath, 'r', encoding='utf-8') as _gfh:
                    _gd = _json_g.load(_gfh)
                _gper = _gd.get('per_period', {})
                if _gper:
                    _glabels = sorted((k for k in _gper if _m_period_sort_key(k)[0] == 0), key=_m_period_sort_key)
                    _glast = _gper.get(_glabels[-1])
                    if isinstance(_glast, (int, float)):
                        self.gold.set(float(_glast))
        except Exception:
            pass

        if self.mode.get() != "portfolio":
            period_frame = tk.Frame(r1, bg=COLORS['light_grey'])
            period_frame.pack(side=tk.RIGHT, padx=5)
            tk.Label(period_frame, text=fa("دوره‌ها:"), font=btn_font, bg=COLORS['light_grey']).pack(side=tk.RIGHT)
            tk.Label(period_frame, textvariable=self.n_stocks, font=btn_font,
                     bg=COLORS['light_grey'], width=2).pack(side=tk.RIGHT, padx=3)

        r3 = tk.Frame(top, bg=COLORS['light_grey'])
        r3.pack(pady=2, fill=tk.X)
        self.btn_run = tk.Button(r3, text=fa("شروع تحلیل"), font=_fh_local(BTN_FONT_SIZE, bold=True),
                                  bg=COLORS['primary'], fg="white", command=self.run)
        self.btn_run.pack(side=tk.LEFT, padx=3)
        # app44: restart and +monthly moved here from r1 (next to Run)
        tk.Button(r3, text=fa("راه‌اندازی مجدد"), font=btn_font, bg=COLORS['warning'], fg="white",
                  padx=6, command=self._restart_app).pack(side=tk.LEFT, padx=3)
        if self.mode.get() == "trend":
            tk.Button(r3, text=fa("+ ماهانه"), font=btn_font, bg=COLORS['info'], fg="white",
                      padx=6, command=self._add_monthly_period).pack(side=tk.LEFT, padx=3)
        if self.mode.get() == "portfolio":
            tk.Button(r3, text=fa("بارگذاری از پوشه"), font=btn_font, bg="#9C27B0", fg="white",
                      command=self._load_folder).pack(side=tk.LEFT, padx=3)
        if self.mode.get() == "trend":
            tk.Button(r3, text=fa("ذخیره همه"), font=btn_font, bg=COLORS['success'], fg="white",
                      command=self._save_global, padx=5).pack(side=tk.LEFT, padx=3)
            tk.Button(r3, text=fa("بارگذاری همه"), font=btn_font, bg="#3498db", fg="white",
                      command=self._load_global, padx=5).pack(side=tk.LEFT, padx=3)
            # ✅ GC-006 (NEW): دکمه ذخیره AI در صفحهٔ اول حالت روند سهم
            # این دکمه تحلیل روند را اجرا می‌کند و سپس فایل AI را ذخیره می‌کند.
            tk.Button(r3, text=fa("ذخیره AI"), font=btn_font, bg="#27ae60", fg="white",
                      command=self._run_trend_and_export_ai, padx=5).pack(side=tk.LEFT, padx=3)
        self.search_status_label = tk.Label(r3, text="", font=btn_font,
                                            bg=COLORS['light_grey'], fg=COLORS['text_dark'])
        self.search_status_label.pack(side=tk.RIGHT, padx=10)

    def _build_notebook(self):
        if self.mode.get() == "portfolio":
            tab_font = (FONT_FAMILY, PORTFOLIO_TAB_FONT_SIZE, 'bold')
            self.notebook = ScrollableNotebook(self.root, tab_font=tab_font, columns=3)
        else:
            self.notebook = ttk.Notebook(self.root)
            style = ttk.Style()
            style.configure('TNotebook.Tab', font=(FONT_FAMILY, FONT_SIZE_MD, 'bold'), padding=[12, 4])
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=3, pady=(0, 2))
        self.tab_manager = TabManager(
            self.notebook,
            self.mode.get(),
            delete_callback=self._delete_period,
            keypad_callback=self._toggle_keypad,
            rename_callback=self._rename_period
        )
        self._update_tabs()

    def _update_tabs(self):
        if self.tab_manager:
            self.tab_manager.clear()
        else:
            self.tab_manager = TabManager(
                self.notebook,
                self.mode.get(),
                delete_callback=self._delete_period,
                keypad_callback=self._toggle_keypad
            )
        n = self.n_stocks.get()
        while len(self.data) < n:
            self.data.append({})
        while len(self.data) > n:
            self.data.pop()
        is_trend = self.mode.get() == "trend"
        for i in range(n):
            period_info = self.period_defs[i] if is_trend and i < len(self.period_defs) else {'name': f'دوره {i+1}', 'type': 'monthly'}
            is_locked = is_trend and i > 0
            symbol_entry = self.tab_manager.tabs[0].entries.get('symbol') if self.tab_manager.tabs else None
            symbol_value = symbol_entry.get().strip() if symbol_entry else ''
            state = self.tab_manager.add_tab(
                period_name=period_info['name'],
                period_type=period_info['type'],
                index=i,
                data=self.data[i] if i < len(self.data) else {},
                symbol_value=symbol_value if is_locked else None,
                is_locked=is_locked,
                on_entry_focus=self._on_entry_focus
            )
            self.data[i] = state.data
        self.entries = self.tab_manager.get_entries_list()
        if is_trend:
            self._apply_inheritance_to_all_tabs()
            self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _apply_inheritance_to_all_tabs(self):
        for idx in range(1, len(self.entries)):
            self._update_locked_fields_for_tab(idx)

    def _get_prev_value(self, current_idx, key):
        for prev_idx in range(current_idx - 1, -1, -1):
            if prev_idx < len(self.entries):
                ent = self.entries[prev_idx].get(key)
                if ent:
                    try:
                        val = ent.get().strip()
                        if val:
                            return val
                    except Exception:
                        continue
        return None

    def _on_tab_changed(self, event=None):
        if self.mode.get() != "trend":
            return
        try:
            self._update_locked_fields_for_tab(self.notebook.index(self.notebook.select()))
        except Exception:
            pass

    def _update_locked_fields_for_tab(self, tab_idx):
        if tab_idx < 1 or tab_idx >= len(self.entries):
            return
        state = self.tab_manager.tabs[tab_idx] if self.tab_manager and tab_idx < len(self.tab_manager.tabs) else None
        for key, ent in self.entries[tab_idx].items():
            if getattr(ent, 'locked', False):
                prev_val = self._get_prev_value(tab_idx, key)
                if prev_val is not None:
                    TabManager._set_entry_value(ent, prev_val)
                    if state:
                        state.inherited_fields.add(key)
                else:
                    TabManager._set_entry_value(ent, '')
                    if state:
                        state.inherited_fields.add(key)

    def _restore_trend_data(self, backup):
        for i, period_dict in enumerate(backup):
            if self.tab_manager and i < len(self.tab_manager.tabs):
                TabManager._populate_tab(self.tab_manager.tabs[i], period_dict)

    def _run_portfolio(self):
        pass

    def _run_trend(self):
        pass

    def _run_trend_and_export_ai(self):
        # این متد در AnalysisMixin پیاده‌سازی شده است
        pass

    def _run_multi_trend(self):
        # این متد در DisplayMixin پیاده‌سازی شده است
        pass
