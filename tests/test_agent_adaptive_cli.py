from __future__ import annotations

import io
import json
import math
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from prompt2cst.agent_runtime import (
    EVALUATION_FILENAME,
    TRACE_FILENAME,
    AntennaAgentRuntime,
    DesignCandidateRecord,
    EvidenceKind,
    OptimizationConfig,
    VerificationStatus,
    evaluate_candidate_objective,
    load_task_checkpoint,
)
from prompt2cst.cli import main as cli_main


class _SequenceRunner:
    """Deterministic runner returning scripted simulation outcomes per call."""

    def __init__(self, responses: list[dict[str, float]], *, label_name: str = "OPENEMS_FDTD") -> None:
        self._responses = responses
        self._label = label_name
        self.calls: list[dict[str, float]] = []

    def label(self) -> str:
        return self._label

    def cache_identity(self) -> str:
        return f"seq|{self._label}"

    def run(
        self, parameters: dict[str, float], freq_min_ghz: float = 0.8, freq_max_ghz: float = 1.0
    ) -> dict[str, float]:
        idx = min(len(self.calls), len(self._responses) - 1)
        self.calls.append(dict(parameters))
        payload = dict(self._responses[idx])
        payload.setdefault("source_label", self._label)
        return payload


class AdaptiveOptimizationAndCLITests(unittest.TestCase):
    def test_1_continues_while_meaningful_improvements_occur(self) -> None:
        # Each iteration meaningfully improves resonance / S11 until satisfied at iter 3
        runner = _SequenceRunner([
            {"f_res_ghz": 0.72, "s11_db": -3.0, "z_real": 95.0, "z_imag": 35.0, "bandwidth_mhz": 10.0},
            {"f_res_ghz": 0.80, "s11_db": -6.0, "z_real": 72.0, "z_imag": 18.0, "bandwidth_mhz": 16.0},
            {"f_res_ghz": 0.868, "s11_db": -15.0, "z_real": 52.0, "z_imag": 2.0, "bandwidth_mhz": 24.0},
        ])
        with TemporaryDirectory() as tmpdir:
            rt = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = rt.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=40,
                max_simulations=6,
                max_iterations=6,
                patience=2,
                min_improvement=0.05,
            )
            tracker = state.optimization_tracker
            self.assertEqual(tracker.iterations_completed, 3)
            self.assertEqual(tracker.stop_classification, "requirements_satisfied")
            self.assertEqual(state.verification_status, VerificationStatus.VERIFIED_SIMULATION)
            self.assertTrue(tracker.history[1].meaningful_improvement)
            self.assertTrue(tracker.history[2].meaningful_improvement)

    def test_2_stops_after_patience_consecutive_insignificant_improvements(self) -> None:
        # Initial poor candidate, then 2 nearly identical insignificant improvements -> patience=2 stops
        runner = _SequenceRunner([
            {"f_res_ghz": 0.78, "s11_db": -5.00, "z_real": 80.0, "z_imag": 20.0, "bandwidth_mhz": 15.0},
            {"f_res_ghz": 0.78, "s11_db": -5.01, "z_real": 79.9, "z_imag": 20.0, "bandwidth_mhz": 15.0},
            {"f_res_ghz": 0.78, "s11_db": -5.02, "z_real": 79.8, "z_imag": 20.0, "bandwidth_mhz": 15.0},
        ])
        with TemporaryDirectory() as tmpdir:
            rt = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = rt.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=40,
                max_simulations=10,
                max_iterations=10,
                patience=2,
                min_improvement=0.05,
                max_strategy_switches=0,
            )
            tracker = state.optimization_tracker
            self.assertEqual(tracker.stop_classification, "converged_insignificant_improvement")
            self.assertEqual(tracker.consecutive_no_improvement, 2)
            self.assertEqual(tracker.iterations_completed, 3)
            self.assertLess(tracker.simulation_attempts, 10)
            self.assertEqual(state.final_report["stop_classification"], "converged_insignificant_improvement")

    def test_3_resets_patience_when_meaningful_improvement_occurs(self) -> None:
        # Iter 1: baseline; Iter 2: tiny stall (1/2); Iter 3: big meaningful improvement -> patience resets to 0!
        # Iter 4 & 5: tiny stalls (1/2, 2/2) -> stops after iter 5
        runner = _SequenceRunner([
            {"f_res_ghz": 0.75, "s11_db": -4.00, "z_real": 85.0, "z_imag": 25.0},
            {"f_res_ghz": 0.75, "s11_db": -4.01, "z_real": 84.9, "z_imag": 25.0},
            {"f_res_ghz": 0.84, "s11_db": -8.50, "z_real": 60.0, "z_imag": 8.0},
            {"f_res_ghz": 0.84, "s11_db": -8.51, "z_real": 59.9, "z_imag": 8.0},
            {"f_res_ghz": 0.84, "s11_db": -8.52, "z_real": 59.8, "z_imag": 8.0},
        ])
        with TemporaryDirectory() as tmpdir:
            rt = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = rt.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=50,
                max_simulations=10,
                max_iterations=10,
                patience=2,
                min_improvement=0.05,
                max_strategy_switches=0,
            )
            hist = state.optimization_tracker.history
            self.assertEqual(len(hist), 5)
            self.assertFalse(hist[1].meaningful_improvement)
            self.assertTrue(hist[2].meaningful_improvement)
            self.assertFalse(hist[3].meaningful_improvement)
            self.assertFalse(hist[4].meaningful_improvement)
            self.assertEqual(state.optimization_tracker.stop_classification, "converged_insignificant_improvement")

    def test_4_stops_at_hard_simulation_budget(self) -> None:
        # Keeps improving slightly every time, but max_simulations=2 halts strictly at 2
        runner = _SequenceRunner([
            {"f_res_ghz": 0.75, "s11_db": -4.0, "z_real": 85.0, "z_imag": 20.0},
            {"f_res_ghz": 0.80, "s11_db": -7.0, "z_real": 70.0, "z_imag": 10.0},
            {"f_res_ghz": 0.868, "s11_db": -16.0, "z_real": 50.0, "z_imag": 0.0},
        ])
        with TemporaryDirectory() as tmpdir:
            rt = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = rt.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=40,
                max_simulations=2,
                max_iterations=10,
                patience=5,
            )
            self.assertEqual(state.status, "stopped_budget")
            self.assertEqual(state.optimization_tracker.stop_classification, "budget_exhausted")
            self.assertEqual(state.optimization_tracker.simulation_attempts, 2)
            self.assertEqual(len(runner.calls), 2)

    def test_5_stops_when_max_iterations_reached(self) -> None:
        runner = _SequenceRunner([
            {"f_res_ghz": 0.74, "s11_db": -4.0, "z_real": 80.0, "z_imag": 20.0},
            {"f_res_ghz": 0.79, "s11_db": -6.5, "z_real": 70.0, "z_imag": 12.0},
            {"f_res_ghz": 0.83, "s11_db": -8.5, "z_real": 62.0, "z_imag": 6.0},
        ])
        with TemporaryDirectory() as tmpdir:
            rt = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = rt.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=40,
                max_simulations=10,
                max_iterations=2,
                patience=5,
            )
            self.assertEqual(state.status, "stopped_budget")
            self.assertEqual(state.optimization_tracker.stop_classification, "max_iterations_reached")
            self.assertEqual(state.optimization_tracker.iterations_completed, 2)

    def test_6_does_not_stop_early_when_requirements_unsatisfied_and_improving(self) -> None:
        # S11 is already -12 dB (< -10 dB), BUT gain requirement (3.0 dBi) is unsatisfied
        # and gain keeps improving -> must NOT stop on S11 alone!
        runner = _SequenceRunner([
            {"f_res_ghz": 0.868, "s11_db": -12.0, "z_real": 55.0, "z_imag": 0.0, "gain_dbi": 0.5},
            {"f_res_ghz": 0.868, "s11_db": -12.5, "z_real": 53.0, "z_imag": 0.0, "gain_dbi": 1.8},
            {"f_res_ghz": 0.868, "s11_db": -13.0, "z_real": 51.0, "z_imag": 0.0, "gain_dbi": 3.2},
        ])
        spec = {
            "candidate_topologies": ["pifa"],
            "requirements": {
                "frequency": {"center_hz": 868e6, "min_hz": 840e6, "max_hz": 895e6},
                "s11": {"target_db": -10.0},
                "gain_dbi": 3.0,
            },
        }
        with TemporaryDirectory() as tmpdir:
            rt = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = rt.run(
                "Design an 868 MHz PIFA with S11 < -10 dB",
                spec=spec,
                max_steps=40,
                max_simulations=6,
                max_iterations=6,
                patience=1,
                min_improvement=0.01,
            )
            self.assertEqual(state.optimization_tracker.stop_classification, "requirements_satisfied")
            self.assertGreaterEqual(state.optimization_tracker.iterations_completed, 2)

    def test_7_avoids_false_convergence_from_missing_metrics_and_invalid_geometry(self) -> None:
        req = {
            "center_frequency_hz": 868e6,
            "frequency_min_ghz": 0.84,
            "frequency_max_ghz": 0.895,
            "target_s11_db": -10.0,
            "target_impedance_ohm": 50.0,
            "target_gain_dbi": 2.0,
        }
        # Missing f_res_ghz and gain_dbi -> not satisfied, not feasible!
        missing_cand = DesignCandidateRecord(
            candidate_id="c_missing",
            iteration=1,
            topology="pifa",
            parameters={"radiator_length_mm": 40.0, "feed_offset_mm": 5.0},
            geometry_valid=True,
            simulation_metrics={"s11_db": -15.0},
        )
        ev_missing = evaluate_candidate_objective(missing_cand, req)
        self.assertFalse(ev_missing.feasible)
        self.assertFalse(ev_missing.all_requirements_satisfied)
        self.assertIn("f_res_ghz", ev_missing.missing_metrics)
        self.assertIn("gain_dbi", ev_missing.missing_metrics)

        # Invalid geometry must never rank better than valid geometry
        invalid_cand = DesignCandidateRecord(
            candidate_id="c_invalid",
            iteration=2,
            topology="pifa",
            parameters={"radiator_length_mm": -5.0, "feed_offset_mm": 5.0},
            geometry_valid=False,
            simulation_metrics={"f_res_ghz": 0.868, "s11_db": -30.0, "z_real": 50.0, "z_imag": 0.0, "gain_dbi": 5.0},
        )
        ev_invalid = evaluate_candidate_objective(invalid_cand, req)
        self.assertFalse(ev_invalid.feasible)
        self.assertGreater(ev_invalid.score, 1e8)

        # Improved S11 (-20 vs -13 dB) but degraded gain (-3 dBi vs +2.5 dBi) must score worse
        balanced = DesignCandidateRecord(
            candidate_id="c_balanced",
            iteration=3,
            topology="pifa",
            parameters={"radiator_length_mm": 40.0, "feed_offset_mm": 5.0},
            geometry_valid=True,
            simulation_metrics={"f_res_ghz": 0.868, "s11_db": -13.0, "z_real": 52.0, "z_imag": 1.0, "bandwidth_mhz": 25.0, "gain_dbi": 2.5},
        )
        collapsed_gain = DesignCandidateRecord(
            candidate_id="c_collapsed",
            iteration=4,
            topology="pifa",
            parameters={"radiator_length_mm": 40.0, "feed_offset_mm": 5.0},
            geometry_valid=True,
            simulation_metrics={"f_res_ghz": 0.868, "s11_db": -20.0, "z_real": 50.0, "z_imag": 0.0, "bandwidth_mhz": 5.0, "gain_dbi": -3.0},
        )
        self.assertLess(
            evaluate_candidate_objective(balanced, req).score,
            evaluate_candidate_objective(collapsed_gain, req).score,
        )

    def test_8_resume_optimization_from_checkpoint(self) -> None:
        runner = _SequenceRunner([
            {"f_res_ghz": 0.74, "s11_db": -4.0, "z_real": 85.0, "z_imag": 25.0},
            {"f_res_ghz": 0.80, "s11_db": -7.0, "z_real": 68.0, "z_imag": 12.0},
            {"f_res_ghz": 0.868, "s11_db": -16.0, "z_real": 51.0, "z_imag": 1.0},
        ])
        with TemporaryDirectory() as tmpdir:
            rt1 = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            partial = rt1.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=30,
                max_simulations=2,
                max_iterations=10,
                patience=3,
            )
            self.assertEqual(partial.status, "stopped_budget")
            self.assertEqual(partial.optimization_tracker.iterations_completed, 2)
            best_before = partial.optimization_tracker.best_score

            rt2 = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            resumed = rt2.resume(additional_steps=20, additional_simulations=3, additional_iterations=3)
            self.assertEqual(resumed.status, "completed")
            self.assertEqual(resumed.optimization_tracker.stop_classification, "requirements_satisfied")
            self.assertEqual(resumed.optimization_tracker.iterations_completed, 3)
            self.assertLess(resumed.optimization_tracker.best_score, best_before)

    def test_9_cli_task_creation_resume_and_mock_never_verified(self) -> None:
        with TemporaryDirectory() as tmpdir:
            work_auto = Path(tmpdir) / "auto_ws"
            # 1. Run CLI in auto mode (no real solver installed) -> must complete as ESTIMATED_ONLY
            out_auto = io.StringIO()
            with patch("prompt2cst.agent_runtime.tools.backend_status", return_value={"available": False}):
                with redirect_stdout(out_auto):
                    code = cli_main([
                        "agent",
                        "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                        "--output-dir", str(work_auto),
                        "--mode", "auto",
                        "--json",
                    ])
            self.assertEqual(code, 0)
            payload_auto = json.loads(out_auto.getvalue())
            self.assertEqual(payload_auto["stop_classification"], "solver_unavailable")
            self.assertFalse(payload_auto["independently_verified"])
            self.assertEqual(payload_auto["verification_status"], "ESTIMATED_ONLY")

            # 2. Run CLI in explicit mock mode with small budget -> budget_exhausted or completed, NEVER verified
            work_mock = Path(tmpdir) / "mock_ws"
            out_mock = io.StringIO()
            with redirect_stdout(out_mock):
                code_mock = cli_main([
                    "agent",
                    "Design a 2.45 GHz patch antenna with S11 below -10 dB",
                    "--output-dir", str(work_mock),
                    "--mode", "mock",
                    "--max-simulations", "1",
                    "--max-iterations", "5",
                    "--patience", "2",
                    "--min-improvement", "0.01",
                    "--json",
                ])
            self.assertEqual(code_mock, 0)
            payload_mock = json.loads(out_mock.getvalue())
            self.assertEqual(payload_mock["evidence_kind"], "mock_simulation")
            self.assertFalse(payload_mock["independently_verified"])
            self.assertNotEqual(payload_mock["verification_status"], "VERIFIED_SIMULATION")
            self.assertTrue((work_mock / "agent_checkpoint.json").is_file())
            self.assertTrue((work_mock / "final_report.md").is_file())

            # 3. Resume mock task from CLI with extra simulation budget
            out_resume = io.StringIO()
            with redirect_stdout(out_resume):
                code_res = cli_main([
                    "agent",
                    "--resume",
                    "--output-dir", str(work_mock),
                    "--add-simulations", "2",
                    "--add-steps", "15",
                    "--json",
                ])
            self.assertEqual(code_res, 0)
            payload_res = json.loads(out_resume.getvalue())
            self.assertGreaterEqual(payload_res["simulations_attempted"], payload_mock["simulations_attempted"])
            self.assertFalse(payload_res["independently_verified"])

    def test_10_trace_jsonl_evaluation_summary_and_checkpoint_validation(self) -> None:
        with TemporaryDirectory() as tmpdir:
            work = Path(tmpdir) / "trace_ws"
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli_main([
                    "demo",
                    "--output-dir", str(work),
                    "--json",
                ])
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["demo_mode"], "MOCK_SIMULATION")
            self.assertTrue(payload["resume_demonstrated"])
            self.assertEqual(payload["phase_a_checkpoint_pause"]["stop_classification"], "budget_exhausted")

            eval_path = work / EVALUATION_FILENAME
            trace_path = work / TRACE_FILENAME
            self.assertTrue(eval_path.is_file())
            self.assertTrue(trace_path.is_file())
            self.assertTrue((work / "agent_checkpoint.json").is_file())
            self.assertTrue((work / "final_report.md").is_file())

            eval_data = json.loads(eval_path.read_text(encoding="utf-8"))
            self.assertTrue(eval_data["task_completed"])
            self.assertEqual(eval_data["stop_classification"], "requirements_satisfied")
            self.assertEqual(eval_data["evidence_kind"], "mock_simulation")
            self.assertFalse(eval_data["independently_verified"])
            self.assertEqual(eval_data["verification_status"], "MOCK_SIMULATED_ONLY")

            lines = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertGreaterEqual(len(lines), 12)
            self.assertIn("budget_exhausted", [entry["stop_classification"] for entry in lines])
            self.assertEqual(lines[-1]["action_kind"], "stop")
            self.assertEqual(lines[-1]["stop_classification"], "requirements_satisfied")

            # Verify invalid checkpoint schema version raises clear ValueError
            ckpt = json.loads((work / "agent_checkpoint.json").read_text(encoding="utf-8"))
            ckpt["schema_version"] = "999.0"
            (work / "agent_checkpoint.json").write_text(json.dumps(ckpt), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "schema_version"):
                load_task_checkpoint(work)

    def test_11_demo_cli_human_output_prominently_labels_mock(self) -> None:
        with TemporaryDirectory() as tmpdir:
            work = Path(tmpdir) / "human_demo"
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli_main([
                    "demo",
                    "--output-dir", str(work),
                    "--no-resume",
                ])
            self.assertEqual(code, 0)
            rendered = out.getvalue()
            self.assertIn("MOCK SIMULATION MODE", rendered)
            self.assertIn("MOCK_SIMULATED_ONLY", rendered)
            self.assertIn("Compact Evaluation Summary", rendered)
            self.assertIn("mismatch", rendered)
            self.assertIn("diagnoses=[", rendered)

    def test_12_run_optimizer_respects_remaining_simulation_budget(self) -> None:
        with TemporaryDirectory() as tmpdir:
            rt = AntennaAgentRuntime(tmpdir, solver_mode="mock")
            state = rt.run(
                "Design a 2.45 GHz center-fed dipole antenna with S11 <= -10 dB",
                max_steps=40,
                max_simulations=5,
                max_iterations=8,
                patience=2,
                min_improvement=0.05,
                max_strategy_switches=1,
            )
            self.assertLessEqual(state.budget.simulation_attempts, state.budget.max_simulations + 1)
            self.assertLessEqual(state.budget.simulations_used, 6)
            self.assertFalse(state.optimization_tracker.stop_classification == "not_stopped")


if __name__ == "__main__":
    unittest.main()
