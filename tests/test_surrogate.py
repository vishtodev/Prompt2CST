from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import numpy as np

from prompt2cst.datasets import FacultyDataset
from prompt2cst.surrogate import AntennaSurrogate, MINIMUM_DESIGNS_FOR_TRAINING


def _make_sweep_txt(params: dict[str, float], f_res: float, min_s11: float) -> str:
    param_str = "; ".join(f"{k}={v}" for k, v in sorted(params.items()))
    rows = [
        f"{f_res - 0.2:.3f}\t-3.0",
        f"{f_res - 0.1:.3f}\t-6.0",
        f"{f_res:.3f}\t{min_s11:.2f}",
        f"{f_res + 0.1:.3f}\t-6.0",
        f"{f_res + 0.2:.3f}\t-3.0",
    ]
    return "\n".join([f"#Parameters = {{{param_str}}}", '#"Frequency / GHz"\t"S1,1 [Magnitude / dB]"', "#---", *rows])


class SurrogateModelTests(unittest.TestCase):
    def test_insufficient_data_reports_limitation_honestly(self):
        # Only 2 designs -> insufficient
        with TemporaryDirectory() as tmpdir:
            archive_path = Path(tmpdir) / "tiny.zip"
            with ZipFile(archive_path, "w") as zf:
                zf.writestr("d1.txt", _make_sweep_txt({"length": 25.0, "width": 15.0}, 2.50, -15.0))
                zf.writestr("d2.txt", _make_sweep_txt({"length": 30.0, "width": 15.0}, 2.40, -18.0))

            dataset = FacultyDataset.load(archive_path)
            surrogate = AntennaSurrogate(target_metric="resonance_ghz")
            result = surrogate.evaluate_held_out(dataset.designs, provenance="FACULTY_DATASET")

            self.assertEqual(result.status, "INSUFFICIENT_DATA")
            self.assertEqual(result.unique_configurations, 2)
            self.assertIn("insufficient", " ".join(result.limitations).lower())
            self.assertIn("mae", result.metrics)
            self.assertIn("rmse", result.metrics)
            self.assertIn("r2", result.metrics)

    def test_held_out_evaluation_with_sufficient_data(self):
        # Generate 12 distinct parameterized configurations
        with TemporaryDirectory() as tmpdir:
            archive_path = Path(tmpdir) / "grid.zip"
            with ZipFile(archive_path, "w") as zf:
                for idx, length in enumerate(np.linspace(20.0, 35.0, 12)):
                    # Theoretical physical quarter-wave resonance scaling
                    f_res = 300.0 / (4.0 * length)
                    s11 = -10.0 - (idx % 5)
                    zf.writestr(
                        f"design_{idx:03d}.txt",
                        _make_sweep_txt({"length": length, "width": 20.0}, f_res, s11),
                    )

            dataset = FacultyDataset.load(archive_path)
            surrogate = AntennaSurrogate(target_metric="resonance_ghz", model_type="random_forest", random_state=42)
            result = surrogate.evaluate_held_out(dataset.designs, provenance="PARAMETERIZED_SWEEPS", test_size=0.25)

            self.assertEqual(result.status, "VALIDATED_METRICS")
            self.assertEqual(result.total_samples, 12)
            self.assertGreater(result.train_samples, 0)
            self.assertGreater(result.test_samples, 0)
            self.assertEqual(result.train_samples + result.test_samples, 12)

            # Check that surrogate model performs better than dummy baseline
            self.assertLess(result.metrics["mae"], result.baseline_metrics["mae"])
            self.assertLess(result.metrics["rmse"], result.baseline_metrics["rmse"])
            self.assertGreater(result.metrics["r2"], 0.70)
            self.assertIn("length", result.feature_names)

    def test_surrogate_model_types(self):
        designs = [
            {"parameters": {"length_mm": 20.0 + i, "width_mm": 10.0}, "results": {"f_res_ghz": 2.6 - 0.05 * i}}
            for i in range(8)
        ]
        for mtype in ("random_forest", "gradient_boosting", "ridge"):
            surrogate = AntennaSurrogate(target_metric="f_res_ghz", model_type=mtype, random_state=42)
            res = surrogate.evaluate_held_out(designs, provenance="MOCK_TEST")
            self.assertEqual(res.status, "VALIDATED_METRICS")
            self.assertIn("mae", res.metrics)
            self.assertIn("rmse", res.metrics)

    def test_predict_requires_fit(self):
        surrogate = AntennaSurrogate()
        with self.assertRaisesRegex(RuntimeError, "must be fitted"):
            surrogate.predict(np.array([[25.0, 15.0]]))


if __name__ == "__main__":
    unittest.main()
