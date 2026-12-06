from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from prompt2cst.agent_runtime import (
    AntennaAgentRuntime,
    AntennaTaskState,
    CapabilityStatus,
    DesignCandidateRecord,
    DeterministicEngineeringPolicy,
    EvidenceKind,
    ToolContext,
    ToolRegistry,
    VerificationStatus,
    build_default_registry,
    load_task_checkpoint,
    verify_candidate,
)
from prompt2cst.surrogate import AntennaSurrogate


class _ScriptedRunner:
    """Deterministic test runner simulating physical EM response to geometry changes."""

    def __init__(self, *, label_name: str = "OPENEMS_FDTD", fail_first: bool = False) -> None:
        self._label = label_name
        self.fail_first = fail_first
        self.calls: list[dict[str, float]] = []

    def label(self) -> str:
        return self._label

    def cache_identity(self) -> str:
        return f"scripted|{self._label}"

    def run(
        self, parameters: dict[str, float], freq_min_ghz: float = 0.8, freq_max_ghz: float = 1.0
    ) -> dict[str, float]:
        self.calls.append(dict(parameters))
        if self.fail_first and len(self.calls) == 1:
            raise RuntimeError("Transient solver crash")

        # Physical quarter-wave style scaling for PIFA length scale & feed fraction
        scale = float(parameters.get("pifa_length_scale", 1.0))
        feed_frac = float(parameters.get("pifa_feed_fraction", 0.22))
        f_res = 0.868 / max(0.5, scale)
        # Good match near feed_frac=0.12
        z_real = 50.0 + (feed_frac - 0.12) * 350.0
        z_imag = (f_res - 0.868) * 120.0
        gamma = abs(complex(z_real - 50.0, z_imag) / complex(z_real + 50.0, z_imag))
        import math

        s11_db = 20.0 * math.log10(max(gamma, 1e-6))
        return {
            "f_res_ghz": round(f_res, 4),
            "z_real": round(z_real, 2),
            "z_imag": round(z_imag, 2),
            "s11_db": round(s11_db, 2),
            "bandwidth_mhz": 25.0,
            "source_label": self._label,
        }


class AntennaAgentRuntimeTests(unittest.TestCase):
    def test_1_task_creation_and_capability_representation(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runtime = AntennaAgentRuntime(tmpdir, solver_mode="auto")
            state = runtime.create_task(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=15,
                max_simulations=5,
            )
            self.assertEqual(state.status, "created")
            self.assertEqual(state.budget.remaining_steps, 15)
            self.assertEqual(state.budget.remaining_simulations, 5)
            self.assertIn("openems", state.capabilities)
            self.assertIn("cst", state.capabilities)
            self.assertTrue(state.capabilities["planning_and_analytics"].tool_implemented)
            self.assertTrue((Path(tmpdir) / "agent_checkpoint.json").is_file())

    def test_2_and_3_tool_selection_validation_and_state_updates(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runtime = AntennaAgentRuntime(tmpdir, solver_mode="none")
            state = runtime.create_task("Design an 868 MHz PIFA antenna with S11 < -10 dB")

            # Invalid input validation on registry
            bad_res = runtime.registry.invoke(
                "parse_requirements", {"prompt": ""}, runtime._context(state)
            )
            self.assertEqual(bad_res.status, "error")
            self.assertIn("Invalid inputs", bad_res.error or "")

            # Step 1 -> parse_requirements
            state = runtime.step(state)
            self.assertEqual(state.tool_history[-1].tool_name, "parse_requirements")
            self.assertEqual(state.tool_history[-1].status, "success")
            self.assertEqual(state.requirements["center_frequency_hz"], 868_000_000.0)

            # Step 2 -> validate_spec
            state = runtime.step(state)
            self.assertEqual(state.tool_history[-1].tool_name, "validate_spec")
            self.assertTrue(state.requirements_valid)

            # Step 3 -> analytical_calculations
            state = runtime.step(state)
            self.assertEqual(state.tool_history[-1].tool_name, "analytical_calculations")
            self.assertEqual(state.selected_topology, "pifa")

            # Step 4 -> generate_geometry
            state = runtime.step(state)
            self.assertEqual(state.tool_history[-1].tool_name, "generate_geometry")
            self.assertIsNotNone(state.current_candidate)
            self.assertEqual(state.current_candidate.topology, "pifa")

    def test_4_different_observations_lead_to_different_actions(self) -> None:
        policy = DeterministicEngineeringPolicy(resonance_tolerance_ghz=0.015)
        tools = build_default_registry().list_tools()

        def base_state(params: dict[str, float], sim: dict | None = None, analysis: dict | None = None, valid: bool | None = True) -> AntennaTaskState:
            cand = DesignCandidateRecord(
                candidate_id="cand_001",
                iteration=1,
                topology="pifa",
                parameters=params,
                geometry_valid=valid,
                geometry_errors=[] if valid else ["feed_offset_mm outside bounds"],
                simulation_metrics=sim or {},
                analysis=analysis or {},
            )
            return AntennaTaskState(
                original_request="868 MHz PIFA",
                requirements={
                    "center_frequency_hz": 868e6,
                    "frequency_min_ghz": 0.80,
                    "frequency_max_ghz": 0.94,
                    "target_s11_db": -10.0,
                    "target_impedance_ohm": 50.0,
                },
                requirements_valid=True,
                analytical_estimates={"selected_topology": "pifa", "initial_parameters": params},
                selected_topology="pifa",
                current_candidate=cand,
                capabilities={
                    "openems": CapabilityStatus(
                        name="openems",
                        tool_implemented=True,
                        tool_configured=True,
                        solver_executable_available=True,
                    )
                },
            )

        # Case A: invalid geometry -> repair before simulation
        s_invalid = base_state({"radiator_length_mm": 30.0, "feed_offset_mm": 35.0}, valid=False)
        a_invalid = policy.decide_next_action(s_invalid, tools)
        self.assertEqual(a_invalid.tool_name, "inspect_or_modify_geometry")
        self.assertLess(a_invalid.tool_inputs["parameter_updates"]["feed_offset_mm"], 30.0)

        # Case B: resonance BELOW target (0.75 GHz vs 0.868 GHz) -> decrease length scale
        s_low = base_state(
            {"pifa_length_scale": 1.20, "pifa_feed_fraction": 0.12},
            sim={"f_res_ghz": 0.750, "s11_db": -5.0, "z_real": 55.0, "z_imag": -20.0},
            analysis={
                "s11": {"f_res_ghz": 0.750, "resonance_error_mhz": 118.0, "s11_db": -5.0, "target_met": False},
                "impedance": {"z_real_ohm": 55.0, "impedance_error_ohm": 20.6},
            },
        )
        a_low = policy.decide_next_action(s_low, tools)
        self.assertEqual(a_low.tool_name, "inspect_or_modify_geometry")
        self.assertLess(a_low.tool_inputs["parameter_updates"]["pifa_length_scale"], 1.20)

        # Case C: resonance ABOVE target (1.05 GHz vs 0.868 GHz) -> increase length scale
        s_high = base_state(
            {"pifa_length_scale": 0.85, "pifa_feed_fraction": 0.12},
            sim={"f_res_ghz": 1.050, "s11_db": -5.0, "z_real": 55.0, "z_imag": 20.0},
            analysis={
                "s11": {"f_res_ghz": 1.050, "resonance_error_mhz": 182.0, "s11_db": -5.0, "target_met": False},
                "impedance": {"z_real_ohm": 55.0, "impedance_error_ohm": 20.6},
            },
        )
        a_high = policy.decide_next_action(s_high, tools)
        self.assertEqual(a_high.tool_name, "inspect_or_modify_geometry")
        self.assertGreater(a_high.tool_inputs["parameter_updates"]["pifa_length_scale"], 0.85)

        # Case D: resonance on target, poor resistive matching (z_real=95 vs 50) -> adjust feed fraction
        s_match = base_state(
            {"pifa_length_scale": 1.00, "pifa_feed_fraction": 0.25},
            sim={"f_res_ghz": 0.868, "s11_db": -6.0, "z_real": 95.0, "z_imag": 0.0},
            analysis={
                "s11": {"f_res_ghz": 0.868, "resonance_error_mhz": 0.0, "s11_db": -6.0, "target_met": False},
                "impedance": {"z_real_ohm": 95.0, "impedance_error_ohm": 45.0},
            },
        )
        a_match = policy.decide_next_action(s_match, tools)
        self.assertEqual(a_match.tool_name, "inspect_or_modify_geometry")
        self.assertIn("pifa_feed_fraction", a_match.tool_inputs["parameter_updates"])
        self.assertLess(a_match.tool_inputs["parameter_updates"]["pifa_feed_fraction"], 0.25)

    def test_5_tool_failure_handled_without_corrupting_state_and_recovers(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runner = _ScriptedRunner(label_name="OPENEMS_FDTD", fail_first=True)
            runtime = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            final = runtime.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=25,
                max_simulations=6,
            )
            errors = [r for r in final.tool_history if r.status == "error"]
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0].tool_name, "run_em_simulation")
            self.assertIn("Transient solver crash", errors[0].error or "")
            # Recovered on retry and finished verification
            self.assertEqual(final.status, "completed")
            self.assertEqual(final.verification_status, VerificationStatus.VERIFIED_SIMULATION)
            self.assertGreaterEqual(len(final.simulation_results), 1)

    def test_6_save_and_resume_preserves_candidates_and_simulations(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runner = _ScriptedRunner(label_name="OPENEMS_FDTD")
            runtime1 = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            # Exhaust step budget mid-run
            partial = runtime1.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=6,
                max_simulations=5,
            )
            self.assertEqual(partial.status, "stopped_budget")
            saved_steps = partial.budget.steps_used
            saved_sims = len(partial.simulation_results)
            saved_cands = len(partial.candidate_history)

            loaded = load_task_checkpoint(tmpdir)
            self.assertEqual(loaded.task_id, partial.task_id)
            self.assertEqual(loaded.budget.steps_used, saved_steps)

            # Resume with additional budget
            runtime2 = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            resumed = runtime2.resume(additional_steps=15, additional_simulations=5)
            self.assertEqual(resumed.status, "completed")
            self.assertGreater(resumed.budget.steps_used, saved_steps)
            self.assertGreaterEqual(len(resumed.candidate_history), saved_cands)
            self.assertGreaterEqual(len(resumed.simulation_results), saved_sims)
            self.assertEqual(resumed.verification_status, VerificationStatus.VERIFIED_SIMULATION)

    def test_7_stops_on_satisfaction_or_budget_exhaustion(self) -> None:
        with TemporaryDirectory() as tmpdir:
            # Closed-loop satisfaction stops without wasting entire budget
            runner = _ScriptedRunner(label_name="OPENEMS_FDTD")
            runtime = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            done = runtime.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=30,
                max_simulations=15,
            )
            self.assertEqual(done.status, "completed")
            self.assertEqual(done.verification_status, VerificationStatus.VERIFIED_SIMULATION)
            self.assertLess(done.budget.simulations_used, 15)
            self.assertTrue((Path(tmpdir) / "final_report.md").is_file())

    def test_8_verification_distinguishes_simulated_mock_and_estimated(self) -> None:
        with TemporaryDirectory() as tmpdir:
            # A. No solver available -> ESTIMATED_ONLY, never VERIFIED
            with patch("prompt2cst.agent_runtime.tools.backend_status", return_value={"available": False}):
                rt_none = AntennaAgentRuntime(Path(tmpdir) / "none_run", solver_mode="auto")
                s_none = rt_none.run("Design an 868 MHz PIFA antenna with S11 < -10 dB")
                self.assertEqual(s_none.verification_status, VerificationStatus.ESTIMATED_ONLY)
                self.assertFalse(s_none.verification_report.simulated_verified)
                self.assertEqual(len(s_none.simulation_results), 0)

            # B. Explicit mock mode -> MOCK_SIMULATED_ONLY, never VERIFIED_SIMULATION
            rt_mock = AntennaAgentRuntime(Path(tmpdir) / "mock_run", solver_mode="mock")
            s_mock = rt_mock.run(
                "Design a 2.45 GHz patch antenna with S11 < -10 dB",
                max_steps=20,
                max_simulations=5,
            )
            self.assertNotEqual(s_mock.verification_status, VerificationStatus.VERIFIED_SIMULATION)
            self.assertEqual(s_mock.verification_status, VerificationStatus.MOCK_SIMULATED_ONLY)
            self.assertFalse(s_mock.verification_report.simulated_verified)

            # C. Real EM result that fails S11 -> REJECTED
            bad_state = AntennaTaskState(
                original_request="868 MHz PIFA",
                requirements={
                    "center_frequency_hz": 868e6,
                    "frequency_min_ghz": 0.80,
                    "frequency_max_ghz": 0.94,
                    "target_s11_db": -10.0,
                    "target_impedance_ohm": 50.0,
                },
                current_candidate=DesignCandidateRecord(
                    candidate_id="cand_bad",
                    iteration=1,
                    topology="pifa",
                    parameters={"radiator_length_mm": 50.0, "feed_offset_mm": 5.0},
                    geometry_valid=True,
                    evidence_kind=EvidenceKind.OPENEMS_FDTD,
                    simulation_metrics={"f_res_ghz": 0.868, "s11_db": -4.0, "z_real": 120.0, "z_imag": 10.0},
                ),
            )
            rep = verify_candidate(bad_state)
            self.assertEqual(rep.status, VerificationStatus.REJECTED)
            self.assertFalse(rep.passed)
            self.assertFalse(rep.simulated_verified)

    def test_9_surrogate_integration_and_uncertainty_requests_simulation(self) -> None:
        # Train a small surrogate on synthetic sweep dicts (not labeled real EM)
        designs = [
            {
                "parameters": {"pifa_length_scale": 0.8 + 0.1 * i, "pifa_feed_fraction": 0.15},
                "results": {"f_res_ghz": 0.868 / (0.8 + 0.1 * i)},
            }
            for i in range(6)
        ]
        surrogate = AntennaSurrogate(target_metric="f_res_ghz", model_type="ridge")
        X, y, fnames, _ = surrogate.extract_features_and_targets(designs, "f_res_ghz")
        surrogate.fit(X, y, fnames)

        with TemporaryDirectory() as tmpdir:
            runner = _ScriptedRunner(label_name="OPENEMS_FDTD")
            runtime = AntennaAgentRuntime(tmpdir, surrogate=surrogate, custom_runner=runner)
            state = runtime.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=25,
                max_simulations=5,
            )
            tool_names = [r.tool_name for r in state.tool_history]
            self.assertIn("predict_surrogate", tool_names)
            self.assertIn("run_em_simulation", tool_names)
            self.assertEqual(state.verification_status, VerificationStatus.VERIFIED_SIMULATION)

    def test_10_end_to_end_closed_loop_off_resonance_revision_and_tools(self) -> None:
        """End-to-end run where initial candidate is off-resonance and runtime revises geometry."""

        class _OffResonanceRunner(_ScriptedRunner):
            def run(
                self, parameters: dict[str, float], freq_min_ghz: float = 0.8, freq_max_ghz: float = 1.0
            ) -> dict[str, float]:
                # Shift physical resonance slightly so initial scale=1.0 is off-resonance (~0.74 GHz)
                scale = float(parameters.get("pifa_length_scale", 1.0))
                shifted = dict(parameters)
                shifted["pifa_length_scale"] = scale * 1.18
                res = super().run(shifted, freq_min_ghz, freq_max_ghz)
                res["gain_dbi"] = 1.9
                res["efficiency_pct"] = 92.0
                return res

        with TemporaryDirectory() as tmpdir:
            runner = _OffResonanceRunner(label_name="OPENEMS_FDTD")
            runtime = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = runtime.run(
                "Design an 868 MHz PIFA antenna with S11 below -10 dB",
                max_steps=30,
                max_simulations=8,
            )
            tool_names = [r.tool_name for r in state.tool_history]
            self.assertIn("inspect_or_modify_geometry", tool_names)
            self.assertGreaterEqual(len(state.candidate_history), 2)
            self.assertGreaterEqual(len(state.simulation_results), 2)
            self.assertEqual(state.verification_status, VerificationStatus.VERIFIED_SIMULATION)

            # Verify candidate comparison and gain/efficiency tools work cleanly on updated state
            ctx = runtime._context(state)
            cmp_res = runtime.registry.invoke(
                "compare_candidates",
                {"center_frequency_hz": 868e6, "target_s11_db": -10.0, "target_impedance_ohm": 50.0},
                ctx,
            )
            self.assertEqual(cmp_res.status, "success")
            self.assertGreaterEqual(cmp_res.output["candidate_count"], 2)

            ge_res = runtime.registry.invoke(
                "analyze_gain_efficiency",
                {"simulation_metrics": state.current_candidate.simulation_metrics},
                ctx,
            )
            self.assertEqual(ge_res.status, "success")
            self.assertTrue(ge_res.output["available"])
            self.assertEqual(ge_res.output["gain_dbi"], 1.9)

    def test_11_end_to_end_invalid_geometry_repair_before_simulation(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runner = _ScriptedRunner(label_name="OPENEMS_FDTD")
            runtime = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = AntennaTaskState(
                original_request="868 MHz PIFA",
                requirements={
                    "center_frequency_hz": 868e6,
                    "frequency_min_ghz": 0.80,
                    "frequency_max_ghz": 0.94,
                    "target_s11_db": -10.0,
                    "target_impedance_ohm": 50.0,
                },
                requirements_valid=True,
                analytical_estimates={"selected_topology": "pifa", "initial_parameters": {}},
                selected_topology="pifa",
                current_candidate=DesignCandidateRecord(
                    candidate_id="cand_bad",
                    iteration=1,
                    topology="pifa",
                    parameters={"radiator_length_mm": 30.0, "feed_offset_mm": 40.0},
                    geometry_valid=None,
                ),
                capabilities=runtime.create_task("868 MHz PIFA").capabilities,
            )
            final = runtime.run(state, max_steps=20, max_simulations=5)
            # Must validate, repair, re-validate, and only then simulate
            names = [r.tool_name for r in final.tool_history]
            first_sim_idx = names.index("run_em_simulation")
            first_repair_idx = names.index("inspect_or_modify_geometry")
            self.assertLess(first_repair_idx, first_sim_idx)
            self.assertEqual(final.verification_status, VerificationStatus.VERIFIED_SIMULATION)

    def test_12_run_optimizer_tool_and_capability_separation(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runtime = AntennaAgentRuntime(tmpdir, solver_mode="mock")
            state = runtime.create_task("Design a 2.45 GHz patch antenna", max_simulations=4)
            ctx = runtime._context(state)
            opt_res = runtime.registry.invoke(
                "run_optimizer",
                {
                    "topology": "patch",
                    "initial_parameters": {"patch_length_mm": 28.0, "patch_width_mm": 36.0},
                    "frequency_min_ghz": 2.35,
                    "frequency_max_ghz": 2.55,
                    "target_s11_db": -10.0,
                    "target_impedance_ohm": 50.0,
                    "max_iterations": 2,
                },
                ctx,
            )
            self.assertEqual(opt_res.status, "success")
            self.assertEqual(opt_res.output["evidence_kind"], EvidenceKind.MOCK_SIMULATION.value)
            self.assertIn("patch_length_mm", opt_res.output["best_parameters"])

            # Verify without solver_mode='mock', run_optimizer is blocked rather than faked
            runtime_auto = AntennaAgentRuntime(Path(tmpdir) / "auto", solver_mode="auto")
            with patch("prompt2cst.agent_runtime.tools.backend_status", return_value={"available": False}):
                state_auto = runtime_auto.create_task("Design a 2.45 GHz patch antenna")
                blocked = runtime_auto.registry.invoke(
                    "run_optimizer",
                    {
                        "topology": "patch",
                        "initial_parameters": {"patch_length_mm": 28.0, "patch_width_mm": 36.0},
                        "frequency_min_ghz": 2.35,
                        "frequency_max_ghz": 2.55,
                    },
                    runtime_auto._context(state_auto),
                )
                self.assertEqual(blocked.status, "blocked")

    def test_13_decision_record_persisted_in_trace_checkpoint_and_report(self) -> None:
        runner = _ScriptedRunner()
        with TemporaryDirectory() as tmpdir:
            runtime = AntennaAgentRuntime(tmpdir, custom_runner=runner)
            state = runtime.run(
                "Design an 868 MHz PIFA antenna with S11 <= -10 dB",
                max_steps=30,
                max_simulations=5,
                max_iterations=5,
            )
            self.assertEqual(state.verification_status, VerificationStatus.VERIFIED_SIMULATION)
            trace_rows = [
                json.loads(line)
                for line in (Path(tmpdir) / "agent_trace.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertTrue(all("decision_record" in r and r["decision_record"] is not None for r in trace_rows))
            mod_rows = [r for r in trace_rows if r.get("tool_name") == "inspect_or_modify_geometry"]
            self.assertGreaterEqual(len(mod_rows), 1)
            for row in mod_rows:
                dr = row["decision_record"]
                self.assertTrue(dr["decision"])
                self.assertTrue(dr["reason"])
                self.assertTrue(dr["evidence"])
                self.assertTrue(dr["expected_effect"])
                self.assertTrue(dr["uncertainty"])
                self.assertGreaterEqual(len(dr["evaluation_plan"]), 1)

            loaded = load_task_checkpoint(tmpdir)
            self.assertTrue(all(r.decision_record is not None for r in loaded.tool_history))
            modified_cands = [
                c for c in loaded.candidate_history if c.decision_record is not None and "modify" in str(c.notes) or (c.decision_record and c.decision_record.decision.startswith("adjust_"))
            ]
            self.assertGreaterEqual(len(modified_cands), 1)
            report_md = (Path(tmpdir) / "final_report.md").read_text(encoding="utf-8")
            self.assertIn("## Design Decision Records", report_md)

    def test_14_evidence_guided_reversion_avoids_regressive_direction_and_handles_uncertainty(self) -> None:
        policy = DeterministicEngineeringPolicy(resonance_tolerance_ghz=0.03)
        req = {
            "center_frequency_hz": 2_450_000_000.0,
            "frequency_min_ghz": 2.42,
            "frequency_max_ghz": 2.48,
            "target_s11_db": -10.0,
            "target_impedance_ohm": 50.0,
        }
        cand_best = DesignCandidateRecord(
            candidate_id="cand_001",
            iteration=1,
            topology="patch",
            parameters={
                "patch_length_mm": 28.18,
                "patch_width_mm": 37.23,
                "substrate_height_mm": 1.6,
                "inset_depth_mm": 10.67,
                "feed_offset_mm": 10.67,
            },
            geometry_valid=True,
            evidence_kind=EvidenceKind.OPENEMS_FDTD,
            simulation_metrics={
                "f_res_ghz": 2.448,
                "s11_db": -8.2,
                "z_real": 38.0,
                "z_imag": 12.0,
                "vswr": 2.27,
            },
            analysis={
                "s11": {"f_res_ghz": 2.448, "s11_db": -8.2},
                "impedance": {"z_real_ohm": 38.0, "z_imag_ohm": 12.0},
            },
            objective_score=1.35,
        )
        cand_worse = DesignCandidateRecord(
            candidate_id="cand_002",
            iteration=2,
            topology="patch",
            parameters={
                "patch_length_mm": 28.18,
                "patch_width_mm": 37.23,
                "substrate_height_mm": 1.6,
                "inset_depth_mm": 9.67,
                "feed_offset_mm": 9.67,
            },
            geometry_valid=True,
            evidence_kind=EvidenceKind.OPENEMS_FDTD,
            simulation_metrics={
                "f_res_ghz": 2.447,
                "s11_db": -5.1,
                "z_real": 20.0,
                "z_imag": 14.0,
                "vswr": 3.5,
            },
            analysis={
                "s11": {"f_res_ghz": 2.447, "s11_db": -5.1},
                "impedance": {"z_real_ohm": 20.0, "z_imag_ohm": 14.0},
            },
            objective_score=3.10,
        )
        state = AntennaTaskState(
            original_request="Design 2.45 GHz patch",
            solver_mode="openems",
            requirements=req,
            requirements_valid=True,
            analytical_estimates={"selected_topology": "patch", "initial_parameters": {}},
            selected_topology="patch",
            current_candidate=cand_worse,
            candidate_history=[cand_best, cand_worse],
        )
        state.optimization_tracker.best_score = 1.35
        state.optimization_tracker.best_candidate_id = "cand_001"
        state.optimization_tracker.iterations_completed = 2

        action = policy.decide_next_action(state, ["inspect_or_modify_geometry"])
        self.assertEqual(action.kind, "call_tool")
        self.assertEqual(action.tool_name, "inspect_or_modify_geometry")
        # Must prioritize matching (not patch_length_mm), revert from 9.67->10.67, and avoid regressive -1 direction!
        self.assertNotIn("patch_length_mm", action.tool_inputs["parameter_updates"])
        self.assertAlmostEqual(action.tool_inputs["parameter_updates"]["inset_depth_mm"], 11.67)
        self.assertAlmostEqual(action.tool_inputs["parameter_updates"]["feed_offset_mm"], 11.67)
        self.assertIsNotNone(action.decision_record)
        assert action.decision_record is not None
        self.assertEqual(action.decision_record.evidence["reversion"]["reverted_to_candidate_id"], "cand_001")
        self.assertIn("pivoting away from previously regressive direction", action.decision_record.reason)

        # Missing evidence must explicitly state uncertainty rather than fabricating a confident parameter update
        missing_cand = DesignCandidateRecord(
            candidate_id="cand_missing",
            iteration=1,
            topology="patch",
            parameters={"patch_length_mm": 28.0, "inset_depth_mm": 9.0},
            geometry_valid=True,
            simulation_metrics={"s11_db": -6.0},
            analysis={"s11": {"f_res_ghz": None}, "impedance": {"z_real_ohm": None}},
        )
        updates, dr_missing = policy._propose_rf_adjustment(
            state=state,
            cand=missing_cand,
            current_cand=missing_cand,
            reverted_from_worse=False,
            revert_evidence={},
            target_ghz=2.45,
            tol_ghz=0.03,
            z0=50.0,
        )
        self.assertEqual(updates, {})
        self.assertEqual(dr_missing.decision, "no_adjustment:insufficient_evidence")
        self.assertIn("missing", dr_missing.uncertainty.lower() + " " + dr_missing.reason.lower())


class TestOptimizerFailureAndWorkspaceProtection(unittest.TestCase):
    """Failed optimizer runs surface explicit errors; solver evidence is never overwritten."""

    @staticmethod
    def _seed_solver_evidence(workspace: Path, cand_id: str = "cand_005") -> Path:
        cand_dir = workspace / "candidates" / cand_id
        cand_dir.mkdir(parents=True)
        (cand_dir / "openems_plan.json").write_text('{"frozen": true}\n', encoding="utf-8")
        (cand_dir / "results.json").write_text('{"s11_db": -12.97}\n', encoding="utf-8")
        return cand_dir

    def test_run_optimizer_geometry_failure_returns_explicit_error(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runtime = AntennaAgentRuntime(tmpdir, solver_mode="mock")
            state = runtime.create_task("Design a 2.45 GHz patch antenna", max_simulations=4)
            with self.assertLogs("prompt2cst.agent_runtime.tools", level="ERROR"):
                res = runtime.registry.invoke(
                    "run_optimizer",
                    {
                        "topology": "patch",
                        "initial_parameters": {"patch_length_mm": -5.0, "patch_width_mm": 36.0},
                        "frequency_min_ghz": 2.35,
                        "frequency_max_ghz": 2.55,
                        "target_s11_db": -10.0,
                        "target_impedance_ohm": 50.0,
                        "max_iterations": 2,
                    },
                    runtime._context(state),
                )
            self.assertEqual(res.status, "error")
            self.assertIn("OptimizerRunFailedError", res.error or "")
            self.assertIn("geometry_validation", res.error or "")
            self.assertNotIn("KeyError", res.error or "")
            self.assertEqual(res.output, {})

    def test_candidate_with_solver_evidence_is_not_overwritten(self) -> None:
        from prompt2cst.agent_runtime import CandidateOverwriteError
        from prompt2cst.agent_runtime.tools import _build_candidate_geometry

        with TemporaryDirectory() as tmpdir:
            cand_dir = self._seed_solver_evidence(Path(tmpdir))
            before = {p.name: p.read_bytes() for p in cand_dir.iterdir()}
            with self.assertRaises(CandidateOverwriteError):
                _build_candidate_geometry(
                    "patch", 2.45e9, 2.35, 2.55, 50.0,
                    {"patch_length_mm": 28.0, "patch_width_mm": 37.0}, cand_dir,
                )
            after = {p.name: p.read_bytes() for p in cand_dir.iterdir()}
            self.assertEqual(before, after)

    def test_create_task_refuses_workspace_with_solver_evidence(self) -> None:
        from prompt2cst.agent_runtime import WorkspaceProtectedError
        from prompt2cst.agent_runtime.state import CHECKPOINT_FILENAME, TRACE_FILENAME

        with TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            self._seed_solver_evidence(ws)
            (ws / TRACE_FILENAME).write_text('{"step": 1}\n', encoding="utf-8")
            (ws / CHECKPOINT_FILENAME).write_text('{"status": "completed"}\n', encoding="utf-8")
            runtime = AntennaAgentRuntime(ws, solver_mode="mock")
            with self.assertRaises(WorkspaceProtectedError) as ctx:
                runtime.create_task("Design a 2.45 GHz patch antenna")
            self.assertIn("cand_005", str(ctx.exception))
            self.assertEqual((ws / TRACE_FILENAME).read_text(encoding="utf-8"), '{"step": 1}\n')
            self.assertEqual(
                (ws / CHECKPOINT_FILENAME).read_text(encoding="utf-8"), '{"status": "completed"}\n'
            )

    def test_create_task_allows_workspace_without_solver_evidence(self) -> None:
        with TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            mock_dir = ws / "candidates" / "cand_001"
            mock_dir.mkdir(parents=True)
            (mock_dir / "openems_plan.json").write_text("{}\n", encoding="utf-8")
            state = AntennaAgentRuntime(ws, solver_mode="mock").create_task("2.45 GHz patch")
            self.assertEqual(state.status, "created")

    def test_demo_cli_refuses_protected_workspace_without_deleting(self) -> None:
        from prompt2cst.cli import main

        with TemporaryDirectory() as tmpdir:
            ws = Path(tmpdir)
            self._seed_solver_evidence(ws)
            report = ws / "final_report.md"
            report.write_text("baseline report\n", encoding="utf-8")
            with patch("sys.stderr"):
                code = main(["demo", "--output-dir", str(ws)])
            self.assertEqual(code, 1)
            self.assertEqual(report.read_text(encoding="utf-8"), "baseline report\n")


if __name__ == "__main__":
    unittest.main()
