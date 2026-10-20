"""Machine learning surrogate models for antenna performance prediction.

Uses scikit-learn regressors to predict antenna electromagnetic responses
(resonant frequency, S11, bandwidth) from geometry parameters and solver
settings, with strict held-out evaluation grouped by design configuration to
prevent data leakage.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import GroupShuffleSplit

from .datasets import FacultyDataset, SweepDesign

logger = logging.getLogger(__name__)

MINIMUM_DESIGNS_FOR_TRAINING = 5


@dataclass
class SurrogateEvaluationResult:
    """Quantitative performance evaluation of a surrogate model."""

    target_metric: str
    model_type: str
    provenance: str
    total_samples: int
    unique_configurations: int
    train_samples: int
    test_samples: int
    metrics: dict[str, float]  # mae, rmse, r2
    baseline_metrics: dict[str, float]  # dummy regressor mae, rmse, r2
    status: Literal["VALIDATED_METRICS", "INSUFFICIENT_DATA", "NO_HELD_OUT_TEST"]
    feature_names: list[str]
    limitations: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_metric": self.target_metric,
            "model_type": self.model_type,
            "provenance": self.provenance,
            "total_samples": self.total_samples,
            "unique_configurations": self.unique_configurations,
            "train_samples": self.train_samples,
            "test_samples": self.test_samples,
            "metrics": {k: round(v, 6) for k, v in self.metrics.items()},
            "baseline_metrics": {k: round(v, 6) for k, v in self.baseline_metrics.items()},
            "status": self.status,
            "feature_names": self.feature_names,
            "limitations": self.limitations,
        }


class AntennaSurrogate:
    """Surrogate model for predicting antenna RF metrics from parameters."""

    def __init__(
        self,
        target_metric: str = "resonance_ghz",
        model_type: Literal["random_forest", "gradient_boosting", "ridge"] = "random_forest",
        random_state: int = 42,
    ) -> None:
        self.target_metric = target_metric
        self.model_type = model_type
        self.random_state = random_state
        self.feature_names: list[str] = []
        self._model: Any = None
        self._fitted = False

        if model_type == "random_forest":
            self._model = RandomForestRegressor(n_estimators=50, random_state=random_state)
        elif model_type == "gradient_boosting":
            self._model = GradientBoostingRegressor(n_estimators=50, random_state=random_state)
        elif model_type == "ridge":
            self._model = Ridge(alpha=1.0)
        else:
            raise ValueError(f"Unsupported model_type: {model_type}")

    @staticmethod
    def extract_features_and_targets(
        designs: list[SweepDesign] | tuple[SweepDesign, ...] | list[dict[str, Any]],
        target_metric: str = "resonance_ghz",
        target_frequency_ghz: float | None = None,
    ) -> tuple[np.ndarray, np.ndarray, list[str], list[str]]:
        """Extract tabular feature matrix X, target vector y, feature names, and group IDs."""
        rows: list[dict[str, float]] = []
        targets: list[float] = []
        groups: list[str] = []

        for item in designs:
            if isinstance(item, SweepDesign):
                params = dict(item.parameters)
                group_id = item.sha256[:16]
                resonance = item.resonance
                if target_metric == "resonance_ghz":
                    target_val = resonance.frequency_ghz
                elif target_metric == "minimum_s11_db":
                    target_val = resonance.magnitude_db
                elif target_metric == "s11_at_target_db":
                    if target_frequency_ghz is None:
                        raise ValueError("target_frequency_ghz required for s11_at_target_db")
                    target_val = item.sample_near(target_frequency_ghz).magnitude_db
                else:
                    raise ValueError(f"Unknown target metric: {target_metric}")
            elif isinstance(item, dict):
                params = dict(item.get("parameters", {}))
                group_id = str(item.get("project_sha256") or item.get("id") or hash(frozenset(params.items())))
                res_dict = item.get("results") or item
                if target_metric in ("resonance_ghz", "f_res_ghz"):
                    target_val = float(res_dict.get("f_res_ghz") or res_dict.get("resonance_ghz", 0.0))
                elif target_metric in ("minimum_s11_db", "s11_db"):
                    target_val = float(res_dict.get("s11_db") or res_dict.get("minimum_s11_db", 0.0))
                elif target_metric in ("z_real", "zin_re"):
                    target_val = float(res_dict.get("z_real") or res_dict.get("zin_re", 50.0))
                elif target_metric in ("z_imag", "zin_im"):
                    target_val = float(res_dict.get("z_imag") or res_dict.get("zin_im", 0.0))
                else:
                    target_val = float(res_dict.get(target_metric, 0.0))
            else:
                continue

            rows.append(params)
            targets.append(target_val)
            groups.append(group_id)

        if not rows:
            raise ValueError("No valid designs provided for feature extraction")

        feature_names = sorted({k for r in rows for k in r})
        X = np.zeros((len(rows), len(feature_names)), dtype=np.float64)
        for i, row in enumerate(rows):
            for j, fname in enumerate(feature_names):
                X[i, j] = row.get(fname, 0.0)

        y = np.array(targets, dtype=np.float64)
        return X, y, feature_names, groups

    def fit(self, X: np.ndarray, y: np.ndarray, feature_names: list[str] | None = None) -> "AntennaSurrogate":
        """Fit the surrogate model to training data."""
        if feature_names is not None:
            self.feature_names = list(feature_names)
        self._model.fit(X, y)
        self._fitted = True
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        """Predict the RF target metric for given parameter features."""
        if not self._fitted:
            raise RuntimeError("Surrogate model must be fitted before predict()")
        return self._model.predict(X)

    def evaluate_held_out(
        self,
        designs: list[SweepDesign] | tuple[SweepDesign, ...] | list[dict[str, Any]],
        provenance: str = "SIMULATION_SWEEP",
        test_size: float = 0.25,
        target_frequency_ghz: float | None = None,
    ) -> SurrogateEvaluationResult:
        """Evaluate surrogate model using configuration-level held-out split.

        Splits strictly by design configuration group so nearly identical
        samples cannot leak into both training and test sets.
        """
        X, y, feature_names, groups = self.extract_features_and_targets(
            designs, self.target_metric, target_frequency_ghz
        )
        self.feature_names = feature_names
        unique_groups = len(set(groups))
        n_samples = len(y)

        limitations = [
            "Surrogate predictions are mathematical approximations and require solver or measurement verification.",
            "Predictions are valid only within the training parameter bounds.",
        ]

        if unique_groups < MINIMUM_DESIGNS_FOR_TRAINING:
            limitations.append(
                f"Dataset contains only {unique_groups} unique configurations (< {MINIMUM_DESIGNS_FOR_TRAINING}). "
                "Sample size is insufficient to claim statistically validated generalizability."
            )
            # Train and evaluate on available data with honest INSUFFICIENT_DATA status
            self.fit(X, y, feature_names)
            preds = self.predict(X)
            mae = float(mean_absolute_error(y, preds))
            rmse = float(math.sqrt(mean_squared_error(y, preds)))
            r2 = float(r2_score(y, preds)) if len(y) > 1 and np.var(y) > 1e-12 else 0.0

            dummy = DummyRegressor(strategy="mean")
            dummy.fit(X, y)
            d_preds = dummy.predict(X)
            d_mae = float(mean_absolute_error(y, d_preds))
            d_rmse = float(math.sqrt(mean_squared_error(y, d_preds)))
            d_r2 = float(r2_score(y, d_preds)) if len(y) > 1 and np.var(y) > 1e-12 else 0.0

            return SurrogateEvaluationResult(
                target_metric=self.target_metric,
                model_type=self.model_type,
                provenance=provenance,
                total_samples=n_samples,
                unique_configurations=unique_groups,
                train_samples=n_samples,
                test_samples=0,
                metrics={"mae": mae, "rmse": rmse, "r2": r2},
                baseline_metrics={"mae": d_mae, "rmse": d_rmse, "r2": d_r2},
                status="INSUFFICIENT_DATA",
                feature_names=feature_names,
                limitations=limitations,
            )

        # Held-out split grouped by design configuration
        gss = GroupShuffleSplit(n_splits=1, test_size=test_size, random_state=self.random_state)
        train_idx, test_idx = next(gss.split(X, y, groups=groups))

        X_train, X_test = X[train_idx], X[test_idx]
        y_train, y_test = y[train_idx], y[test_idx]

        self.fit(X_train, y_train, feature_names)
        y_pred = self.predict(X_test)

        mae = float(mean_absolute_error(y_test, y_pred))
        rmse = float(math.sqrt(mean_squared_error(y_test, y_pred)))
        r2 = float(r2_score(y_test, y_pred)) if len(y_test) > 1 and np.var(y_test) > 1e-12 else 0.0

        # Baseline: Dummy mean predictor
        dummy = DummyRegressor(strategy="mean")
        dummy.fit(X_train, y_train)
        y_base = dummy.predict(X_test)
        b_mae = float(mean_absolute_error(y_test, y_base))
        b_rmse = float(math.sqrt(mean_squared_error(y_test, y_base)))
        b_r2 = float(r2_score(y_test, y_base)) if len(y_test) > 1 and np.var(y_test) > 1e-12 else 0.0

        return SurrogateEvaluationResult(
            target_metric=self.target_metric,
            model_type=self.model_type,
            provenance=provenance,
            total_samples=n_samples,
            unique_configurations=unique_groups,
            train_samples=len(train_idx),
            test_samples=len(test_idx),
            metrics={"mae": mae, "rmse": rmse, "r2": r2},
            baseline_metrics={"mae": b_mae, "rmse": b_rmse, "r2": b_r2},
            status="VALIDATED_METRICS",
            feature_names=feature_names,
            limitations=limitations,
        )
