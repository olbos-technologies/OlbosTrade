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

import pickle
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.signal_scorer import FEATURE_NAMES, SignalScorer, rejection_reason
from ml.train_signal_scorer import save_model


class XGBRegressor:  # noqa: N801 — stands in for the real estimator
    """Picklable stand-in; a MagicMock cannot be pickled."""

    def predict(self, X):
        return [0.0]


def _scorer_with(saved, tmp_path: Path, *, corrupt: bool = False) -> SignalScorer:
    p = tmp_path / "model.pkl"
    if corrupt:
        p.write_bytes(b"this is not a pickle")
    else:
        p.write_bytes(pickle.dumps(saved))
    with patch("app.services.signal_scorer.settings") as s:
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


def _artifact(**changes):
    saved = {
        "model": _good_model(),
        "version": "v1-test",
        "model_type": "regressor",
        "feature_names": list(FEATURE_NAMES),
        "ror_threshold": 0.12,
        "metrics": {"r2": 0.31, "directional_accuracy": 0.62},
        "evaluation": {"verdict": "PASS", "n_oof": 400},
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
    "coin flip": {"metrics": {"r2": 0.02, "directional_accuracy": 0.51}},
    "zero r2": {"metrics": {"r2": 0.0, "directional_accuracy": 0.6}},
    "nan r2": {"metrics": {"r2": float("nan"), "directional_accuracy": 0.6}},
    "infinite r2": {"metrics": {"r2": float("inf"), "directional_accuracy": 0.6}},
    "boolean metric": {"metrics": {"r2": True, "directional_accuracy": 0.6}},
    "no metrics": {"metrics": None},
    "empty metrics": {"metrics": {}},
    "no evaluation": {"evaluation": None},
    "not proven": {"evaluation": {"verdict": "NOT_PROVEN", "n_oof": 400}},
    "too few evaluated trades": {"evaluation": {"verdict": "PASS", "n_oof": 149}},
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
               {"verdict": "PASS", "n_oof": 400})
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
