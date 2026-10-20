"""Tests for Prompt2CST optimization subsystem: schema, sensitivity, algorithms, staged optimizer, supervisor, cache, runner, history, pipeline."""

from __future__ import annotations

import json

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from prompt2cst.optimizer.algorithms import DifferentialEvolutionOptimizer, ParameterSweepOptimizer
from prompt2cst.optimizer.cache import SimulationResultCache
from prompt2cst.optimizer.history import OptimizationHistoryLogger
from prompt2cst.optimizer.parameter_meta import infer_parameter_roles
from prompt2cst.optimizer.pipeline import OptimizationPipeline, OptimizationPipelineConfig
from prompt2cst.optimizer.runner import MockCSTRunner
from prompt2cst.optimizer.schema import OptimizationGoalConfig, ParameterBound, compute_impedance_error, s11_from_impedance
from prompt2cst.optimizer.sensitivity import FiniteDifferenceSensitivity
from prompt2cst.optimizer.staged_optimizer import StagedOptimizer
from prompt2cst.optimizer.supervisor import OptimizationSupervisor


class TestOptimizer(unittest.TestCase):
    def test_impedance_error_computation(self):
        err = compute_impedance_error(zin_re=50.0, zin_im=0.0, target_re=50.0, target_im=0.0)
        self.assertEqual(err, 0.0)

        err_off = compute_impedance_error(zin_re=40.0, zin_im=10.0, target_re=50.0, target_im=0.0)
        self.assertGreater(err_off, 0.0)

    def test_s11_from_impedance_returns_real_value(self):
        self.assertEqual(s11_from_impedance(50.0, 0.0), -float("inf"))
        self.assertAlmostEqual(s11_from_impedance(75.0, 0.0), -13.9794, places=3)

    def test_parameter_roles(self):
        roles = infer_parameter_roles("pifa", ["patch_length_mm", "feed_offset_mm", "short_pin_width_mm"])
        self.assertEqual(roles["patch_length_mm"], "resonance")
        self.assertEqual(roles["feed_offset_mm"], "resistance_matching")

    def test_mock_cst_runner(self):
        runner = MockCSTRunner()
        res = runner.run_simulation({"patch_length_mm": 30.0, "patch_width_mm": 20.0})
        self.assertIsNotNone(res.get_value("s11_db"))
        self.assertIsNotNone(res.get_impedance())

    def test_mock_runner_is_reproducible_and_cache_context_isolated(self):
        params = {"patch_length_mm": 30.0, "patch_width_mm": 20.0}
        self.assertEqual(MockCSTRunner().run(params), MockCSTRunner().run(params))
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = SimulationResultCache(Path(tmpdir) / "cache.db")
            cache.put(params, {"s11": -12.0}, context="MOCK_SIMULATION")
            self.assertIsNone(cache.get(params, context="CST_SIMULATION|project.cst"))
            self.assertEqual(cache.get(params, context="MOCK_SIMULATION"), {"s11": -12.0})
            cache.close()

    def test_sensitivity_analysis(self):
        runner = MockCSTRunner()
        bounds = [
            ParameterBound("length_mm", 20.0, 40.0, 30.0),
            ParameterBound("width_mm", 10.0, 30.0, 20.0),
        ]
        sens = FiniteDifferenceSensitivity(runner, bounds)
        report = sens.analyze()
        self.assertIn("ranking", report)
        self.assertEqual(len(report["ranking"]), 2)

    def test_de_optimizer(self):
        runner = MockCSTRunner()
        goal = OptimizationGoalConfig()
        bounds = [
            ParameterBound("length_mm", 25.0, 35.0, 30.0),
            ParameterBound("width_mm", 15.0, 25.0, 20.0),
        ]
        optimizer = DifferentialEvolutionOptimizer(bounds, goal, runner, max_iterations=5)
        res = optimizer.optimize()
        self.assertIsNotNone(res.best_params)
        self.assertIsNotNone(res.best_cost)

    def test_de_fallback_respects_exact_candidate_budget(self):
        optimizer = DifferentialEvolutionOptimizer(
            population_size=10, seed=42, max_total_evaluations=7
        )
        with patch.dict(sys.modules, {"scipy": None, "scipy.optimize": None}):
            result = optimizer.optimize(
                cost_fn=lambda params: params["length_mm"] ** 2,
                param_bounds={"length_mm": (1.0, 5.0)},
                max_iterations=5,
            )
        self.assertEqual(result.evaluations, 7)
        self.assertEqual(len(result.history), 7)

    def test_de_scipy_respects_exact_candidate_budget(self):
        try:
            import scipy.optimize  # noqa: F401
        except ImportError:
            self.skipTest("SciPy is not installed")
        optimizer = DifferentialEvolutionOptimizer(
            population_size=10, seed=42, max_total_evaluations=25
        )
        result = optimizer.optimize(
            cost_fn=lambda params: params["length_mm"] ** 2 + params["width_mm"] ** 2,
            param_bounds={"length_mm": (1.0, 5.0), "width_mm": (1.0, 5.0)},
            max_iterations=5,
        )
        self.assertEqual(result.evaluations, 25)
        self.assertFalse(result.converged)

    def test_staged_optimizer(self):
        runner = MockCSTRunner()
        goal = OptimizationGoalConfig()
        bounds = [
            ParameterBound("length_mm", 25.0, 35.0, 30.0),
            ParameterBound("feed_offset_mm", 2.0, 8.0, 5.0),
        ]
        staged = StagedOptimizer("pifa", bounds, goal, runner, max_iterations_per_stage=3)
        res = staged.optimize()
        self.assertTrue(res["completed"])
        self.assertEqual(len(res["stages"]), 4)

    def test_optimization_supervisor(self):
        sup = OptimizationSupervisor()
        sim_res = MockCSTRunner().run_simulation({"length_mm": 30.0})
        goal = OptimizationGoalConfig()
        diagnosis = sup.diagnose(sim_res, goal)
        self.assertIn("failure_modes", diagnosis)
        self.assertIn("suggestions", diagnosis)

    def test_cache_and_history(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = SimulationResultCache(Path(tmpdir) / "cache.db")
            params = {"length": 30.0, "width": 20.0}
            self.assertIsNone(cache.get(params))
            cache.put(params, {"s11": -12.0})
            cached = cache.get(params)
            self.assertEqual(cached, {"s11": -12.0})
            cache.close()

            history = OptimizationHistoryLogger(Path(tmpdir) / "hist.json")
            history.log_iteration(1, "stage_a", params, {"s11": -12.0}, 0.05)
            self.assertEqual(len(history.records), 1)

    def test_optimization_pipeline(self):
        goal = OptimizationGoalConfig()
        bounds = [
            ParameterBound("length_mm", 25.0, 35.0, 30.0),
            ParameterBound("width_mm", 15.0, 25.0, 20.0),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = OptimizationPipelineConfig(
                project_name="TestPipeline",
                topology_name="pifa",
                goal=goal,
                bounds=bounds,
                output_dir=Path(tmpdir),
                max_iterations=5,
            )
            pipeline = OptimizationPipeline(cfg, runner=MockCSTRunner())
            try:
                res = pipeline.run()
            finally:
                pipeline.cache.close()
        self.assertEqual(res["status"], "completed")
        self.assertIn("best_parameters", res)
        # The configured budget is per stage. DE evaluates a population, so
        # candidate evaluations can exceed five while remaining bounded.
        self.assertLessEqual(res["optimization"]["total_evaluations"], 12 * cfg.max_iterations)

    def test_normalized_multi_objective_scales(self):
        from prompt2cst.optimizer.schema import compute_normalized_metric, ObjectiveMetric
        result = {
            "s11_db": -5.0,
            "f_res_ghz": 2.50,
            "z_real": 70.0,
            "z_imag": 15.0,
            "vswr": 3.5,
            "bandwidth_mhz": 80.0,
            "gain_dbi": 1.5,
            "efficiency_pct": 60.0,
        }
        # S11 deviation: -5 dB vs target -10 dB -> excess 5 dB / 10 = 0.5
        cost_s11 = compute_normalized_metric(ObjectiveMetric.S11_DB, result, target=-10.0)
        self.assertAlmostEqual(cost_s11, 0.5, places=3)

        # VSWR deviation: 3.5 vs target 2.0 -> excess 1.5 / 2.0 = 0.75
        cost_vswr = compute_normalized_metric(ObjectiveMetric.VSWR, result, target=2.0)
        self.assertAlmostEqual(cost_vswr, 0.75, places=3)

        # Impedance error: sqrt(20^2 + 15^2) = 25 Ohm -> 25 / 50 = 0.50
        cost_z = compute_normalized_metric(ObjectiveMetric.IMPEDANCE_ERROR, result, z0=50.0)
        self.assertAlmostEqual(cost_z, 0.50, places=3)

        # Frequency offset: 2.50 GHz vs 2.45 GHz -> 0.05 / 2.45 ~= 0.0204 (2.04% error)
        cost_f = compute_normalized_metric(ObjectiveMetric.RESONANCE_OFFSET_MHZ, result, center_ghz=2.45)
        self.assertAlmostEqual(cost_f, 0.05 / 2.45, places=3)

        # All costs are dimensionless and comparable in magnitude (0.01 to 1.0)
        for cost in (cost_s11, cost_vswr, cost_z, cost_f):
            self.assertGreaterEqual(cost, 0.0)
            self.assertLessEqual(cost, 2.0)

    def test_staged_regression_protection(self):
        pipeline = OptimizationPipeline(MockCSTRunner())
        pipeline.resonance_tolerance_ghz = 0.010

        # Stage B (impedance): candidate with resonance locked vs drifted
        locked_result = {"f_res_ghz": 2.455, "z_real": 65.0, "z_imag": 0.0}  # within 10 MHz
        drifted_result = {"f_res_ghz": 2.500, "z_real": 65.0, "z_imag": 0.0}  # 50 MHz off (40 MHz excess)

        cost_locked = pipeline._cost_for_stage("B_impedance", locked_result)
        cost_drifted = pipeline._cost_for_stage("B_impedance", drifted_result)
        self.assertGreater(cost_drifted, cost_locked)

        # Stage C (S11/bandwidth): candidate with degraded impedance
        good_imp = {"f_res_ghz": 2.45, "s11_db": -12.0, "bandwidth_mhz": 90.0, "z_real": 55.0, "z_imag": 0.0}
        bad_imp = {"f_res_ghz": 2.45, "s11_db": -12.0, "bandwidth_mhz": 90.0, "z_real": 95.0, "z_imag": 30.0}
        cost_good_imp = pipeline._cost_for_stage("C_s11_bandwidth", good_imp)
        cost_bad_imp = pipeline._cost_for_stage("C_s11_bandwidth", bad_imp)
        self.assertGreater(cost_bad_imp, cost_good_imp)

    def test_deterministic_infeasible_geometry_handling(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pipeline = OptimizationPipeline(MockCSTRunner(), output_dir=Path(tmpdir))
            try:
                # Negative length
                res_neg = pipeline._simulate({"patch_length_mm": -10.0, "patch_width_mm": 20.0})
                self.assertEqual(res_neg.get("source_label"), "INFEASIBLE_GEOMETRY")
                self.assertTrue(res_neg.get("infeasible"))
                self.assertGreaterEqual(pipeline._cost_function({"patch_length_mm": -10.0, "patch_width_mm": 20.0}), 10000.0)

                # Feed offset exceeds radiator length
                res_feed = pipeline._simulate({"radiator_length_mm": 25.0, "feed_offset_mm": 30.0})
                self.assertEqual(res_feed.get("source_label"), "INFEASIBLE_GEOMETRY")
                self.assertGreaterEqual(len(pipeline.infeasible_candidates), 2)
            finally:
                pipeline.cache.close()

    def test_solver_settings_in_cache_identity(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            runner1 = MockCSTRunner(topology="patch", seed=42)
            pipeline1 = OptimizationPipeline(runner1, output_dir=Path(tmpdir))
            try:
                params = {"patch_length_mm": 30.0, "patch_width_mm": 20.0}
                res1 = pipeline1._simulate(params)

                # Same parameters with different solver settings (seed / mesh) must miss cache
                runner2 = MockCSTRunner(topology="patch", seed=999)
                pipeline2 = OptimizationPipeline(runner2, output_dir=Path(tmpdir))
                try:
                    self.assertNotEqual(runner1.cache_identity(), runner2.cache_identity())
                    ctx1 = json.dumps({"runner": runner1.cache_identity()}, sort_keys=True)
                    ctx2 = json.dumps({"runner": runner2.cache_identity()}, sort_keys=True)
                    self.assertNotEqual(ctx1, ctx2)
                    self.assertIsNone(pipeline2.cache.get(params, context=ctx2))
                finally:
                    pipeline2.cache.close()
            finally:
                pipeline1.cache.close()

    def test_pipeline_budget_without_scipy(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = OptimizationPipelineConfig(
                project_name="NoSciPyBudget",
                topology_name="pifa",
                goal=OptimizationGoalConfig(),
                bounds=[
                    ParameterBound("length_mm", 25.0, 35.0, 30.0),
                    ParameterBound("width_mm", 15.0, 25.0, 20.0),
                ],
                output_dir=Path(tmpdir),
                max_iterations=5,
            )
            pipeline = OptimizationPipeline(cfg, runner=MockCSTRunner())
            try:
                with patch.dict(sys.modules, {"scipy": None, "scipy.optimize": None}):
                    result = pipeline.run()
            finally:
                pipeline.cache.close()
        self.assertLessEqual(result["optimization"]["total_evaluations"], 60)


if __name__ == "__main__":
    unittest.main()
