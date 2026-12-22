"""
Which scorer is actually running must be visible, and a bad artifact must not
take scoring down.

Background: a trained model sat in backend/ml/model_registry/ while the Docker
build context was ./backend with that path gitignored, so no model ever reached
the image. Production ran heuristic scoring for months and said so only in a
startup log line. Separately, the model that *would* have shipped records
r2=-0.173 and directional_accuracy=0.507 — it loads perfectly and has no skill,
which is the case `usable` exists to catch.

Run with: pytest tests/test_signal_model_status.py -v
"""

from __future__ import annotations

import asyncio
import json
import pickle
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from app.services import signal_scorer as scorer_module
from app.services.signal_scorer import (
    FEATURE_NAMES, SignalFeatures, SignalScorer, rejection_reason)
from ml import train_signal_scorer as trainer
from ml.evaluate_signal_scorer import COST_ROR_PER_TRADE, GATE_CUTOFF
from ml.train_signal_scorer import save_model, walk_forward_split


class XGBRegressor:  # noqa: N801 — stands in for the real estimator
    """Picklable stand-in; a MagicMock cannot be pickled."""

    def predict(self, X):
        return [0.0]


def _scorer_with(saved, tmp_path: Path, *, corrupt: bool = False, promoted: bool = True) -> SignalScorer:
    p = tmp_path / "model.pkl"
    if corrupt:
        p.write_bytes(b"this is not a pickle")
    else:
        p.write_bytes(pickle.dumps(saved))
    with patch("app.services.signal_scorer.settings") as s, \
            patch("app.services.signal_scorer.MODEL_PROMOTION_ENABLED", promoted):
        s.model_path = str(p)
        return SignalScorer()


def _good_model():
    # SHAP's TreeExplainer will reject this and _load_model's own try/except
    # logs and continues — the documented "scores will lack explanations" path.
    # No patching needed; that fallback is real behaviour worth exercising.
    return XGBRegressor()


# ── a bad artifact must fall back, not explode ───────────────────────────────

def test_corrupt_pickle_falls_back_to_heuristics(tmp_path):
    """Unguarded, this raised inside __init__ and took down every caller that
    constructed a scorer. The heuristic path already exists and is correct."""
    sc = _scorer_with(None, tmp_path, corrupt=True)

    assert sc.model is None
    assert sc.status()["scoring_mode"] == "heuristic"
    assert sc.status()["path_exists"] is True, (
        "the file is present — it is the contents that are unusable, and the "
        "status must not conflate the two"
    )


def test_pickle_without_a_model_key_falls_back(tmp_path):
    sc = _scorer_with({"version": "v9", "metrics": {}}, tmp_path)
    assert sc.model is None
    assert sc.status()["loaded"] is False


def test_missing_file_reports_heuristic_not_error(tmp_path):
    with patch("app.services.signal_scorer.settings") as s:
        s.model_path = str(tmp_path / "nope.pkl")
        sc = SignalScorer()
    st = sc.status()
    assert st["loaded"] is False and st["path_exists"] is False
    assert st["scoring_mode"] == "heuristic"


# ── loading is not the same as being any good: the load gate fails closed ────


GOOD_METRICS = {"r2": 0.31, "directional_accuracy": 0.62, "n_train": 400, "n_val": 100}
GOOD_EVALUATION = {"verdict": "PASS", "n_oof": 400, "gate_cutoff": GATE_CUTOFF,
                   "cost_ror_per_trade": COST_ROR_PER_TRADE, "feature_names": list(FEATURE_NAMES)}


def _metrics(**changes):
    return {"metrics": {**GOOD_METRICS, **changes}}


def _evaluation(**changes):
    return {"evaluation": {**GOOD_EVALUATION, **changes}}


def _artifact(**changes):
    saved = {
        "model": _good_model(),
        "version": "v1-test",
        "model_type": "regressor",
        "feature_names": list(FEATURE_NAMES),
        "ror_threshold": 0.12,
        "metrics": dict(GOOD_METRICS),
        "evaluation": dict(GOOD_EVALUATION),
        "date_range": {"to": date.today().isoformat(), "staleness_days": 90},
    }
    saved.update(changes)
    return saved


def test_a_model_with_full_evidence_is_loaded_and_scores(tmp_path):
    sc = _scorer_with(_artifact(), tmp_path)
    st = sc.status()
    assert st["usable"] is True and st["scoring_mode"] == "model"
    assert sc.model_type == "regressor"


class NanModel(XGBRegressor):
    def predict(self, X):
        return [float("nan")]


class TwoOutputs(XGBRegressor):
    def predict(self, X):
        return [0.1, 0.2]


class BrokenModel(XGBRegressor):
    def predict(self, X):
        raise ValueError("feature shape mismatch")


def _ago(days):
    return {"to": (date.today() - timedelta(days=days)).isoformat(), "staleness_days": 9999}


REJECTED = {
    "the real artifact's metrics": {"metrics": {"r2": -0.173, "directional_accuracy": 0.5068, "n_val": 442}},
    "coin flip": _metrics(directional_accuracy=0.51),
    "zero r2": _metrics(r2=0.0),
    "nan r2": _metrics(r2=float("nan")),
    "infinite r2": _metrics(r2=float("inf")),
    "boolean metric": _metrics(r2=True),
    "no validation count": _metrics(n_val=None),
    "tiny validation": _metrics(n_val=29),
    "tiny training": _metrics(n_train=59),
    "no metrics": {"metrics": None},
    "empty metrics": {"metrics": {}},
    "no evaluation": {"evaluation": None},
    "not proven": _evaluation(verdict="NOT_PROVEN"),
    "too few evaluated trades": _evaluation(n_oof=149),
    "evaluated at another cutoff": _evaluation(gate_cutoff=0.5),
    "evaluated without cost": _evaluation(cost_ror_per_trade=0.0),
    "evaluated on other features": _evaluation(feature_names=["iv_rank"]),
    "threshold the evaluator never tested": {"ror_threshold": 0.01},
    "stale, whatever the file claims": {"date_range": _ago(91)},
    "future cutoff": {"date_range": _ago(-1)},
    "no cutoff": {"date_range": {}},
    "unreadable cutoff": {"date_range": {"to": "last week"}},
    "legacy classifier": {"model_type": "classifier"},
    "no model type": {"model_type": None},
    "reordered features": {"feature_names": list(reversed(FEATURE_NAMES))},
    "no feature names": {"feature_names": None},
    "no threshold": {"ror_threshold": None},
    "silly threshold": {"ror_threshold": -5},
    "non-finite prediction": {"model": NanModel()},
    "wrong output shape": {"model": TwoOutputs()},
    "predict raises": {"model": BrokenModel()},
    "not a model": {"model": "xgboost"},
}


@pytest.mark.parametrize("case", sorted(REJECTED))
def test_artifact_without_evidence_is_rejected(case, tmp_path):
    sc = _scorer_with(_artifact(**REJECTED[case]), tmp_path)
    st = sc.status()
    assert sc.model is None, case
    assert st["loaded"] is False and st["usable"] is False and st["scoring_mode"] == "heuristic"
    assert st["usable_reason"].startswith("rejected at load")
    # Nothing from a rejected file leaks into scoring.
    assert sc.model_version == "untrained" and sc.model_type == "classifier"


def test_rejected_metrics_are_still_reported_verbatim(tmp_path):
    sc = _scorer_with(_artifact(metrics={"r2": -0.173, "directional_accuracy": 0.5068}), tmp_path)
    assert sc.status()["validation_metrics"]["r2"] == -0.173


def test_the_trainer_writes_a_file_the_gate_can_judge(tmp_path):
    """Keys drift silently otherwise: save with the real trainer, load with the real gate."""
    out = tmp_path / "model.pkl"
    metrics = {"r2": 0.2, "directional_accuracy": 0.6, "n_val": 100}
    save_model(_good_model(), list(FEATURE_NAMES), out, 0.12, date.today(), metrics, 400, 100,
               dict(GOOD_EVALUATION))
    assert rejection_reason(pickle.loads(out.read_bytes())) is None
    save_model(_good_model(), list(FEATURE_NAMES), out, 0.12, date.today(), metrics, 400, 100)
    assert "PASS" in rejection_reason(pickle.loads(out.read_bytes()))


def test_status_never_claims_usable_without_a_model(tmp_path):
    """Guard against the inverse error: an empty metrics dict must not fall
    through to 'acceptable bounds' when nothing is loaded."""
    with patch("app.services.signal_scorer.settings") as s:
        s.model_path = str(tmp_path / "absent.pkl")
        sc = SignalScorer()
    assert sc.status()["usable"] is False


# ── no promotion process yet ────────────────────────────────────────────────


def test_full_evidence_is_still_not_loaded_without_promotion(tmp_path):
    assert scorer_module.MODEL_PROMOTION_ENABLED is False
    assert scorer_module.EVALUATION_COST_ROR == COST_ROR_PER_TRADE
    sc = _scorer_with(_artifact(), tmp_path, promoted=False)
    assert sc.model is None and "promotion" in sc.status()["usable_reason"]


def test_status_stays_json_serialisable_and_names_a_corrupt_file(tmp_path):
    sc = _scorer_with(_artifact(**_metrics(r2=float("nan"), directional_accuracy=float("inf"))), tmp_path)
    json.dumps(sc.status(), allow_nan=False)
    assert "could not be read" in _scorer_with(None, tmp_path, corrupt=True).status()["usable_reason"]


# ── a model that fails at inference never lends the heuristic its units ──────


class FailsOnRealInput(XGBRegressor):
    result = None

    def predict(self, X):
        if not np.any(X):
            return [0.0]            # passes the load probe
        if self.result is None:
            raise ValueError("boom")
        return [self.result]


def _features():
    return SignalFeatures(**{name: 1 for name in FEATURE_NAMES})


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), float("-inf")])
def test_failed_inference_is_judged_as_a_heuristic(bad, tmp_path):
    model = FailsOnRealInput()
    model.result = bad
    sc = _scorer_with(_artifact(model=model), tmp_path)
    assert sc.model is not None
    # 0.30 clears a 0.12 return-on-risk threshold but not the heuristic's own threshold.
    with patch.object(SignalScorer, "_heuristic_score", return_value=(0.30, [])), \
            patch.object(scorer_module.settings.__class__, "effective_signal_score_threshold", 0.65):
        for caller_threshold in (None, 0.12):
            result = sc.score(_features(), threshold=caller_threshold)
            assert result.approved is False and result.threshold == 0.65
            assert (result.model_type, result.model_version) == ("classifier", "heuristic-fallback")


def test_a_failed_explanation_keeps_the_prediction(tmp_path):
    model = FailsOnRealInput()
    model.result = 0.4
    sc = _scorer_with(_artifact(model=model), tmp_path)

    class Explainer:
        def shap_values(self, X):
            raise RuntimeError("shap broke")

    sc._explainer = Explainer()
    result = sc.score(_features())
    assert result.score == 0.4 and result.model_type == "regressor" and result.approved is True


# ── the trainer: purged holdout, and never onto the live path ────────────────


def _frame(n=200):
    start = pd.Timestamp("2024-01-01")
    df = pd.DataFrame({name: np.arange(n, dtype=float) for name in FEATURE_NAMES})
    df["ror"] = 0.1
    df["entry_date"] = [start + pd.Timedelta(days=i // 4) for i in range(n)]
    df["exit_date"] = df["entry_date"] + pd.Timedelta(days=10)
    df["strategy"] = "bull_put_spread"
    return df


def test_holdout_shares_no_day_and_no_open_trade_with_training():
    train_df, val_df = walk_forward_split(_frame(), 0.2)
    first = val_df["entry_date"].min()
    assert train_df["entry_date"].max() < first
    assert train_df["exit_date"].max() < first - pd.Timedelta(days=4)
    assert val_df["entry_date"].dt.normalize().value_counts().min() == 4     # whole days only


class TrainedModel(XGBRegressor):
    feature_importances_ = [0.0] * len(FEATURE_NAMES)


def test_the_trainer_writes_a_candidate_and_leaves_the_live_path_alone(tmp_path):
    live = tmp_path / "signal_scorer_v1.pkl"
    report = {"verdict": "PASS", "n_oof": 400, "n_trades": 400}
    metrics = {"r2": 0.2, "directional_accuracy": 0.6, "mae": 0.1, "n_val": 40}

    async def trades(*args):
        return [object()] * 200

    with patch.object(trainer, "collect_trades", trades), \
            patch.object(trainer, "build_dataset", lambda t: _frame()), \
            patch.object(trainer, "train", lambda *a: TrainedModel()), \
            patch.object(trainer, "evaluate", lambda *a: dict(metrics)), \
            patch("ml.evaluate_signal_scorer.trades_to_frame", lambda t: _frame()), \
            patch("ml.evaluate_signal_scorer.evaluate", lambda df: report), \
            patch("app.core.config.settings.model_path", str(live)), \
            patch("sys.argv", ["train"]):
        asyncio.run(trainer.main())
    assert not live.exists()
    saved = pickle.loads((tmp_path / "candidates" / live.name).read_bytes())
    assert saved["evaluation"]["gate_cutoff"] == GATE_CUTOFF
    assert saved["date_range"]["train_to"] < saved["date_range"]["validation_from"]
