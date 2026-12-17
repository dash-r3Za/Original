# narrative_engine.py (v56.43-R34 – Fix risk_level normalization + final_stars None)
"""
موتور Narrative – نسخه ۵۶.۴۲-R33

اصلاحات این نسخه (R33):
- Fix: Normalize risk_level به شکل Capitalized در Facts.__init__
  (پذیرش lowercase مثل 'medium' → 'Medium'؛ رفع هشدار "Invalid risk_level").
- Fix: مدیریت صحیح final_stars=None در حالت NO_VERDICT (decision_usable=False).
  حالا در این حالت final_stars=0 پیش‌فرض می‌شود و کرش رخ نمی‌دهد.

اصلاحات نسخه ۵۶.۴۱-R32 (حفظ‌شده):
- F‑02: افزودن top_positive و top_negative به output نهایی generate_all
- F‑02: تضمین non-empty بودن key_risks با fallback اختصاصی
- F‑37: افزودن compose_narrative به‌عنوان wrapper سازگار با pipeline
- F‑40: افزودن MODULE_VERSION = "v56.44-R35-B2.10-REAL-STABILITY-SOURCE"
"""

import logging
from typing import Dict, List, Optional, Any, Tuple

from core_base import (
    AnalysisResult,
    FlagItem,
    WarningType,
    ConfigManager,
    WARNING_METADATA,
)
from utils import normalize_risk_level, is_valid_risk_level, format_ratio_pct

logger = logging.getLogger(__name__)

# ✅ F‑40: نسخه خود این فایل
MODULE_VERSION = "v56.44-R35-B2.10-REAL-STABILITY-SOURCE"


def _translate(key: str) -> str:
    labels = {
        'pe': 'نسبت P/E',
        'pb': 'نسبت P/B',
        'ps_ratio': 'نسبت P/S',
        'ev_ebit': 'نسبت EV/EBIT',
        'p_fcf_company': 'نسبت P/FCF',
        'valuation_gap': 'شکاف ارزش‌گذاری',
        'roe': 'بازده حقوق صاحبان سهام',
        'roa': 'بازده دارایی‌ها',
        'margin_composite': 'حاشیه سود ترکیبی',
        'cash_flow_quality': 'کیفیت جریان نقد عملیاتی',
        'debt_asset': 'نسبت بدهی به دارایی',
        'debt_equity': 'نسبت بدهی به حقوق صاحبان سهام',
        'icr': 'پوشش هزینه بهره',
        'operating_cash_to_revenue': 'جریان نقد عملیاتی به درآمد',
        'rev1': 'رشد درآمد ۱‌ماهه',
        'rev3': 'رشد درآمد ۳‌ماهه',
        'rev9': 'رشد درآمد ۹‌ماهه',
        'vol': 'رشد حجم فروش',
        'prod': 'رشد تولید',
        'quality': 'کیفیت رشد',
        'negative_growth_penalty': 'جریمه رشد منفی',
        'momentum_1m': 'مومنتوم ۱‌ماهه',
        'momentum_3m': 'مومنتوم ۳‌ماهه',
        'momentum_6m': 'مومنتوم ۶‌ماهه',
        'momentum_12m': 'مومنتوم ۱۲‌ماهه',
        'sustainability_factor': 'عامل پایداری مومنتوم',
        'ps': 'نسبت P/S',
        'p_fcf': 'نسبت P/FCF',
        'cash_flow': 'کیفیت جریان نقد',
        'real_growth_stability': 'ثبات رشد واقعی',
    }
    return labels.get(key, key)


def _module_name(key: str) -> str:
    names = {'profitability': 'سودآوری', 'growth': 'رشد', 'valuation': 'ارزش‌گذاری',
             'financial_health': 'سلامت مالی', 'momentum': 'مومنتوم'}
    return names.get(key, key)


def _get_narrative_config() -> 'NarrativeConfig':
    return NarrativeConfig()


class NarrativeConfig:
    def __init__(self):
        self.config = ConfigManager.get_instance()
        sec = 'narrative_engine'
        self.strong_score_threshold = self.config.get(sec, 'strong_score_threshold', default=65)
        self.weak_score_threshold = self.config.get(sec, 'weak_score_threshold', default=45)
        self.growth_strong_threshold = self.config.get(sec, 'growth_strong_threshold', default=60)
        self.growth_weak_threshold = self.config.get(sec, 'growth_weak_threshold', default=45)
        self.momentum_strong_threshold = self.config.get(sec, 'momentum_strong_threshold', default=65)
        self.momentum_weak_threshold = self.config.get(sec, 'momentum_weak_threshold', default=40)
        self.buy_score_threshold = self.config.get(sec, 'buy_score_threshold', default=68)
        self.weak_contribution_threshold = self.config.get(sec, 'weak_contribution_threshold', default=-3.0)
        self.strong_contribution_threshold = self.config.get(sec, 'strong_contribution_threshold', default=0.5)
        self.low_score_threshold = self.config.get(sec, 'low_score_threshold', default=40)
        self.warning_score_threshold = self.config.get(sec, 'warning_score_threshold', default=50)
        self.cautious_score_threshold = self.config.get(sec, 'cautious_score_threshold', default=60)
        self.growth_consistency_low_threshold = self.config.get(sec, 'growth_consistency_low_threshold', default=0.35)
        self.excellent_threshold = self.config.get(sec, 'excellent_threshold', default=80)
        self.strong_threshold = self.config.get(sec, 'strong_threshold', default=70)
        self.good_threshold = self.config.get(sec, 'good_threshold', default=60)
        self.average_threshold = self.config.get(sec, 'average_threshold', default=50)
        self.weak_threshold = self.config.get(sec, 'weak_threshold', default=40)
        self.conviction_strong_threshold = self.config.get(sec, 'conviction_strong_threshold', default=65)
        self.watchlist_low_score_threshold = self.config.get(sec, 'watchlist_low_score_threshold', default=50)
        self.metric_direction = self.config.get(sec, 'metric_direction', default={
            'roe': 1, 'roa': 1, 'margin_composite': 1, 'cash_flow_quality': 1,
            'icr': 1, 'debt_asset': -1, 'debt_equity': -1,
            'rev1': 1, 'rev3': 1, 'rev9': 1,
            'vol': 1, 'prod': 1, 'quality': 1,
            'pe': -1, 'pb': -1, 'ps': -1, 'ev_ebit': -1, 'p_fcf': -1,
            'momentum_1m': 1, 'momentum_3m': 1, 'momentum_6m': 1, 'momentum_12m': 1,
        })
        self.valuation_fields = {'pe', 'pb', 'ps', 'ev_ebit', 'p_fcf'}
        self.momentum_fields = {'momentum_1m', 'momentum_3m', 'momentum_6m', 'momentum_12m'}
        self.diagnostic_component_score_threshold = self.config.get(sec, 'diagnostic_component_score_threshold', default=70)


def _intensity_level(score: Optional[float]) -> str:
    cfg = _get_narrative_config()
    if score is None:
        return 'unknown'
    if score >= cfg.excellent_threshold:
        return 'excellent'
    if score >= cfg.strong_threshold:
        return 'strong'
    if score >= cfg.good_threshold:
        return 'good'
    if score >= cfg.average_threshold:
        return 'average'
    if score >= cfg.weak_threshold:
        return 'weak'
    return 'poor'


def _intensity_adjective(score: Optional[float]) -> str:
    cfg = _get_narrative_config()
    if score is None:
        return 'نامشخص'
    if score >= cfg.excellent_threshold:
        return 'بسیار قوی'
    if score >= cfg.strong_threshold:
        return 'قوی'
    if score >= cfg.good_threshold:
        return 'مناسب'
    if score >= cfg.average_threshold:
        return 'متوسط'
    if score >= cfg.weak_threshold:
        return 'نسبتاً ضعیف'
    return 'ضعیف'


def _translate_risk(key: str) -> str:
    mapping = {
        'valuation_risk': 'ارزش‌گذاری',
        'financial_risk': 'سلامت مالی',
        'growth_risk': 'رشد',
        'momentum_risk': 'مومنتوم',
        'profitability_real': 'سودآوری واقعی',
        'profitability_nominal': 'سودآوری اسمی',
        'leverage': 'اهرم مالی',
        'cashflow': 'جریان نقد',
        'operating_cashflow': 'جریان نقد عملیاتی',
        'dividend': 'تقسیم سود',
        'growth_stability': 'پایداری رشد',
        'volume_reliance': 'اتکای حجم فروش',
        'inventory_health': 'سلامت موجودی',
        'data_risk': 'ریسک داده',
        'real_growth_stability': 'ثبات رشد واقعی',
    }
    return mapping.get(key, key)


class Facts:
    def __init__(self,
                 result: AnalysisResult,
                 interaction_result: Optional[Any] = None,
                 module_details: Optional[Dict[str, Any]] = None):
        self.symbol = result.symbol

        canonical = getattr(result, 'final_score_canonical', None)
        if canonical is None:
            raise ValueError("Narrative integrity failure: canonical final score missing.")
        self.final_score = canonical

        self.evidence_score = result.evidence_score
        self.classification = result.classification.best_label if result.classification else 'Hold'
        self.memberships = result.classification.memberships if result.classification else {}

        # ✅ FIX R33: Normalize risk_level به Capitalized
        raw_risk = getattr(result, '_risk_level', None) or 'Medium'
        # F1-5: canonical risk-level normalization (delegates to utils)
        self.risk_level = normalize_risk_level(raw_risk, style="canonical")
        if not is_valid_risk_level(raw_risk):
            logger.warning(
                "Unrecognized risk_level '%s' received in Narrative Facts; falling back to 'Medium'.",
                raw_risk,
            )

        self.stability = getattr(result, '_analysis_stability', 70.0)
        decision_trace = getattr(result, '_decision_trace', {}) or {}
        decision_confidence_for_stars = getattr(result, '_decision_confidence', {}) or {}
        _decision_usable_for_stars = decision_confidence_for_stars.get('decision_usable', True)

        final_stars = decision_trace.get('final_stars')
        # ✅ FIX R33: مدیریت final_stars=None در حالت NO_VERDICT (decision_usable=False)
        if final_stars is None:
            if _decision_usable_for_stars:
                raise ValueError(
                    f"Narrative integrity failure: decision_trace.final_stars is None "
                    f"but decision_usable=True."
                )
            final_stars = 0
            logger.info(
                "Narrative: final_stars=None due to NO_VERDICT; defaulting to 0."
            )
        elif not isinstance(final_stars, int) or final_stars < 0 or final_stars > 5:
            raise ValueError(
                f"Narrative integrity failure: decision_trace.final_stars invalid ({final_stars!r})."
            )
        self.stars = final_stars
        self.conviction = getattr(result, '_conviction', 0.0)
        self.confidence_score = result.confidence.score if result.confidence else 0.0
        self.risk_details = getattr(result, '_risk_details', {})
        self.decision_trace = decision_trace

        decision_confidence = getattr(result, '_decision_confidence', {}) or {}
        self.gate = decision_confidence.get('gate')
        self.decision_usable = decision_confidence.get('decision_usable', False)
        self.recommendation = (
            decision_trace.get('recommendation_label')
            or decision_trace.get('canonical_recommendation')
            or getattr(result, 'recommendation', None)
        )

        derived = getattr(result, '_derived', None)
        self.growth_consistency = getattr(derived, 'growth_consistency', None)
        self.roe_real = getattr(derived, 'roe_real', None)
        self.inventory_health = getattr(derived, 'inventory_health', None)
        self.real_revenue_growth_9m = getattr(derived, 'real_revenue_growth_9m', None)
        self.real_revenue_growth_3m = getattr(derived, 'real_revenue_growth_3m', None)

        # ✅ ROE status for degraded data
        self.roe_status = getattr(derived, 'roe_status', None)

        # B2.10: real stability must come from an inflation-adjusted series,
        # never from DerivedMetrics.growth_stability (nominal rev_growth_1..5).
        self.real_growth_stability = None
        if isinstance(module_details, dict):
            _growth_module = module_details.get('growth') or {}
            _growth_details = _growth_module.get('details') if isinstance(_growth_module, dict) else {}
            _real_growth = _growth_details.get('real_growth') if isinstance(_growth_details, dict) else {}
            if isinstance(_real_growth, dict):
                self.real_growth_stability = _real_growth.get('real_growth_stability_score')

        # Momentum real/nominal details
        self.momentum_real_12m = None
        if module_details and isinstance(module_details.get('momentum'), dict):
            mom_data = module_details.get('momentum', {})
            details = mom_data.get('details', {})
            mom_12m = details.get('momentum_12m', {})
            if isinstance(mom_12m, dict):
                self.momentum_real_12m = mom_12m.get('real_return_pct')
        if self.momentum_real_12m is None and derived:
            self.momentum_real_12m = getattr(derived, 'momentum_real_12m', None)

        self.data_trust = getattr(result, '_data_trust', None)
        self.data_risk_level = None
        if isinstance(self.risk_details, dict):
            data_risk = self.risk_details.get('risk_aggregation', {}).get('data_risk', {})
            self.data_risk_level = data_risk.get('level')

        self.module_scores = {}
        if result.module_scores is not None:
            mod_scores = result.module_scores
            for mod in ['valuation', 'profitability', 'growth', 'financial_health', 'momentum']:
                self.module_scores[mod] = getattr(mod_scores, mod, None)
        else:
            for mod in ['valuation', 'profitability', 'growth', 'financial_health', 'momentum']:
                self.module_scores[mod] = None

        self.module_details = getattr(result, '_module_details', {}) or {}

        # ✅ D-3: canonical derived facts for narrative enrichment
        self.cash_quality = getattr(derived, 'canonical_cash_quality', None)
        self.growth_quality_score = None
        _growth_det = self.module_details.get('growth', {}) if isinstance(self.module_details, dict) else {}
        if isinstance(_growth_det, dict):
            _qd = _growth_det.get('quality_details', {}) or {}
            if isinstance(_qd, dict):
                self.growth_quality_score = _qd.get('quality_score')

        self.driver_trace = {}
        self.top_positive = []
        self.top_negative = []

        # استخراج drivers
        if result.module_scores is not None and hasattr(result.module_scores, 'contribution'):
            contributions = result.module_scores.contribution
            for mod, contrib in contributions.items():
                if isinstance(contrib, dict):
                    for key, val in contrib.items():
                        driver_name = f"{mod}.{key}"
                        self.driver_trace[driver_name] = val
                        if val > 0:
                            self.top_positive.append({'field': _translate(key), 'impact': val, 'module': mod, 'key': key})
                        elif val < 0:
                            self.top_negative.append({'field': _translate(key), 'impact': val, 'module': mod, 'key': key})
            self.top_positive.sort(key=lambda x: -x['impact'])
            self.top_negative.sort(key=lambda x: x['impact'])
        else:
            for mod, mod_data in self.module_details.items():
                if not isinstance(mod_data, dict):
                    continue
                drivers_list = mod_data.get('drivers', [])
                if not drivers_list:
                    contrib = mod_data.get('contribution', {})
                    if isinstance(contrib, dict):
                        for key, val in contrib.items():
                            driver_name = f"{mod}.{key}"
                            self.driver_trace[driver_name] = val
                            if val > 0:
                                self.top_positive.append({'field': _translate(key), 'impact': val, 'module': mod, 'key': key})
                            elif val < 0:
                                self.top_negative.append({'field': _translate(key), 'impact': val, 'module': mod, 'key': key})
                else:
                    for drv in drivers_list:
                        if not isinstance(drv, dict):
                            continue
                        key = drv.get('source_field') or drv.get('field', 'unknown')
                        impact = drv.get('impact', 0.0)
                        driver_name = f"{mod}.{key}"
                        self.driver_trace[driver_name] = impact
                        if impact > 0:
                            self.top_positive.append({'field': _translate(key), 'impact': impact, 'module': mod, 'key': key})
                        elif impact < 0:
                            self.top_negative.append({'field': _translate(key), 'impact': impact, 'module': mod, 'key': key})
            self.top_positive.sort(key=lambda x: -x['impact'])
            self.top_negative.sort(key=lambda x: x['impact'])

        self.flags = []
        for flag_item in result.flags:
            if isinstance(flag_item, FlagItem):
                self.flags.append({
                    'flag': flag_item.flag,
                    'severity': flag_item.severity,
                    'impact': flag_item.impact,
                    'reason': flag_item.reason,
                    'diagnostic_only': flag_item.diagnostic_only
                })
            elif isinstance(flag_item, dict):
                self.flags.append(flag_item)

        self.interaction = interaction_result
        self.opportunity_state = getattr(result, '_opportunity_state', {})

        self.consistency_warnings = []
        self.has_major_consistency = False
        self.anomaly_count = 0
        self.missing_data = {}
        if hasattr(result, 'cleaned_data') and result.cleaned_data is not None:
            cleaned = result.cleaned_data
            if hasattr(cleaned, '_warnings') and cleaned._warnings:
                for w in cleaned._warnings:
                    msg = None
                    if isinstance(w, WarningType):
                        meta = WARNING_METADATA.get(w)
                        msg = meta.get('message', '') if meta else str(w)
                        self.consistency_warnings.append(msg)
                        if w in (WarningType.DATA_CONSISTENCY, WarningType.PE_PRICE_EPS_MISMATCH):
                            self.has_major_consistency = True
                    elif isinstance(w, dict):
                        msg = w.get('message', str(w))
                        self.consistency_warnings.append(msg)
                        if w.get('type') in ('DATA_CONSISTENCY', 'PE_PRICE_EPS_MISMATCH'):
                            self.has_major_consistency = True
                    else:
                        msg = str(w)
                        self.consistency_warnings.append(msg)

            if hasattr(cleaned, '_anomaly_details'):
                self.anomaly_count = len(cleaned._anomaly_details)

            if hasattr(cleaned, '_lineage'):
                for field, lineage in cleaned._lineage.items():
                    if getattr(lineage, 'data_status', None) == 'MISSING':
                        self.missing_data[field] = 'MISSING'
                    elif getattr(lineage, 'data_status', None) == 'DEGRADED':
                        self.missing_data[field] = 'DEGRADED'

    def get_critical_flags(self) -> List[Dict]:
        return [f for f in self.flags if f.get('severity') == 'critical']

    def get_major_flags(self) -> List[Dict]:
        return [f for f in self.flags if f.get('severity') in ('critical', 'major')]


class StorySelector:
    STORIES = {
        'speculative_bubble': {'theme': 'حباب قیمتی با مومنتوم هیجانی', 'tone': 'warning'},
        'quality_overpriced': {'theme': 'شرکت باکیفیت در قیمت نامناسب', 'tone': 'cautious'},
        'growth_momentum': {'theme': 'رشد تأییدشده با مومنتوم', 'tone': 'positive'},
        'deep_value': {'theme': 'ارزش پنهان با ثبات تحلیل', 'tone': 'opportunistic'},
        'distressed': {'theme': 'شرکت در معرض ریسک‌های جدی', 'tone': 'alarm'},
        'income_play': {'theme': 'فرصت درآمدزایی از تقسیم سود', 'tone': 'stable'},
        'mixed_signals': {'theme': 'سیگنال‌های متناقض', 'tone': 'neutral'},
        'strong_buy': {'theme': 'فرصت سرمایه‌گذاری با پشتوانه قوی', 'tone': 'positive'},
        'buy': {'theme': 'موقعیت خرید مناسب', 'tone': 'positive'},
        'watchlist': {'theme': 'تحت نظر – نیاز به پایش', 'tone': 'neutral'},
        'debt_trap': {'theme': 'تله بدهی – سودآوری متکی بر اهرم', 'tone': 'alarm'},
        'value_recovery': {'theme': 'بازگشت ارزشی – بهبود تدریجی', 'tone': 'cautious'},
    }

    CLASSIFICATION_TO_STORY = {
        # Canonical lowercase (from orchestrator._build_classification)
        'near_buy': 'buy',
        'watchlist': 'watchlist',
        'hold': 'mixed_signals',
        'neutral': 'mixed_signals',
        'risk': 'distressed',
        'strong_buy': 'strong_buy',
        'buy': 'buy',
        'sell': 'distressed',
        'reduce': 'distressed',
        'no_verdict': 'mixed_signals',
        # Backward-compat (Title Case; legacy callers)
        'Near Buy': 'buy',
        'Watchlist': 'watchlist',
        'Hold': 'mixed_signals',
        'Neutral': 'mixed_signals',
        'Risk': 'distressed',
    }

    @staticmethod
    def select(facts: Facts) -> Dict:
        classification = facts.classification
        story_key = StorySelector.CLASSIFICATION_TO_STORY.get(classification)
        if story_key is None:
            story = StorySelector.STORIES['mixed_signals']
            story = dict(story)
            story['_fallback_reason'] = f"Unknown classification '{classification}'"
            return story

        story = StorySelector.STORIES[story_key]

        if not facts.decision_usable or facts.gate == 'NO_VERDICT':
            return {
                'theme': 'عدم قطعیت تحلیل – نیازمند پایش',
                'tone': 'neutral',
                '_decision_override': 'no_usable_decision',
            }

        if story_key == 'buy' and facts.recommendation not in ('strong_buy', 'buy'):
            return {
                'theme': 'فرصت بالقوه نیازمند تأیید',
                'tone': 'cautious',
                '_decision_override': (
                    f"recommendation={facts.recommendation}; "
                    f"stars={facts.stars}; risk={facts.risk_level}; gate={facts.gate}"
                ),
                '_downgrade_reason': 'classification_positive_but_recommendation_not_supported',
            }

        cfg = _get_narrative_config()
        if story['tone'] in ('positive', 'stable') and (
            facts.conviction < cfg.conviction_strong_threshold or
            facts.gate in ('WEAK', 'CONDITIONAL')
        ):
            story = dict(story)
            story['tone'] = 'cautious'
            story['_decision_override'] = f"conviction={facts.conviction:.1f}, gate={facts.gate}"
            return story

        if facts.risk_level in ('High', 'Critical') and story['tone'] in ('positive', 'stable'):
            story = dict(story)
            story['theme'] = 'خرید با ریسک بالا'
            story['tone'] = 'warning'
            story['_decision_override'] = f"risk_level={facts.risk_level}"

        return story


class NarrativeComposer:
    def __init__(self):
        self.cfg = _get_narrative_config()

    @staticmethod
    def _driver_concept(driver: dict, positive: bool) -> str:
        cfg = _get_narrative_config()
        key = driver.get('key', '')
        field = driver.get('field', '')
        name = field if field else _translate(key)

        if key in cfg.valuation_fields:
            return f"{name} در محدوده مطلوب" if positive else f"{name} در محدوده نامطلوب"
        elif key in cfg.momentum_fields:
            return f"{name} مثبت" if positive else f"{name} ضعیف"
        else:
            return f"{name} در وضعیت مطلوب" if positive else f"{name} در وضعیت نامطلوب"

    @staticmethod
    def _dedupe_preserve_order(items: List[str]) -> List[str]:
        seen = set()
        result = []
        for item in items:
            if item not in seen:
                seen.add(item)
                result.append(item)
        return result

    def _replace_negative_growth_weaknesses(self, weaknesses: List[str], facts: Facts) -> List[str]:
        updated = []
        for w in weaknesses:
            replaced = False
            if facts.real_revenue_growth_3m is not None and facts.real_revenue_growth_3m < 0:
                if ('رشد فروش ۳ ماهه' in w or 'رشد سه‌ماهه' in w) and ('منفی' in w or '-' in w):
                    new_w = f"رشد حقیقی ۳ماهه {facts.real_revenue_growth_3m*100:.1f}٪ منفی است"
                    updated.append(new_w)
                    replaced = True
            if not replaced and facts.real_revenue_growth_9m is not None and facts.real_revenue_growth_9m < 0:
                if ('رشد فروش ۹ ماهه' in w or 'رشد نه‌ماهه' in w) and ('منفی' in w or '-' in w):
                    new_w = f"رشد حقیقی ۹ماهه {facts.real_revenue_growth_9m*100:.1f}٪ منفی است"
                    updated.append(new_w)
                    replaced = True
            if not replaced:
                updated.append(w)
        return updated

    def compose(self, facts: Facts) -> Dict:
        thesis = self._build_thesis(facts)
        risks = self._key_risks(facts)
        opps = self._key_opportunities(facts)
        watch = self._watch_list(facts)
        why_not = self._why_not(facts)
        outlook = self._strategic_outlook(facts)
        drivers = self._driver_contributions(facts)

        path = ['تحلیل استاندارد']
        if facts.gate == 'NO_VERDICT':
            path.append('عدم قطعیت')
        elif facts.gate == 'FULL':
            path.append('تصمیم‌گیری کامل')
        elif facts.gate in ('CONDITIONAL', 'WEAK'):
            path.append('تصمیم‌گیری مشروط')
        if facts.risk_level in ('High', 'Critical'):
            path.append('ریسک بالا')
        if facts.has_major_consistency:
            path.append('ناسازگاری داده‌ای')
        if facts.classification in ('Near Buy', 'Watchlist'):
            path.append(f"طبقه‌بندی {facts.classification}")
        narrative_path = ' → '.join(path[:5])

        strengths = []
        weaknesses = []  # ✅ D-3 FIX: define before first append (was used in momentum block below)
        for d in facts.top_positive[:5]:
            concept = self._driver_concept(d, positive=True)
            if facts.has_major_consistency and d.get('key') in ('roe', 'roa', 'margin_composite', 'cash_flow_quality'):
                concept += " (با احتیاط در داده‌های بنیادی)"
            strengths.append(concept)
        if not strengths:
            strengths = ['نقطه قوت برجسته‌ای شناسایی نشد.']

        # ✅ D-3: canonical cash quality strength
        if facts.cash_quality is not None and facts.cash_quality >= 0.6:
            if not any("جریان نقد" in s for s in strengths):
                strengths.append(f"کیفیت جریان نقد قوی ({facts.cash_quality:.2f})")

        if facts.momentum_real_12m is not None:
            if facts.momentum_real_12m < 0:
                weaknesses.append(f"مومنتوم واقعی ۱۲‌ماهه منفی: {facts.momentum_real_12m:.1%}")
            else:
                strengths.append(f"مومنتوم واقعی ۱۲‌ماهه مثبت: {facts.momentum_real_12m:.1%}")

        if facts.real_growth_stability is not None:
            if facts.real_growth_stability > 70:
                strengths.append(f"ثبات رشد واقعی بالا ({facts.real_growth_stability:.2f})")
        for d in facts.top_negative[:5]:
            weaknesses.append(self._driver_concept(d, positive=False))

        # ✅ D-3: canonical weakness entries (growth-quality + financial-health)
        if facts.growth_quality_score is not None and facts.growth_quality_score < 40:
            if not any("کیفیت رشد" in w for w in weaknesses):
                weaknesses.append(f"کیفیت رشد پایین (growth_quality={facts.growth_quality_score:.1f})")

        _fh_score = facts.module_scores.get('financial_health')
        if _fh_score is not None:
            try:
                _fh_f = float(_fh_score)
                if _fh_f < 40 and not any("سلامت مالی" in w for w in weaknesses):
                    weaknesses.append(f"سلامت مالی ضعیف ({_fh_f:.1f}/100)")
            except (TypeError, ValueError):
                pass

        if facts.real_growth_stability is not None and facts.real_growth_stability <= 70:
            weaknesses.append(f"ثبات رشد واقعی پایین ({facts.real_growth_stability:.2f})")

        if facts.real_revenue_growth_3m is not None and facts.real_revenue_growth_3m < 0:
            weaknesses.append(f"رشد حقیقی ۳ماهه {facts.real_revenue_growth_3m*100:.1f}٪ منفی است")
        if facts.real_revenue_growth_9m is not None and facts.real_revenue_growth_9m < 0:
            weaknesses.append(f"رشد حقیقی ۹ماهه {facts.real_revenue_growth_9m*100:.1f}٪ منفی است")

        if facts.roe_status == 'DEGRADED':
            weaknesses.append("ROE با داده‌های ناسازگار (reliability کاهش‌یافته) استفاده شده است")

        cfg = _get_narrative_config()
        if (facts.growth_consistency is not None and
                facts.growth_consistency < cfg.growth_consistency_low_threshold):
            weaknesses.append(
                f"پایداری رشد پایین ({facts.growth_consistency:.2f})"
            )

        if facts.module_details:
            for mod_name in ('growth', 'profitability', 'financial_health'):
                mod_data = facts.module_details.get(mod_name, {})
                if isinstance(mod_data, dict):
                    diag = mod_data.get('diagnostic', {})
                    if isinstance(diag, dict):
                        for w in diag.get('weaknesses', [])[:3]:
                            field = w.get('field', '')
                            impact = w.get('impact', 0)
                            if field and field not in weaknesses:
                                weaknesses.append(f"{field} ({impact:+.2f})" if impact else field)

        if not weaknesses:
            if facts.consistency_warnings:
                weaknesses = ["هشدارهای ناسازگاری داده‌ها بر قابلیت اطمینان تحلیل تأثیر می‌گذارد."]
            else:
                weaknesses = ['نقطه ضعف برجسته‌ای شناسایی نشد.']

        # PATCH-67a Phase B — ordering fix:
        #   transform BEFORE dedupe, so newly synthesized weaknesses
        #   also pass through deduplication.
        strengths = self._dedupe_preserve_order(strengths)
        risks = self._dedupe_preserve_order(risks)
        opps = self._dedupe_preserve_order(opps)
        watch = self._dedupe_preserve_order(watch)
        why_not = self._dedupe_preserve_order(why_not)

        weaknesses = self._replace_negative_growth_weaknesses(weaknesses, facts)
        weaknesses = self._dedupe_preserve_order(weaknesses)

        return {
            'thesis': thesis,
            'executive_summary': thesis,
            'investment_thesis': thesis,
            'key_risks': risks,
            'key_opportunities': opps,
            'watch_list': watch,
            'why_not': why_not,
            'strategic_outlook': outlook,
            'driver_contributions': drivers,
            'narrative_path': narrative_path,
            'strengths_text': strengths,
            'weaknesses_text': weaknesses,
        }

    def _build_thesis(self, facts: Facts) -> str:
        cfg = self.cfg
        prof = facts.module_scores.get('profitability')
        growth = facts.module_scores.get('growth')
        health = facts.module_scores.get('financial_health')
        val = facts.module_scores.get('valuation')
        mom = facts.module_scores.get('momentum')

        strengths_list = []
        weaknesses_list = []

        if prof is not None:
            if prof >= cfg.strong_score_threshold: strengths_list.append(f"سودآوری {_intensity_adjective(prof)}")
            elif prof < cfg.weak_score_threshold: weaknesses_list.append(f"سودآوری {_intensity_adjective(prof)}")
        else: weaknesses_list.append("سودآوری نامشخص")

        if health is not None:
            if health >= cfg.strong_score_threshold: strengths_list.append(f"سلامت مالی {_intensity_adjective(health)}")
            elif health < cfg.weak_score_threshold: weaknesses_list.append(f"سلامت مالی {_intensity_adjective(health)}")
        else: weaknesses_list.append("سلامت مالی نامشخص")

        if val is not None:
            if val >= cfg.strong_score_threshold: strengths_list.append(f"امتیاز ارزش‌گذاری {val:.2f} از ۱۰۰ (در محدوده مطلوب)")
            elif val < cfg.weak_score_threshold: weaknesses_list.append(f"امتیاز ارزش‌گذاری {val:.2f} از ۱۰۰ (نامطلوب)")
            else: strengths_list.append(f"امتیاز ارزش‌گذاری {val:.2f} از ۱۰۰ (متوسط)")
        else: weaknesses_list.append("ارزش‌گذاری نامشخص")

        if growth is not None:
            if growth >= cfg.growth_strong_threshold:
                if facts.growth_consistency is not None and facts.growth_consistency < cfg.growth_consistency_low_threshold:
                    weaknesses_list.append("پایداری رشد پایین است")
                    strengths_list.append(f"رشد کوتاه‌مدت {_intensity_adjective(growth)} اما با پایداری پایین")
                else:
                    strengths_list.append(f"رشد {_intensity_adjective(growth)}")
            elif growth < cfg.growth_weak_threshold:
                weaknesses_list.append(f"رشد {_intensity_adjective(growth)}")
            else:
                weaknesses_list.append(f"رشد {_intensity_adjective(growth)} (متوسط)")
        else:
            weaknesses_list.append("رشد نامشخص")

        if mom is not None:
            if mom >= cfg.momentum_strong_threshold: strengths_list.append(f"مومنتوم {_intensity_adjective(mom)}")
            elif mom < cfg.momentum_weak_threshold: weaknesses_list.append(f"مومنتوم {_intensity_adjective(mom)}")
        else: weaknesses_list.append("مومنتوم نامشخص")

        if facts.momentum_real_12m is not None:
            if facts.momentum_real_12m < 0:
                weaknesses_list.append(f"مومنتوم واقعی ۱۲‌ماهه منفی ({facts.momentum_real_12m:.1%})")
            else:
                strengths_list.append(f"مومنتوم واقعی ۱۲‌ماهه مثبت ({facts.momentum_real_12m:.1%})")

        if facts.real_growth_stability is not None:
            if facts.real_growth_stability > 70:
                strengths_list.append(f"ثبات رشد واقعی بالا ({facts.real_growth_stability:.2f})")
            else:
                weaknesses_list.append(f"ثبات رشد واقعی پایین ({facts.real_growth_stability:.2f})")

        if facts.real_revenue_growth_9m is not None and facts.real_revenue_growth_9m < 0:
            weaknesses_list.append(f"رشد حقیقی ۹ماهه {facts.real_revenue_growth_9m*100:.1f}٪ منفی است")
        if facts.real_revenue_growth_3m is not None and facts.real_revenue_growth_3m < 0:
            weaknesses_list.append(f"رشد حقیقی ۳ماهه {facts.real_revenue_growth_3m*100:.1f}٪ منفی است")

        if facts.roe_status == 'DEGRADED':
            weaknesses_list.append("ROE با داده‌های ناسازگار (reliability کاهش‌یافته) استفاده شده است")

        if 'operating_cash_to_revenue' in facts.missing_data or 'cash_conversion' in facts.missing_data:
            weaknesses_list.append("داده جریان نقد در دسترس نیست؛ ارزیابی کیفیت سود ناقص است")

        strengths_list = self._dedupe_preserve_order(strengths_list)
        weaknesses_list = self._dedupe_preserve_order(weaknesses_list)

        parts = []
        if len(weaknesses_list) >= 3:
            parts.append(f"شرکت با چالش‌های بنیادی متعددی مواجه است: {', '.join(weaknesses_list)}.")
            if strengths_list: parts.append(f"{', '.join(strengths_list)} از معدود نقاط قوت آن است.")
        elif len(weaknesses_list) == 2 and not strengths_list:
            parts.append(f"ضعف‌های اصلی شرکت شامل {weaknesses_list[0]} و {weaknesses_list[1]} می‌باشد.")
        elif len(weaknesses_list) == 1 and not strengths_list:
            parts.append(f"شرکت در حال حاضر با چالش {weaknesses_list[0]} دست‌وپنجه نرم می‌کند.")
        elif len(strengths_list) >= 3 and len(weaknesses_list) <= 1:
            parts.append(f"شرکت از نظر بنیادی در وضعیت نسبتاً مطلوبی قرار دارد؛ {', '.join(strengths_list)} است.")
            if weaknesses_list: parts.append(f"با این حال، {', '.join(weaknesses_list)} نیازمند توجه است.")
        elif len(strengths_list) == 2:
            parts.append(f"نقاط قوت اصلی شرکت شامل {strengths_list[0]} و {strengths_list[1]} می‌باشد.")
            if weaknesses_list: parts.append(f"با این حال، {', '.join(weaknesses_list)} نیازمند توجه است.")
        elif len(strengths_list) == 1:
            if len(weaknesses_list) == 1: parts.append(f"عملکرد شرکت در {strengths_list[0]} نقطهٔ قوت اصلی است، اما {weaknesses_list[0]} چالش اصلی آن محسوب می‌شود.")
            elif len(weaknesses_list) > 1: parts.append(f"با وجود {strengths_list[0]}، شرکت با چالش‌هایی در {', '.join(weaknesses_list)} مواجه است.")
            else: parts.append(f"مهم‌ترین نقطهٔ قوت شرکت {strengths_list[0]} می‌باشد.")
        elif not strengths_list and not weaknesses_list:
            parts.append("عملکرد شرکت در تمام ابعاد در سطح میانگین ارزیابی می‌شود.")
        else:
            pos_str = ', '.join(strengths_list) if strengths_list else "هیچ نقطه قوت برجسته‌ای"
            neg_str = ', '.join(weaknesses_list) if weaknesses_list else "هیچ نقطه ضعف برجسته‌ای"
            parts.append(f"عملکرد شرکت ترکیبی از {pos_str} و {neg_str} می‌باشد.")

        risk_level = facts.risk_level

        if risk_level in ('High', 'Critical'):
            parts.append(f"سطح ریسک تعدیل‌شده بالا ({risk_level}) است.")
        elif risk_level == 'Medium':
            parts.append(f"ریسک تعدیل‌شده در سطح متوسط قرار دارد.")
        else:
            parts.append("ریسک تعدیل‌شده در موتور امتیازدهی پایین است.")

        diagnostic_risks = []
        if isinstance(facts.risk_details, dict):
            risk_components = facts.risk_details.get('risk_components', [])

            if isinstance(risk_components, dict):
                for comp_name, comp_data in risk_components.items():
                    if isinstance(comp_data, dict) and comp_data.get('level') in ('high', 'critical') and comp_data.get('diagnostic_only'):
                        label = _translate_risk(comp_name)
                        diagnostic_risks.append(f"{label} (سطح {comp_data['level']})")
            elif isinstance(risk_components, list):
                for comp in risk_components:
                    if isinstance(comp, dict):
                        comp_name = comp.get('component_name') or comp.get('component_id') or 'unknown'
                        comp_data = comp
                    else:
                        comp_name = getattr(comp, 'component_name', 'unknown')
                        comp_data = comp.to_dict() if hasattr(comp, 'to_dict') else {}

                    if comp_data.get('level') in ('high', 'critical') and comp_data.get('diagnostic_only'):
                        label = _translate_risk(comp_name)
                        diagnostic_risks.append(f"{label} (سطح {comp_data['level']})")

            data_level = facts.risk_details.get('risk_aggregation', {}).get('data_risk', {}).get('level')
            if data_level in ('high', 'critical'):
                diagnostic_risks.append(f"ریسک داده (سطح {data_level})")

        if diagnostic_risks:
            parts.append(
                "با این حال، برخی ریسک‌های تشخیصی در سطح بالا قرار دارند و در نمره نهایی ریسک اعمال نشده‌اند: "
                + "، ".join(diagnostic_risks) + "."
            )

        if facts.has_major_consistency:
            parts.append("شایان ذکر است که داده‌های بنیادی این سهم دارای سطحی از ناسازگاری هستند که می‌تواند بر دقت تحلیل تأثیر بگذارد. تحلیل حاضر با فرض صحت داده‌های ورودی انجام شده است.")

        if not facts.decision_usable:
            parts.append("با این حال، سطح باور تحلیلی برای صدور توصیه قطعی کافی نیست.")

        thesis_text = ' '.join(parts)

        if facts.data_risk_level in ('critical', 'high'):
            thesis_text = "با وجود ریسک داده‌ای بالا، " + thesis_text

        return thesis_text

    def _risk_summary(self, facts: Facts) -> str:
        rd = facts.risk_details
        if isinstance(rd, dict):
            floor_events = rd.get('risk_aggregation', {}).get('floor_events', [])
            for event in floor_events:
                if event.get('trigger') == 'data_risk_high':
                    return "کاهش اعتماد به داده‌ها (data risk بالا)"
            data_level = rd.get('risk_aggregation', {}).get('data_risk', {}).get('level')
            if data_level in ('high', 'critical'):
                if facts.anomaly_count > 0:
                    return f"سطح ریسک داده {data_level} (وجود داده‌های پرت)"
                else:
                    return f"سطح ریسک داده {data_level} (هشدارهای ناسازگاری/کیفیت داده)"

            components = rd.get('risk_components', {})
            if isinstance(components, dict):
                for comp_key, comp_data in components.items():
                    if isinstance(comp_data, dict) and comp_data.get('level') in ('high', 'critical'):
                        label = _translate_risk(comp_key)
                        prefix = "هشدار تشخیصی" if comp_data.get('diagnostic_only', False) else "ریسک"
                        return f"{prefix} {label} (سطح {comp_data.get('level')})"
            elif isinstance(components, list):
                for comp in components:
                    if isinstance(comp, dict):
                        comp_key = comp.get('component_name') or comp.get('component_id') or 'unknown'
                        comp_data = comp
                    else:
                        comp_key = getattr(comp, 'component_name', 'unknown')
                        comp_data = comp.to_dict() if hasattr(comp, 'to_dict') else {}

                    if comp_data.get('level') in ('high', 'critical'):
                        label = _translate_risk(comp_key)
                        prefix = "هشدار تشخیصی" if comp_data.get('diagnostic_only', False) else "ریسک"
                        return f"{prefix} {label} (سطح {comp_data.get('level')})"

            return f"ریسک کلی {facts.risk_level}"
        return "شرایط عمومی"

    def _key_risks(self, facts: Facts) -> List[str]:
        material_risks = []
        diagnostic_risks = []

        rd = facts.risk_details
        if isinstance(rd, dict):
            components_raw = rd.get('risk_components', [])

            if isinstance(components_raw, dict):
                components_list = []
                for comp_key, comp_data in components_raw.items():
                    if isinstance(comp_data, dict):
                        comp_copy = comp_data.copy()
                        if 'component_name' not in comp_copy:
                            comp_copy['component_name'] = _translate_risk(comp_key)
                        if 'component_id' not in comp_copy:
                            comp_copy['component_id'] = comp_key
                        components_list.append(comp_copy)
                    else:
                        components_list.append(comp_data)
            elif isinstance(components_raw, list):
                components_list = components_raw
            else:
                components_list = []

            for comp in components_list:
                if isinstance(comp, dict):
                    comp_data = comp
                    comp_key = comp.get('component_id') or comp.get('component_name') or 'unknown'
                else:
                    comp_key = getattr(comp, 'component_name', 'unknown')
                    comp_data = comp.to_dict() if hasattr(comp, 'to_dict') else {}

                if not isinstance(comp_data, dict):
                    continue

                dedup_status = comp_data.get('dedup_status')
                effective_modifier = comp_data.get('effective_modifier', 0)
                component_score = comp_data.get('component_score')
                component_name = comp_data.get('component_name') or _translate_risk(comp_key)

                if dedup_status in ('applied', 'DEDUP_APPLIED') and effective_modifier != 0:
                    score_str = f"{component_score:.2f}/100" if component_score is not None else ""
                    # P8c-CLEAR-TEXT: «اثر +0.20» گمراه‌کننده بود چون effective_modifier
                    # یک weight مثبت (سهم) است، نه امتیاز علامت‌دار.
                    effect_str = f" (سهم: {effective_modifier:.2f})" if effective_modifier else ""
                    material_risks.append(f"{component_name}: {score_str}{effect_str}".strip())
                elif dedup_status == 'rejected' or (comp_data.get('final_effect', 0) == 0 and component_score is not None and component_score >= self.cfg.diagnostic_component_score_threshold):
                    score_str = f"{component_score:.2f}/100" if component_score is not None else ""
                    diagnostic_risks.append(f"{component_name} (diagnostic) - امتیاز مؤلفه {score_str}".strip())

            for comp in components_list:
                if isinstance(comp, dict):
                    comp_data = comp
                    comp_key = comp.get('component_id') or comp.get('component_name') or 'unknown'
                else:
                    comp_key = getattr(comp, 'component_name', 'unknown')
                    comp_data = comp.to_dict() if hasattr(comp, 'to_dict') else {}

                if not isinstance(comp_data, dict):
                    continue

                if comp_data.get('level') in ('high', 'critical') and comp_data.get('diagnostic_only', False):
                    label = _translate_risk(comp_key)
                    msg = f"هشدار تشخیصی {label}: {comp_data.get('level')}"
                    if msg not in diagnostic_risks:
                        diagnostic_risks.append(msg)

            data_level = rd.get('risk_aggregation', {}).get('data_risk', {}).get('level')
            if data_level in ('high', 'critical'):
                if facts.anomaly_count > 0:
                    data_msg = f"ریسک داده: {data_level} (وجود داده‌های پرت)"
                else:
                    data_msg = f"ریسک داده: {data_level} (هشدارهای ناسازگاری/کیفیت داده)"
                material_risks.append(data_msg)

        for f in facts.flags:
            if f.get('severity') in ('major', 'critical'):
                flag_text = f"پرچم {f.get('flag', '')} (severity {f.get('severity')})"
                if f.get('diagnostic_only', False):
                    diagnostic_risks.append(f"{flag_text} (هشدار)")
                else:
                    material_risks.append(flag_text)

        if facts.roe_real is not None and -1.0 <= facts.roe_real < 0:
            _roe_pct_str = format_ratio_pct(facts.roe_real, digits=1)
            if _roe_pct_str is not None:
                material_risks.append(f"سودآوری واقعی منفی: {_roe_pct_str}")
        if facts.real_revenue_growth_9m is not None and facts.real_revenue_growth_9m < 0:
            material_risks.append(f"رشد حقیقی ۹ماهه منفی: {facts.real_revenue_growth_9m*100:.1f}٪")
        if facts.real_revenue_growth_3m is not None and facts.real_revenue_growth_3m < 0:
            material_risks.append(f"رشد حقیقی ۳ماهه منفی: {facts.real_revenue_growth_3m*100:.1f}٪")
        if facts.real_growth_stability is not None and facts.real_growth_stability <= 70:
            material_risks.append(f"ثبات رشد واقعی پایین: {facts.real_growth_stability:.2f}")
        cfg = _get_narrative_config()
        if (facts.growth_consistency is not None and
                facts.growth_consistency < cfg.growth_consistency_low_threshold):
            material_risks.append(f"پایداری رشد پایین: {facts.growth_consistency:.2f}")
        if 'operating_cash_to_revenue' in facts.missing_data:
            material_risks.append("داده جریان نقد در دسترس نیست؛ ارزیابی ریسک نقدینگی ناقص است")

        final_risks = []
        final_risks.extend(material_risks[:3])
        final_risks.extend(diagnostic_risks[:3])

        if not final_risks:
            if facts.risk_level != 'Low':
                final_risks.append(f"سطح ریسک کلی: {facts.risk_level}.")
            else:
                final_risks.append('ریسک عمده‌ای شناسایی نشد.')

        final_risks = self._dedupe_preserve_order(final_risks)
        return final_risks[:6]

    def _key_opportunities(self, facts: Facts) -> List[str]:
        opps = []
        for driver in facts.top_positive[:5]:
            impact = driver.get('impact', 0.0)
            concept = self._driver_concept(driver, positive=True)
            opps.append(f"{concept} ({impact:+.2f} امتیاز)")
        if facts.momentum_real_12m is not None and facts.momentum_real_12m >= 0:
            opps.append(f"مومنتوم واقعی ۱۲‌ماهه مثبت: {facts.momentum_real_12m:.1%}")
        if facts.real_growth_stability is not None and facts.real_growth_stability > 70:
            opps.append(f"ثبات رشد واقعی بالا: {facts.real_growth_stability:.2f}")
        if not opps:
            opps.append('منتظر بهبود شرایط بنیادی باشید')
        return opps[:5]

    def _watch_list(self, facts: Facts) -> List[str]:
        items = []
        for driver in facts.top_negative[:5]:
            key = driver.get('key', '')
            label = _translate(key)
            if 'debt' in key:
                items.append("کاهش نسبت بدهی به دارایی")
            elif 'icr' in key:
                items.append("حفظ پوشش هزینه بهره")
            elif 'roe' in key:
                items.append("بهبود بازده حقوق صاحبان سهام")
            elif 'margin' in key:
                items.append("حفظ حاشیه سود")
            elif 'cash' in key:
                items.append("حفظ جریان نقد عملیاتی مثبت")
            elif 'momentum' in key:
                items.append("تثبیت روند قیمتی مثبت")
            elif 'vol' in key:
                items.append("افزایش حجم فروش")
            elif 'prod' in key:
                items.append("افزایش تولید")
            elif 'quality' in key:
                items.append("بهبود کیفیت رشد")
            else:
                items.append(f"بهبود {label}")

        fs = facts.final_score
        if fs >= self.cfg.buy_score_threshold: items.append("پایش مستمر برای حفظ شرایط")
        elif facts.classification == 'Near Buy': items.append("تداوم شرایط فعلی برای ورود به محدوده خرید")
        elif facts.classification == 'Watchlist': items.append("پایش مستمر برای تصمیم‌گیری")
        elif fs < self.cfg.watchlist_low_score_threshold and facts.classification == 'Risk':
            items.append("خروج از وضعیت پرریسک (Risk)")
        if not items: items.append("پایش مستمر پارامترهای کلیدی")
        return items[:5]

    def _why_not(self, facts: Facts) -> List[str]:
        reasons = []
        limiting = facts.decision_trace.get('limiting_factors', {})
        limiting_reasons = limiting.get('limiting_reasons', [])
        if limiting_reasons:
            reasons.append("عوامل محدودکننده:")
            for reason in limiting_reasons[:4]:
                reasons.append(f"- {reason}")
        else:
            weak_drivers = facts.top_negative[:3]
            if weak_drivers:
                for driver in weak_drivers:
                    key = driver.get('key', 'unknown')
                    impact = driver.get('impact', 0)
                    label = _translate(key)
                    reasons.append(f"- {label} ({impact:+.2f})")
            else:
                reasons.append("- مورد خاصی وجود ندارد؛ پایش مستمر توصیه می‌شود.")
        if facts.roe_status == 'DEGRADED':
            reasons.append("- ROE با داده‌های ناسازگار (reliability کاهش‌یافته) استفاده شده است")
        if facts.data_risk_level in ('high', 'critical'):
            reasons.append("- ریسک داده بالا است و باید با احتیاط تفسیر شود")
        return reasons

    def _strategic_outlook(self, facts: Facts) -> str:
        parts = []
        fs = facts.final_score
        limiting_reasons = facts.decision_trace.get('limiting_factors', {}).get('limiting_reasons', [])
        if limiting_reasons:
            parts.append("برای بهبود توصیه، رفع این محدودیت‌ها ضروری است: " + "، ".join(limiting_reasons[:3]))
        if not parts:
            if fs >= self.cfg.buy_score_threshold:
                parts.append("با تداوم عملکرد فعلی، توصیه می‌تواند حفظ یا ارتقا یابد.")
            else:
                parts.append("پایش مستمر و بهبود پارامترهای کلیدی برای ارتقای توصیه ضروری است.")
        return ' | '.join(parts)

    @staticmethod
    def _driver_contributions(facts: Facts) -> List[Dict]:
        contribs = []
        cfg = _get_narrative_config()
        sorted_drivers = sorted(facts.driver_trace.items(), key=lambda x: abs(x[1]), reverse=True)
        for driver, impact in sorted_drivers[:5]:
            if impact > cfg.strong_contribution_threshold:
                contribs.append({
                    'driver': driver,
                    'contribution': round(impact, 2),
                    'type': 'weighted_contribution',
                    'statement': f"{driver} با contribution مثبت {impact:.2f} در امتیازدهی ثبت شده است."
                })
            elif impact < -cfg.strong_contribution_threshold:
                contribs.append({
                    'driver': driver,
                    'contribution': round(impact, 2),
                    'type': 'weighted_contribution',
                    'statement': f"{driver} با contribution منفی {impact:.2f} در امتیازدهی ثبت شده است."
                })
        return contribs[:6]


class ConsistencyEngine:
    @staticmethod
    def check(narrative: Dict, facts: Facts) -> List[str]:
        warnings = []
        thesis = narrative.get('thesis', '')
        if facts.classification in ('Distressed', 'Risk') and 'خرید' in thesis:
            warnings.append("طبقه‌بندی پرریسک با اشاره به خرید در thesis تناقض دارد.")
        if facts.classification in ('Near Buy', 'Quality/Buy Candidate') and 'فروش' in thesis:
            warnings.append("طبقه‌بندی خرید با اشاره به فروش در thesis تناقض دارد.")
        return warnings


class NarrativeEngine:
    def __init__(self):
        self.config = ConfigManager.get_instance()
        self.enabled = self.config.get('narrative_engine', 'enable', default=False)
        self.selector = StorySelector()
        self.composer = NarrativeComposer()
        self.consistency = ConsistencyEngine()

    # ------------------ NEW METHODS ------------------
    def build_key_risks(self, risk_components: list, flags: list,
                        risk_score: float, risk_level: str) -> List[str]:
        """تولید key_risks با ترکیب ریسک‌های عددی و ریسک‌های کیفی مهم."""
        risks = []
        for comp in risk_components:
            if isinstance(comp, dict):
                dedup_status = comp.get('dedup_status')
                effective_modifier = comp.get('effective_modifier', 0)
                component_score = comp.get('component_score')
                component_name = comp.get('component_name', 'Unknown')
                if dedup_status in ('applied', 'DEDUP_APPLIED') and effective_modifier != 0:
                    score_str = f"{component_score:.2f}/100" if component_score is not None else ""
                    effect_str = f" (سهم: {effective_modifier:.2f})" if effective_modifier else ""
                    risks.append(f"{component_name}: {score_str}{effect_str}".strip())
            else:
                dedup_status = getattr(comp, 'dedup_status', None)
                effective_modifier = getattr(comp, 'effective_modifier', 0)
                component_score = getattr(comp, 'component_score', None)
                component_name = getattr(comp, 'component_name', 'Unknown')
                if dedup_status in ('applied', 'DEDUP_APPLIED') and effective_modifier != 0:
                    score_str = f"{component_score:.2f}/100" if component_score is not None else ""
                    effect_str = f" (سهم: {effective_modifier:.2f})" if effective_modifier else ""
                    risks.append(f"{component_name}: {score_str}{effect_str}".strip())

        for flag in flags:
            if isinstance(flag, dict):
                severity = flag.get('severity', '')
                diagnostic_only = flag.get('diagnostic_only', True)
                if severity in ('major', 'critical') and diagnostic_only:
                    risks.append(f"{flag.get('flag', '')} (هشدار {severity})")
            else:
                severity = getattr(flag, 'severity', '')
                diagnostic_only = getattr(flag, 'diagnostic_only', True)
                if severity in ('major', 'critical') and diagnostic_only:
                    risks.append(f"{getattr(flag, 'flag', '')} (هشدار {severity})")

        if not risks:
            if risk_score < 20:
                risks.append("ریسک عمده‌ای شناسایی نشد.")
            else:
                risks.append(f"ریسک عددی {risk_score:.2f}/100 (سطح {risk_level})")
        return risks[:6]

    def build_top_factors(self, module_scores: Dict[str, float]) -> Tuple[List[str], List[str]]:
        """تولید top_positive و top_negative بر اساس نمرات ماژول‌ها."""
        if not module_scores:
            return [], []
        sorted_modules = sorted(module_scores.items(), key=lambda x: x[1], reverse=True)
        top_positive = [f"{_module_name(name)}: {score:.2f}" for name, score in sorted_modules[:2]]
        top_negative = [f"{_module_name(name)}: {score:.2f}" for name, score in sorted_modules[-2:]]
        return top_positive, top_negative

    def build_momentum_note(self, derived: dict, key_metrics: dict) -> str:
        """تولید جمله توصیفی مومنتوم اسمی و واقعی."""
        nominal_12m = key_metrics.get('momentum_12m', 0)
        real_return = derived.get('real_return_pct', None) or derived.get('momentum_real_12m', None)
        if real_return is not None:
            return f"مومنتوم اسمی ۱۲‌ماهه {nominal_12m:+.1f}٪ اما بازده واقعی {real_return:+.1f}٪ است."
        return f"مومنتوم اسمی ۱۲‌ماهه {nominal_12m:+.1f}٪"

    def compose_narrative_summary(self, result: AnalysisResult) -> Dict:
        """تولید خلاصه روایت با فیلدهای top_positive, top_negative, key_risks."""
        module_scores = {}
        if result.module_scores is not None:
            for mod in ['valuation', 'profitability', 'growth', 'financial_health', 'momentum']:
                score = getattr(result.module_scores, mod, None)
                if score is not None:
                    module_scores[mod] = score

        top_positive, top_negative = self.build_top_factors(module_scores)

        risk_components = []
        if hasattr(result, '_risk_details') and isinstance(result._risk_details, dict):
            comps = result._risk_details.get('risk_components', [])
            if isinstance(comps, dict):
                for key, comp in comps.items():
                    if isinstance(comp, dict):
                        comp_copy = comp.copy()
                        comp_copy.setdefault('component_name', _translate_risk(key))
                        risk_components.append(comp_copy)
                    else:
                        risk_components.append(comp)
            elif isinstance(comps, list):
                risk_components = comps

        flags = []
        if hasattr(result, 'flags'):
            for f in result.flags:
                if isinstance(f, FlagItem):
                    flags.append({
                        'flag': f.flag,
                        'severity': f.severity,
                        'diagnostic_only': f.diagnostic_only,
                    })
                elif isinstance(f, dict):
                    flags.append(f)

        risk_score = getattr(result, 'risk_score', 0.0)
        risk_level = getattr(result, '_risk_level', 'Medium')

        key_risks = self.build_key_risks(risk_components, flags, risk_score, risk_level)

        derived = getattr(result, '_derived', {}) or {}
        key_metrics = getattr(result, 'key_metrics', {}) or {}
        momentum_note = self.build_momentum_note(derived, key_metrics)
        if momentum_note:
            key_risks.append(momentum_note)

        return {
            'top_positive': top_positive,
            'top_negative': top_negative,
            'key_risks': key_risks,
        }

    # ------------------ EXISTING generate_all ------------------
    def generate_all(self,
                     result: AnalysisResult,
                     interaction_result: Optional[Any] = None,
                     module_details: Optional[Dict[str, Any]] = None,
                     real_revenue_growth_3m: Optional[float] = None,
                     real_revenue_growth_9m: Optional[float] = None,
                     overall_decision_risk_level: Optional[str] = None,
                     **kwargs) -> Dict:
        """
        تولید خروجی کامل narrative.

        ✅ F‑37: پارامترهای real_revenue_growth_3m/9m و overall_decision_risk_level
        حالا پذیرفته می‌شوند تا pipeline نیازی به fallback نداشته باشد.
        ✅ F‑02: top_positive و top_negative به output اضافه شده‌اند.
        """
        if not self.enabled:
            return {
                'symbol': result.symbol,
                'executive_summary': '',
                'thesis': '',
                'key_risks': [],
                'key_opportunities': [],
                'watch_list': [],
                'why_not': [],
                'explanation': '',
                'driver_contributions': [],
                'consistency_warnings': [],
                'strengths_text': [],
                'weaknesses_text': [],
                'classification_narrative': '',
                'narrative_path': '',
                'strategic_outlook': '',
                'missing_data_summary': {},
                'real_roe': None,
                'real_revenue_growth_3m': real_revenue_growth_3m,
                'real_revenue_growth_9m': real_revenue_growth_9m,
                'data_risk_level': None,
                'real_growth_stability': None,
                'momentum_real_12m': None,
                'top_positive': [],
                'top_negative': [],
                'overall_decision_risk_level': overall_decision_risk_level,
            }

        facts = Facts(result, interaction_result, module_details)

        if real_revenue_growth_3m is not None:
            facts.real_revenue_growth_3m = real_revenue_growth_3m
        if real_revenue_growth_9m is not None:
            facts.real_revenue_growth_9m = real_revenue_growth_9m

        story = self.selector.select(facts)
        composed = self.composer.compose(facts)

        class_label = facts.classification
        risk_level = facts.risk_level

        if risk_level in ('High', 'Critical'):
            classification_narrative = f"{class_label} (با ریسک {risk_level})"
        elif risk_level == 'Medium':
            classification_narrative = f"{class_label} (ریسک متوسط)"
        else:
            classification_narrative = class_label

        consistency_warnings = facts.consistency_warnings.copy()
        narrative_consistency_warnings = self.consistency.check(composed, facts)
        consistency_warnings.extend(narrative_consistency_warnings)

        seen = set()
        unique_warnings = []
        for w in consistency_warnings:
            if w not in seen:
                seen.add(w)
                unique_warnings.append(w)

        explanation = self._build_explanation(facts)

        executive_summary = composed.get('executive_summary', '')
        if facts.symbol not in executive_summary:
            executive_summary = f"نماد: {facts.symbol}\n{executive_summary}"

        missing_data_summary = facts.missing_data

        top_positive, top_negative = self._build_module_top_factors(facts)

        key_risks = composed.get('key_risks') or []
        if not key_risks:
            key_risks = self._fallback_key_risks(facts)

        final_overall_risk = overall_decision_risk_level
        if final_overall_risk is None:
            final_overall_risk = getattr(
                result, 'overall_decision_risk_level',
                getattr(result, '_risk_level', risk_level)
            )

        return {
            'symbol': facts.symbol,
            'final_score': facts.final_score,
            'story_title': story['theme'],
            'story_type': story.get('tone', 'neutral'),
            'thesis': composed.get('thesis', ''),
            'investment_thesis': composed['investment_thesis'],
            'key_risks': key_risks,
            'key_opportunities': composed['key_opportunities'],
            'watch_list': composed['watch_list'],
            'why_not': composed['why_not'],
            'executive_summary': executive_summary,
            'explanation': explanation,
            'driver_contributions': composed['driver_contributions'],
            'relationships': interaction_result.cross_penalties if interaction_result else [],
            'consistency_warnings': unique_warnings,
            'strengths_text': composed.get('strengths_text', []),
            'weaknesses_text': composed.get('weaknesses_text', []),
            'classification_narrative': classification_narrative,
            'narrative_path': composed.get('narrative_path', ''),
            'strategic_outlook': composed.get('strategic_outlook', ''),
            'missing_data_summary': missing_data_summary,
            'real_roe': facts.roe_real,
            'real_revenue_growth_3m': facts.real_revenue_growth_3m,
            'real_revenue_growth_9m': facts.real_revenue_growth_9m,
            'data_risk_level': facts.data_risk_level,
            'real_growth_stability': facts.real_growth_stability,
            'momentum_real_12m': facts.momentum_real_12m,
            'top_positive': top_positive,
            'top_negative': top_negative,
            'overall_decision_risk_level': final_overall_risk,
        }

    # ------------------ compose_narrative wrapper ------------------
    def compose_narrative(
        self,
        result: AnalysisResult,
        risk_components: Optional[List[Any]] = None,
        flags: Optional[List[Any]] = None,
        module_scores: Optional[Any] = None,
        # DEFECT-CONFIRMED-18: top_factors removed. It was
        # declared but never consumed. If a caller still passes
        # it, it will be captured silently by **kwargs.
        real_revenue_growth_3m: Optional[float] = None,
        real_revenue_growth_9m: Optional[float] = None,
        overall_decision_risk_level: Optional[str] = None,
        module_details: Optional[Dict[str, Any]] = None,  # PATCH-19
        **kwargs,
    ) -> Dict:
        """
        ✅ F‑37: Wrapper سازگار با pipeline.
        PATCH-19: module_details پاس داده می‌شود تا momentum_real_12m
        و سایر sub-details در Facts پر شوند.
        """
        try:
            output = self.generate_all(
                result=result,
                module_details=module_details,  # PATCH-19
                real_revenue_growth_3m=real_revenue_growth_3m,
                real_revenue_growth_9m=real_revenue_growth_9m,
                overall_decision_risk_level=overall_decision_risk_level,
            )
        except Exception as e:
            logger.error(
                f"compose_narrative failed: {e}", exc_info=True
            )
            output = {
                'symbol': getattr(result, 'symbol', None),
                'executive_summary': '',
                'top_positive': [],
                'top_negative': [],
                'key_risks': [],
                'status': 'fallback_due_to_error',
                'error': str(e),
            }

        if overall_decision_risk_level is not None and \
                not output.get('overall_decision_risk_level'):
            output['overall_decision_risk_level'] = overall_decision_risk_level

        return output

    # ------------------ Private helpers ------------------
    def _build_module_top_factors(self, facts: Facts) -> Tuple[List[str], List[str]]:
        """✅ F‑02: ساخت top_positive و top_negative از نمرات ماژول‌ها."""
        module_scores = {
            k: v for k, v in facts.module_scores.items()
            if v is not None
        }
        if not module_scores:
            return [], []

        sorted_modules = sorted(module_scores.items(), key=lambda x: x[1], reverse=True)

        top_positive = [
            f"{_module_name(name)}: {score:.2f}"
            for name, score in sorted_modules[:3]
            if score >= 60
        ]
        if len(top_positive) < 2:
            top_positive = [
                f"{_module_name(name)}: {score:.2f}"
                for name, score in sorted_modules[:2]
            ]

        bottom = sorted_modules[-3:]
        top_negative = [
            f"{_module_name(name)}: {score:.2f}"
            for name, score in bottom
            if score < 50
        ]
        if not top_negative:
            top_negative = [
                f"{_module_name(name)}: {score:.2f}"
                for name, score in sorted_modules[-2:]
            ]

        return top_positive, top_negative

    def _fallback_key_risks(self, facts: Facts) -> List[str]:
        """✅ F‑02: fallback برای key_risks اگر composer خالی برگرداند."""
        risks = []

        risk_details = facts.risk_details
        if isinstance(risk_details, dict):
            components = risk_details.get('risk_components', [])
            if isinstance(components, dict):
                components_iter = list(components.values())
            elif isinstance(components, list):
                components_iter = components
            else:
                components_iter = []

            for comp in components_iter:
                if isinstance(comp, dict):
                    level = comp.get('level')
                    score = comp.get('component_score')
                    name = comp.get('component_name') or comp.get('component_id') or 'unknown'
                else:
                    level = getattr(comp, 'level', None)
                    score = getattr(comp, 'component_score', None)
                    name = getattr(comp, 'component_name', 'unknown')

                if level in ('high', 'critical'):
                    label = _translate_risk(name)
                    score_str = f" ({score:.2f}/100)" if isinstance(score, (int, float)) else ""
                    risks.append(f"ریسک {label}: {level}{score_str}")

        for f in facts.flags:
            severity = f.get('severity') if isinstance(f, dict) else getattr(f, 'severity', None)
            if severity in ('major', 'critical'):
                flag_text = f.get('flag') if isinstance(f, dict) else getattr(f, 'flag', '')
                risks.append(f"هشدار {flag_text} (severity {severity})")

        if facts.data_risk_level in ('high', 'critical'):
            risks.append(f"ریسک داده: {facts.data_risk_level}")

        if not risks:
            if facts.risk_level == 'Low':
                risks.append("ریسک عمده‌ای شناسایی نشد.")
            else:
                risks.append(f"سطح ریسک کلی: {facts.risk_level}")

        return risks[:6]

    def _build_explanation(self, facts: Facts) -> str:
        lines = [f"امتیاز شواهد (Evidence Score): {facts.evidence_score:.2f}"]
        lines.append(f"امتیاز نهایی (Final Score): {facts.final_score:.2f}")
        lines.append(f"طبقه‌بندی: {facts.classification}")

        final_stars = facts.stars
        stars_text = "★" * final_stars + "☆" * (5 - final_stars)
        lines.append(f"ستاره‌ها: {stars_text}")

        lines.append(f"سطح ریسک (تعدیل‌شده): {facts.risk_level}")
        if facts.confidence_score > 0:
            lines.append(f"اطمینان: {facts.confidence_score:.0f}٪")

        if facts.data_trust is not None:
            lines.append(f"اعتماد به داده‌ها (Data Trust): {facts.data_trust:.2f}٪")
        if facts.data_risk_level is not None:
            lines.append(f"سطح ریسک داده (Data Risk): {facts.data_risk_level}")
        if facts.data_trust is not None and facts.data_risk_level is not None:
            lines.append(
                "نکته: Data Trust بالا به معنای کامل بودن داده‌هاست، "
                "اما Data Risk ممکن است به دلیل ناسازگاری‌های خاص همچنان بالا باشد."
            )

        rule_log = facts.decision_trace.get('classification_recommendation_rules', [])
        if rule_log:
            lines.append("قوانین تصمیم فعال:")
            for rule in rule_log:
                lines.append(f"  - {rule.get('rule', '')}: {rule.get('reason', '')}")

        return '\n'.join(lines)