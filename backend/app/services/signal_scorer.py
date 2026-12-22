"""
AI Signal Scorer — XGBoost regressor with SHAP explainability.
Predicts continuous return-on-risk (RoR). Threshold: predicted RoR > 12%.

FIX #4: SHAP TreeExplainer cached at load time — never rebuilt per inference call.
FIX #4: Scoring runs in ThreadPoolExecutor to avoid blocking the asyncio event loop.
FIX #5: Counterfactual scoring method added for walk-forward training integrity.
FIX #6: Uncertainty quantification — rejects trades in the ambiguous zone near threshold.

SUGGESTIONS IMPLEMENTED:
- S1: Two new features in SignalFeatures (credit_theta_rate, vix_term_slope).
      Both have safe defaults so existing callers don't break.
- S2: Superseded by S3 — no calibration needed for a regressor.
- S3: Model is now XGBRegressor predicting RoR. Inference uses predict() not
      predict_proba(). Legacy classifier models are still supported via auto-detection.
- S4: Staleness check at load time — logs WARNING if model data is >90 days old.
"""

import asyncio
import math
import pickle
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import numpy as np

from app.core.config import settings
from app.utils.logger import get_logger

logger = get_logger(__name__)

# S1: Updated feature list — 15 features (was 13).
# New: credit_theta_rate, vix_term_slope
FEATURE_NAMES = [
    "iv_rank", "iv_percentile", "vix_level",
    "spy_rsi_14", "spy_adx_14", "spy_trend_direction",
    "days_to_expiry", "short_strike_delta",
    "spread_width", "credit_to_width_ratio",
    "earnings_days_away", "spy_realized_vol_20d",
    "iv_minus_rv",
    # S1 new features
    "credit_theta_rate",   # daily credit as % of max risk (theta efficiency)
    "vix_term_slope",      # VIX3M / VIX (>1 = contango = normal)
]

# S3: Default RoR threshold — predicted RoR must exceed 12% to approve
DEFAULT_ROR_THRESHOLD = 0.12

# FIX #6: Trades scoring within this band of the threshold are rejected
# as "uncertain" — the model is not confident enough to approve
UNCERTAINTY_BAND = 0.05

# Load gate: an artifact scores signals only with all of this evidence.
MIN_DIRECTIONAL_ACCURACY = 0.55
MAX_MODEL_AGE_DAYS = 90
MIN_EVALUATION_TRADES = 150          # the evaluator's own floor for any conclusion
MIN_VALIDATION_ROWS = 30
MIN_TRAINING_ROWS = 60
EVALUATION_COST_ROR = 0.03           # must equal the evaluator's assumed cost per trade

# No reviewed promotion process exists yet, so no artifact is loaded whatever it claims: the
# evaluator's PASS comes from simulated trades and only supports paper testing. Turning this
# on is a reviewed change with the owner's approval.
MODEL_PROMOTION_ENABLED = False

# Shared thread pool for non-blocking inference
_INFERENCE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="scorer")


@dataclass
class SignalFeatures:
    """All 15 features used by the signal scorer (13 original + 2 S1 additions)."""
    iv_rank: float
    iv_percentile: float
    vix_level: float
    spy_rsi_14: float
    spy_adx_14: float
    spy_trend_direction: float           # 1.0 = above SMA, -1.0 = below SMA
    days_to_expiry: float
    short_strike_delta: float
    spread_width: float
    credit_to_width_ratio: float
    earnings_days_away: float            # capped at 60 (C2)
    spy_realized_vol_20d: float
    iv_minus_rv: float
    # S1 new features — safe defaults for backward compatibility
    credit_theta_rate: float = 0.0      # credit_to_width / DTE; computed if 0
    vix_term_slope: float = 1.05        # VIX3M / VIX; default = mild contango

    def __post_init__(self) -> None:
        # S1: Auto-compute credit_theta_rate from existing fields if not set
        if self.credit_theta_rate == 0.0 and self.days_to_expiry > 0:
            self.credit_theta_rate = self.credit_to_width_ratio / max(self.days_to_expiry, 1.0)

    def to_array(self) -> np.ndarray:
        return np.array([[
            self.iv_rank, self.iv_percentile, self.vix_level,
            self.spy_rsi_14, self.spy_adx_14, self.spy_trend_direction,
            self.days_to_expiry, self.short_strike_delta,
            self.spread_width, self.credit_to_width_ratio,
            self.earnings_days_away, self.spy_realized_vol_20d,
            self.iv_minus_rv,
            self.credit_theta_rate, self.vix_term_slope,
        ]])


@dataclass
class FeatureImpact:
    """SHAP explanation for a single feature."""
    feature_name: str
    value: float
    shap_value: float
    direction: str   # "positive" | "negative" | "neutral"


@dataclass
class ScoreResult:
    """Full result from scoring a signal."""
    score: float                # S3: predicted RoR (e.g. 0.18 = 18% RoR) or classifier proba
    approved: bool
    threshold: float            # S3: min_ror threshold (e.g. 0.12)
    uncertain: bool             # FIX #6: True if score is in uncertainty band
    features: SignalFeatures
    feature_impacts: list[FeatureImpact]
    model_version: str
    model_type: str = "classifier"   # S3: "regressor" or "classifier"
    rejection_reason: Optional[str] = None


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def rejection_reason(saved: dict, today: Optional[date] = None) -> Optional[str]:
    """Why this artifact must not score signals, or None. Missing evidence is a rejection.

    This stops an unproven model being activated by mistake. It is not a security boundary:
    the evidence travels inside the file, and unpickling an untrusted file is unsafe anyway.
    """
    model = saved["model"]
    if saved.get("model_type") != "regressor":
        return "incompatible: not a return-on-risk regressor"
    if saved.get("feature_names") != FEATURE_NAMES:
        return "incompatible: feature names or order differ from this code"
    threshold = saved.get("ror_threshold")
    if not _number(threshold) or not math.isclose(threshold, DEFAULT_ROR_THRESHOLD):
        return "incompatible: threshold is not the one the evaluator tests"

    metrics = saved.get("metrics")
    if not isinstance(metrics, dict):
        return "no validation metrics"
    r2, directional = metrics.get("r2"), metrics.get("directional_accuracy")
    if not _number(r2) or not _number(directional):
        return "validation metrics missing or not finite"
    if r2 <= 0:
        return f"r2={r2:.3f} is not positive — no better than predicting the mean"
    if not MIN_DIRECTIONAL_ACCURACY <= directional <= 1:
        return f"directional_accuracy={directional:.3f} is not distinguishable from a coin flip"

    for key, floor in (("n_train", MIN_TRAINING_ROWS), ("n_val", MIN_VALIDATION_ROWS)):
        count = metrics.get(key)
        if not isinstance(count, int) or isinstance(count, bool) or count < floor:
            return f"validation metrics lack {key} of at least {floor}"

    evaluation = saved.get("evaluation")
    if not isinstance(evaluation, dict) or evaluation.get("verdict") != "PASS":
        return "no PASS from ml.evaluate_signal_scorer"
    n_oof = evaluation.get("n_oof")
    if not isinstance(n_oof, int) or n_oof < MIN_EVALUATION_TRADES:
        return f"evaluation covers fewer than {MIN_EVALUATION_TRADES} out-of-fold trades"

    cutoff_used, cost = evaluation.get("gate_cutoff"), evaluation.get("cost_ror_per_trade")
    if (not _number(cutoff_used) or not math.isclose(cutoff_used, DEFAULT_ROR_THRESHOLD + UNCERTAINTY_BAND)
            or not _number(cost) or not math.isclose(cost, EVALUATION_COST_ROR)
            or evaluation.get("feature_names") != FEATURE_NAMES):
        return "the evaluation was not run with this code's gate, cost and features"

    date_range = saved.get("date_range")
    try:
        cutoff = date.fromisoformat(date_range["to"])
    except (KeyError, TypeError, ValueError):
        return "training cutoff date missing or unreadable"
    age = ((today or date.today()) - cutoff).days
    if not 0 <= age <= MAX_MODEL_AGE_DAYS:
        return f"stale or future-dated: trained through {cutoff} ({age} days ago, limit {MAX_MODEL_AGE_DAYS})"

    probe = np.asarray(model.predict(np.zeros((1, len(FEATURE_NAMES)))), dtype=float)
    if probe.shape != (1,) or not np.isfinite(probe).all():
        return "incompatible: model does not return one finite prediction for this feature vector"
    return None


def _json_safe(value):
    """Metrics are shown in JSON responses, which cannot carry NaN, infinity or odd types."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else str(value)
    return str(value)


class SignalScorer:
    """
    XGBoost-based signal scorer.
    Loads pre-trained model from model_registry/.
    Falls back to heuristic scoring if model not yet trained.

    FIX #4: SHAP explainer is cached once at load time.
    FIX #4: score_async() runs inference off the asyncio event loop.
    S3: Auto-detects regressor vs classifier from saved model metadata.
    S4: Rejects a model whose training data is >90 days old.

    A model is used only if it passes ``rejection_reason`` at load; otherwise the heuristic scores.
    """

    def __init__(self) -> None:
        self.model = None
        self.model_version = "untrained"
        self.model_type = "classifier"   # S3: "regressor" or "classifier"
        self._ror_threshold = DEFAULT_ROR_THRESHOLD
        # FIX #4: Explainer cached here — never rebuilt per call
        self._explainer = None
        # Exposed for /api/research/model-performance — populated in
        # _load_model() from the pickle's metadata, not guessed via getattr.
        self.last_trained: Optional[str] = None
        self.validation_metrics: dict = {}
        self.rejected_reason: Optional[str] = None
        # Set by _load_model(); pre-seeded so status() is safe even if loading
        # bails before it runs.
        self._model_path: Path = Path(settings.model_path)
        self._load_model()

    def _load_model(self) -> None:
        """Load model and build SHAP explainer once."""
        model_path = Path(settings.model_path)
        # Remembered so status() reports the path this instance actually used,
        # rather than re-reading the setting later and possibly describing a
        # different file than the one that is loaded.
        self._model_path = model_path
        if not model_path.exists():
            logger.warning(
                "No trained model at %s — using heuristic scoring. "
                "Run ml/train_signal_scorer.py after backtesting.",
                model_path,
            )
            return

        # Unpickling is the one step here that can fail on things outside this
        # repo's control — a truncated file, a model saved under an
        # incompatible xgboost/sklearn, a half-written artifact copied onto the
        # server. Unguarded, that raises inside __init__ and takes down every
        # caller that constructs a SignalScorer. The heuristic fallback below
        # already exists and is correct, so a bad artifact should land there
        # rather than break scoring outright.
        try:
            with open(model_path, "rb") as f:
                saved = pickle.load(f)
        except Exception as exc:
            self.rejected_reason = f"artifact could not be read ({type(exc).__name__})"
            logger.error(
                "Failed to load model at %s (%s: %s) — falling back to heuristic "
                "scoring. The file is present but unusable; check that it was "
                "written completely and with compatible library versions.",
                model_path, type(exc).__name__, exc,
            )
            return

        if not isinstance(saved, dict) or saved.get("model") is None:
            logger.error(
                "Model at %s loaded but has no 'model' key (got %s) — falling "
                "back to heuristic scoring.",
                model_path, type(saved).__name__,
            )
            self.rejected_reason = "artifact has no model"
            return

        # Reported verbatim even when the artifact is rejected, so the reason is checkable.
        metrics = saved.get("metrics")
        self.validation_metrics = (
            {str(k): _json_safe(v) for k, v in metrics.items()} if isinstance(metrics, dict) else {})
        date_range = saved.get("date_range")
        cutoff = date_range.get("to") if isinstance(date_range, dict) else None
        self.last_trained = cutoff if isinstance(cutoff, str) else None

        try:
            reason = rejection_reason(saved)
        except Exception as exc:  # a malformed artifact is a rejected one, never a crash
            reason = f"artifact could not be checked ({type(exc).__name__})"
        if reason is None and not MODEL_PROMOTION_ENABLED:
            reason = "no reviewed promotion process exists yet; model loading is disabled"
        if reason is not None:
            self.rejected_reason = reason
            logger.error("Model at %s REJECTED: %s — using heuristic scoring.", model_path, reason)
            return

        self.model = saved["model"]
        self.model_version = saved.get("version", "v1")
        self.model_type = "regressor"
        self._ror_threshold = float(saved["ror_threshold"])

        # FIX #4: Build TreeExplainer at load time, not per-call
        try:
            import shap
            self._explainer = shap.TreeExplainer(self.model)
            logger.info(
                "Signal scorer loaded: %s (%s) | threshold=%.2f | SHAP explainer cached",
                self.model_version, self.model_type, self._ror_threshold,
            )
        except Exception as exc:
            logger.warning("SHAP explainer build failed: %s — scores will lack explanations", exc)

    def status(self) -> dict:
        """Report what is actually scoring signals right now.

        This exists because the alternative — a single startup log line — hid a
        real failure for months: a trained model sat outside the Docker build
        context, never reached the container, and production silently ran
        heuristic scoring while every dashboard implied otherwise.

        The validation metrics are reported verbatim, including bad ones. A
        model with a negative r2 predicts worse than the mean, and that has to
        be visible here rather than inferable only by unpickling the artifact
        by hand. `usable` is a judgement on those metrics, not a claim that the
        file loaded — a model can load perfectly and still have no skill.
        """
        metrics = self.validation_metrics or {}
        if self.model is not None:
            usable, why = True, "validation evidence passed the load gate"
        elif self.rejected_reason:
            usable, why = False, f"rejected at load: {self.rejected_reason}; heuristic scoring active"
        else:
            usable, why = False, "no model loaded — heuristic scoring active"

        return {
            "loaded": self.model is not None,
            "scoring_mode": "model" if self.model is not None else "heuristic",
            "version": self.model_version,
            "model_type": self.model_type,
            "path": str(self._model_path),
            "path_exists": self._model_path.exists(),
            "last_trained": self.last_trained,
            "validation_metrics": metrics,
            "usable": usable,
            "usable_reason": why,
        }

    def score(
        self,
        features: SignalFeatures,
        threshold: Optional[float] = None,
    ) -> ScoreResult:
        """
        Score a signal synchronously.
        Use score_async() in async contexts to avoid blocking the event loop.

        S3: For regressor models, threshold is minimum predicted RoR (default 0.12).
            For legacy classifier models, threshold is minimum probability (default 0.65).
        """
        # S3: Use RoR threshold for regressor, probability threshold for classifier
        if self.model_type == "regressor":
            effective_threshold = threshold or self._ror_threshold
        else:
            effective_threshold = threshold or settings.effective_signal_score_threshold

        model_type, model_version = self.model_type, self.model_version
        scored = self._model_score(features) if self.model is not None else None
        if scored is not None:
            raw_score, impacts = scored
            # W3: Check SHAP economic direction
            self._check_shap_directions(impacts)
        else:
            raw_score, impacts = self._heuristic_score(features)
            if self.model is not None:
                # The heuristic is a 0-1 score: it must never be compared with a return-on-risk
                # threshold, including one the caller passed for the model.
                effective_threshold = settings.effective_signal_score_threshold
                model_type, model_version = "classifier", "heuristic-fallback"

        # FIX #6: Uncertainty band check
        distance_from_threshold = raw_score - effective_threshold
        # bool(...) — effective_threshold can come from a numpy-typed model
        # metadata value; `float >= numpy.float64` yields numpy.bool_, which
        # (unlike numpy.float64) is NOT a subclass of Python's bool and
        # crashes FastAPI's jsonable_encoder wherever this ends up in a
        # response (confirmed in production: every GET /api/options/signals
        # 500'd once a numpy.bool_ landed in ScoreResult.approved/.uncertain
        # via explain()'s evidence dict).
        uncertain = bool(abs(distance_from_threshold) < UNCERTAINTY_BAND)

        # FIX #6: Reject if score is within the uncertainty band
        # A score of 0.67 (just above 0.65 threshold) is not a confident approval
        if uncertain and raw_score >= effective_threshold:
            approved = False
            rejection_reason = (
                f"Score {raw_score:.3f} is within uncertainty band "
                f"(threshold={effective_threshold:.2f} ± {UNCERTAINTY_BAND}). "
                f"Requires score ≥ {effective_threshold + UNCERTAINTY_BAND:.2f} "
                f"for confident approval."
            )
        else:
            approved = bool(raw_score >= effective_threshold)
            rejection_reason = (
                f"Score {raw_score:.3f} below threshold {effective_threshold:.2f}"
                if not approved else None
            )

        logger.info(
            "Signal score: %.3f (threshold=%.2f, uncertain=%s, approved=%s)",
            raw_score, effective_threshold, uncertain, approved,
        )

        return ScoreResult(
            score=round(raw_score, 4),
            approved=approved,
            threshold=effective_threshold,
            uncertain=uncertain,
            features=features,
            feature_impacts=impacts,
            model_version=model_version,
            model_type=model_type,
            rejection_reason=rejection_reason,
        )

    async def score_async(
        self,
        features: SignalFeatures,
        threshold: Optional[float] = None,
    ) -> ScoreResult:
        """
        FIX #4: Non-blocking async scoring.
        Runs inference in ThreadPoolExecutor so the asyncio event loop
        is never blocked during SHAP computation or XGBoost inference.
        """
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            _INFERENCE_EXECUTOR,
            self.score,
            features,
            threshold,
        )

    def _model_score(self, features: SignalFeatures) -> Optional[tuple[float, list[FeatureImpact]]]:
        """
        FIX #4: Uses cached self._explainer — not rebuilt per call.
        S3: Uses predict() for regressors, predict_proba() for classifiers.

        For regressors: returns predicted RoR (e.g. 0.18 = 18%).
        For classifiers: returns win probability (0.0 – 1.0).
        """
        try:
            X = features.to_array()

            # S3: Branch on model type
            if self.model_type == "regressor":
                # Regressor: predict returns RoR directly
                raw = float(self.model.predict(X)[0])
                if not math.isfinite(raw):
                    raise ValueError("non-finite prediction")  # clipping would turn inf into a valid RoR
                # Clip to reasonable range — RoR can't be below -1 or above 1
                score = float(np.clip(raw, -1.0, 1.0))
            else:
                # Legacy classifier: predict_proba returns win probability
                score = float(self.model.predict_proba(X)[0][1])
                if not math.isfinite(score):
                    raise ValueError("non-finite probability")
        except Exception as exc:
            logger.error("Model prediction failed, using the heuristic for this signal: %s", exc)
            return None

        # A failed explanation loses the explanation only, never the prediction.
        impacts: list[FeatureImpact] = []
        try:
            if self._explainer is not None:
                # FIX #4: Cached explainer — O(1) lookup, not O(n_trees) build
                raw_shap = self._explainer.shap_values(X)
                # Regressors return shape (n_samples, n_features),
                # classifiers may return (n_samples, n_features) or list thereof
                if isinstance(raw_shap, list):
                    shap_values = raw_shap[1][0]   # class 1 for classifiers
                else:
                    shap_values = raw_shap[0]      # regressors

                feat_names = FEATURE_NAMES
                n_feats = min(len(feat_names), len(shap_values))
                impacts = [
                    FeatureImpact(
                        feature_name=feat_names[i],
                        value=float(X[0][i]),
                        shap_value=float(shap_values[i]),
                        direction=(
                            "positive" if shap_values[i] > 0.005
                            else "negative" if shap_values[i] < -0.005
                            else "neutral"
                        ),
                    )
                    for i in range(n_feats)
                ]
                impacts.sort(key=lambda x: abs(x.shap_value), reverse=True)
        except Exception as exc:
            logger.warning("SHAP explanation failed: %s", exc)
            impacts = []
        return score, impacts

    def _heuristic_score(self, features: SignalFeatures) -> tuple[float, list[FeatureImpact]]:
        """
        Rule-based heuristic score used whenever no model is loaded — which,
        per /api/health/detail's `signal_model`, is the live configuration.

        This docstring previously claimed the heuristic applied "a higher
        effective threshold internally (0.72 instead of 0.65) to compensate for
        lack of probabilistic calibration." It does not, and never did: 0.72
        appears nowhere in this module. score() compares whatever this returns
        against settings.effective_signal_score_threshold — 0.65 normally, and
        0.35 under paper-visibility mode. The claim is removed rather than
        implemented because inventing a margin now would silently change live
        gating; if a wider margin is wanted it should be a deliberate,
        configured change. Recorded here because a safety claim that isn't true
        is worse than no claim at all.

        Returns an unweighted-sum quality score in 0..1 — note this is a
        different unit from the regressor's predicted return-on-risk, which is
        thresholded at 0.12. score() picks the matching threshold by model_type.
        """
        score = 0.0

        iv_score   = min(features.iv_rank / 100, 1.0)
        iv_rv_score = min(max(features.iv_minus_rv / 0.10, 0), 1.0)
        trend_score = 1.0 if features.spy_trend_direction > 0 else 0.3
        rsi_score   = max(1.0 - abs(features.spy_rsi_14 - 50) / 50, 0)
        dte_score   = 1.0 if 30 <= features.days_to_expiry <= 45 else 0.5
        cw_score    = min(features.credit_to_width_ratio / 0.33, 1.0)
        earn_score  = min(features.earnings_days_away / 30, 1.0)
        vix_score   = 1.0 if 15 <= features.vix_level <= 25 else 0.5

        weights = {
            "iv_rank": 0.20, "iv_minus_rv": 0.15, "spy_trend": 0.15,
            "rsi": 0.15, "dte": 0.10, "credit_ratio": 0.10,
            "earnings": 0.10, "vix": 0.05,
        }
        score = (
            iv_score   * weights["iv_rank"]
            + iv_rv_score * weights["iv_minus_rv"]
            + trend_score * weights["spy_trend"]
            + rsi_score   * weights["rsi"]
            + dte_score   * weights["dte"]
            + cw_score    * weights["credit_ratio"]
            + earn_score  * weights["earnings"]
            + vix_score   * weights["vix"]
        )

        impacts = [
            FeatureImpact("iv_rank", features.iv_rank,
                         iv_score * weights["iv_rank"], "positive"),
            FeatureImpact("iv_minus_rv", features.iv_minus_rv,
                         iv_rv_score * weights["iv_minus_rv"], "positive"),
            FeatureImpact("rsi", features.spy_rsi_14,
                         rsi_score * weights["rsi"], "neutral"),
            FeatureImpact("days_to_expiry", features.days_to_expiry,
                         dte_score * weights["dte"], "neutral"),
            FeatureImpact("credit_to_width_ratio", features.credit_to_width_ratio,
                         cw_score * weights["credit_ratio"], "positive"),
        ]
        return min(score, 1.0), sorted(impacts, key=lambda x: abs(x.shap_value), reverse=True)

    def _check_shap_directions(self, impacts: list[FeatureImpact]) -> None:
        """
        W3 FIX: Sanity-check that economically positive features have positive
        SHAP values for this signal.  A strong negative SHAP on iv_rank or
        iv_minus_rv when those values are high suggests the model learned
        something backwards — worth surfacing as a log warning.

        This is a per-inference check, not a per-training check.  It catches
        model drift (e.g. retrained model on bad data) before it silently
        affects live decisions.
        """
        EXPECTED_POSITIVE: set[str] = {
            "iv_rank", "iv_minus_rv", "credit_to_width_ratio",
            "earnings_days_away", "vix_level",
        }
        for impact in impacts:
            if impact.feature_name not in EXPECTED_POSITIVE:
                continue
            # Only flag when the feature value is actually elevated (top 40th pct)
            # AND SHAP is strongly negative — avoids noise from near-zero values
            value_is_high = {
                "iv_rank": impact.value > 40,
                "iv_minus_rv": impact.value > 0.02,
                "credit_to_width_ratio": impact.value > 0.25,
                "earnings_days_away": impact.value > 14,
                "vix_level": impact.value > 18,
            }.get(impact.feature_name, False)

            if value_is_high and impact.shap_value < -0.05:
                logger.warning(
                    "SHAP DIRECTION ANOMALY: %s=%.3f has SHAP=%.3f (expected positive). "
                    "May indicate model drift or label construction issue — "
                    "consider retraining.",
                    impact.feature_name, impact.value, impact.shap_value,
                )

    def explain(self, result: ScoreResult) -> dict:
        """Return a human-readable explanation of the score."""
        top_pos = [f for f in result.feature_impacts if f.direction == "positive"][:3]
        top_neg = [f for f in result.feature_impacts if f.direction == "negative"][:3]

        # S3: Tailor score label to model type
        if result.model_type == "regressor":
            score_label = f"Predicted RoR: {result.score*100:+.1f}%"
            threshold_label = f"Min RoR threshold: {result.threshold*100:.0f}%"
        else:
            score_label = f"Win probability: {result.score:.3f}"
            threshold_label = f"Min probability threshold: {result.threshold:.2f}"

        return {
            "score": result.score,
            "score_label": score_label,
            "approved": result.approved,
            "uncertain": result.uncertain,
            "threshold": result.threshold,
            "threshold_label": threshold_label,
            "decision": "APPROVE" if result.approved else "REJECT",
            "rejection_reason": result.rejection_reason,
            "top_positive_factors": [
                {"feature": f.feature_name, "value": f.value, "impact": f.shap_value}
                for f in top_pos
            ],
            "top_negative_factors": [
                {"feature": f.feature_name, "value": f.value, "impact": f.shap_value}
                for f in top_neg
            ],
            "model_version": result.model_version,
            "model_type": result.model_type,
        }
