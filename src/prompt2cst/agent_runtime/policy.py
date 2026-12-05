"""Observation-driven decision policies for the Antenna Agent Runtime.

Defines the abstract DecisionPolicy protocol (extensible for future learned
antenna-specific decision models) and a modular DeterministicEngineeringPolicy
with adaptive, improvement-based stopping and bounded strategy switching.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod

from .objective import evaluate_candidate_objective
from .state import AgentAction, AntennaTaskState, DesignCandidateRecord, StopClassification


class DecisionPolicy(ABC):
    """Interface for agent action selection; replaceable by learned policies."""

    @abstractmethod
    def decide_next_action(
        self, state: AntennaTaskState, available_tools: list[str]
    ) -> AgentAction:
        """Observe current task state and select the next tool call or stop."""
        ...


class DeterministicEngineeringPolicy(DecisionPolicy):
    """Modular, observation-driven RF engineering policy without LLM dependency."""

    def __init__(
        self,
        *,
        max_geometry_repairs: int = 3,
        max_solver_retries: int = 1,
        resonance_tolerance_ghz: float | None = None,
    ) -> None:
        self.max_geometry_repairs = max_geometry_repairs
        self.max_solver_retries = max_solver_retries
        self.resonance_tolerance_ghz = resonance_tolerance_ghz

    def decide_next_action(
        self, state: AntennaTaskState, available_tools: list[str]
    ) -> AgentAction:
        if state.budget.steps_exhausted:
            return AgentAction(
                kind="stop",
                stop_status="stopped_budget",
                stop_classification="budget_exhausted",
                reason="Step budget exhausted.",
            )

        # 1. Parse requirements if missing
        if not state.requirements:
            return AgentAction(
                kind="call_tool",
                tool_name="parse_requirements",
                tool_inputs={"prompt": state.original_request, "spec": state.spec},
                reason="Extract structured RF requirements from user request.",
            )

        # 2. Validate specification
        if not state.requirements_valid:
            if state.requirement_errors:
                return AgentAction(
                    kind="stop",
                    stop_status="stopped_blocked",
                    stop_classification="fatal_error",
                    reason="Requirement validation failed: " + "; ".join(state.requirement_errors),
                )
            return AgentAction(
                kind="call_tool",
                tool_name="validate_spec",
                tool_inputs={"requirements": state.requirements},
                reason="Validate extracted RF requirements and topology support.",
            )

        # 3. Analytical sizing & topology screening
        if not state.analytical_estimates:
            return AgentAction(
                kind="call_tool",
                tool_name="analytical_calculations",
                tool_inputs={
                    "frequency_min_ghz": state.requirements["frequency_min_ghz"],
                    "frequency_max_ghz": state.requirements["frequency_max_ghz"],
                    "center_frequency_hz": state.requirements["center_frequency_hz"],
                    "candidate_topologies": state.requirements.get("candidate_topologies", []),
                    "wearable": bool(state.requirements.get("wearable", False)),
                },
                reason="Compute analytical wavelength and first-pass sizing estimates.",
            )

        # 4. Generate initial candidate geometry
        if state.current_candidate is None:
            topology = state.selected_topology or state.analytical_estimates["selected_topology"]
            init_params = dict(state.analytical_estimates.get("initial_parameters", {}))
            return AgentAction(
                kind="call_tool",
                tool_name="generate_geometry",
                tool_inputs={
                    "topology": topology,
                    "center_frequency_hz": state.requirements["center_frequency_hz"],
                    "frequency_min_ghz": state.requirements["frequency_min_ghz"],
                    "frequency_max_ghz": state.requirements["frequency_max_ghz"],
                    "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                    "parameters": init_params,
                },
                reason=f"Generate parameterized initial geometry for {topology}.",
            )

        cand = state.current_candidate

        # 5. Validate current candidate geometry
        if cand.geometry_valid is None:
            return AgentAction(
                kind="call_tool",
                tool_name="validate_geometry",
                tool_inputs={"topology": cand.topology, "parameters": cand.parameters},
                reason="Verify physical dimensions and manufacturing constraints before simulation.",
            )

        # 6. Observation: invalid geometry -> repair or stop
        if cand.geometry_valid is False:
            repair_attempts = sum(
                1 for r in state.tool_history[-6:]
                if r.tool_name == "inspect_or_modify_geometry" and "repair" in r.reason.lower()
            )
            if repair_attempts < self.max_geometry_repairs:
                repairs = self._propose_geometry_repair(cand)
                if repairs:
                    return AgentAction(
                        kind="call_tool",
                        tool_name="inspect_or_modify_geometry",
                        tool_inputs={"parameter_updates": repairs, "reason": "Repair invalid geometry"},
                        reason="Repair invalid geometry parameters observed during validation.",
                    )
            return AgentAction(
                kind="stop",
                stop_status="stopped_blocked",
                stop_classification="fatal_error",
                reason="Geometry remained invalid: " + "; ".join(cand.geometry_errors),
            )

        # 7. Surrogate screening if a fitted surrogate is configured
        surrogate_cap = state.capabilities.get("surrogate")
        if (
            surrogate_cap is not None
            and surrogate_cap.tool_configured
            and not cand.surrogate_prediction
            and "predict_surrogate" in available_tools
        ):
            return AgentAction(
                kind="call_tool",
                tool_name="predict_surrogate",
                tool_inputs={"parameters": cand.parameters},
                reason="Screen candidate with surrogate model prior to full-wave simulation.",
            )

        # 8. Run EM simulation if current candidate has not been simulated
        if not cand.simulation_metrics:
            last_tool = state.tool_history[-1] if state.tool_history else None
            if last_tool and last_tool.tool_name == "run_em_simulation":
                if last_tool.status == "blocked":
                    return self._verify_or_stop(
                        state,
                        stop_status="completed",
                        stop_classification="solver_unavailable",
                        stop_reason=last_tool.error
                        or "No EM solver available; verification recorded as estimated only.",
                    )
                if last_tool.status == "error":
                    recent_errors = self._consecutive_sim_errors(state)
                    if recent_errors <= self.max_solver_retries and not state.budget.simulations_exhausted:
                        return self._sim_action(state, cand, "Retry failed simulation once.")
                    return self._verify_or_stop(
                        state,
                        stop_status="stopped_blocked",
                        stop_classification="fatal_error",
                        stop_reason=f"Simulation failed repeatedly: {last_tool.error}",
                    )

            if self._simulation_backend_available(state) and not state.budget.simulations_exhausted:
                reason = (
                    "Request full-wave EM simulation because surrogate prediction is uncertain."
                    if cand.surrogate_prediction.get("uncertain")
                    else f"Simulate candidate {cand.candidate_id} to obtain EM response."
                )
                return self._sim_action(state, cand, reason)

            return self._verify_or_stop(
                state,
                stop_status="stopped_budget" if state.budget.simulations_exhausted else "completed",
                stop_classification=(
                    "budget_exhausted" if state.budget.simulations_exhausted else "solver_unavailable"
                ),
                stop_reason=(
                    "Simulation budget exhausted before simulating candidate."
                    if state.budget.simulations_exhausted
                    else "EM solver unavailable; completed planning, geometry, and validation without fabricating simulation."
                ),
            )

        # 9. Parse & analyze observed simulation results
        if "s11" not in cand.analysis:
            return AgentAction(
                kind="call_tool",
                tool_name="analyze_s11_resonance",
                tool_inputs={
                    "simulation_metrics": cand.simulation_metrics,
                    "center_frequency_hz": state.requirements["center_frequency_hz"],
                    "target_s11_db": state.requirements.get("target_s11_db", -10.0),
                    "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                },
                reason="Analyze S11 curve, resonance offset, and match bandwidth.",
            )

        if "impedance" not in cand.analysis:
            return AgentAction(
                kind="call_tool",
                tool_name="analyze_impedance_bandwidth",
                tool_inputs={
                    "simulation_metrics": cand.simulation_metrics,
                    "center_frequency_hz": state.requirements["center_frequency_hz"],
                    "target_s11_db": state.requirements.get("target_s11_db", -10.0),
                    "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                },
                reason="Analyze input impedance, VSWR, and mismatch failure modes.",
            )

        # 10. Full multi-metric objective evaluation & adaptive stopping
        evaluation = evaluate_candidate_objective(
            cand,
            state.requirements,
            resonance_tolerance_ghz=self.resonance_tolerance_ghz,
        )
        tracker = state.optimization_tracker
        cfg = state.optimization_config

        # Stopping Condition 1: All required specifications satisfied
        if evaluation.all_requirements_satisfied:
            return self._verify_or_stop(
                state,
                stop_status="completed",
                stop_classification="requirements_satisfied",
                stop_reason=f"All design requirements satisfied on {cand.candidate_id}.",
            )

        # Stopping Condition 3: Hard simulation budget exhausted
        if state.budget.simulations_exhausted or state.budget.remaining_steps <= 2:
            return self._verify_or_stop(
                state,
                stop_status="stopped_budget",
                stop_classification="budget_exhausted",
                stop_reason="Simulation or step budget exhausted before full requirement convergence.",
            )

        # Stopping Condition 4: Maximum optimization iterations reached
        if tracker.iterations_completed >= cfg.max_iterations:
            return self._verify_or_stop(
                state,
                stop_status="stopped_budget",
                stop_classification="max_iterations_reached",
                stop_reason=f"Maximum optimization iterations ({cfg.max_iterations}) reached.",
            )

        # Stopping Condition 2: Patience exhausted (insignificant improvement)
        if tracker.consecutive_no_improvement >= cfg.patience:
            # Allow bounded strategy switch before stopping if budget permits
            if (
                tracker.strategy_switches_used < cfg.max_strategy_switches
                and self._simulation_backend_available(state)
                and not state.budget.simulations_exhausted
            ):
                base_cand = state.get_candidate(tracker.best_candidate_id) or cand
                if (
                    tracker.current_strategy != "staged_optimizer"
                    and "run_optimizer" in available_tools
                    and state.budget.remaining_simulations >= 2
                ):
                    return AgentAction(
                        kind="call_tool",
                        tool_name="run_optimizer",
                        tool_inputs={
                            "topology": base_cand.topology,
                            "initial_parameters": base_cand.parameters,
                            "frequency_min_ghz": float(state.requirements["frequency_min_ghz"]),
                            "frequency_max_ghz": float(state.requirements["frequency_max_ghz"]),
                            "target_s11_db": state.requirements.get("target_s11_db", -10.0),
                            "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                            "max_iterations": min(3, state.budget.remaining_simulations),
                        },
                        strategy_update="staged_optimizer",
                        reason=(
                            f"Improvement stalled for {tracker.consecutive_no_improvement} iterations; "
                            "switching strategy to bounded staged optimizer."
                        ),
                    )
                if tracker.current_strategy != "exploratory_perturbation":
                    perturbation = self._propose_exploratory_perturbation(state, base_cand)
                    if perturbation and not self._would_repeat_candidate(state, base_cand, perturbation):
                        return AgentAction(
                            kind="call_tool",
                            tool_name="inspect_or_modify_geometry",
                            tool_inputs={
                                "parameter_updates": perturbation,
                                "reason": "Exploratory perturbation after optimization stall",
                            },
                            strategy_update="exploratory_perturbation",
                            reason=(
                                f"Improvement stalled for {tracker.consecutive_no_improvement} iterations; "
                                "switching to bounded exploratory perturbation."
                            ),
                        )

            return self._verify_or_stop(
                state,
                stop_status="completed",
                stop_classification="converged_insignificant_improvement",
                stop_reason=(
                    f"Stopped after {tracker.consecutive_no_improvement} consecutive iterations "
                    f"with improvement < {cfg.min_improvement}."
                ),
            )

        # 11. Observation-driven parameter adjustment from best or current candidate
        target_ghz = float(state.requirements["center_frequency_hz"]) / 1e9
        f_min = float(state.requirements["frequency_min_ghz"])
        f_max = float(state.requirements["frequency_max_ghz"])
        tol_ghz = (
            self.resonance_tolerance_ghz
            if self.resonance_tolerance_ghz is not None
            else max(0.015, (f_max - f_min) * 0.5)
        )
        s11_info = cand.analysis["s11"]
        imp_info = cand.analysis["impedance"]

        updates, adjust_reason = self._propose_rf_adjustment(
            state=state,
            cand=cand,
            f_res=s11_info.get("f_res_ghz"),
            target_ghz=target_ghz,
            tol_ghz=tol_ghz,
            z_real=imp_info.get("z_real_ohm"),
            z0=float(state.requirements.get("target_impedance_ohm", 50.0)),
        )

        if updates and not self._would_repeat_candidate(state, cand, updates):
            return AgentAction(
                kind="call_tool",
                tool_name="inspect_or_modify_geometry",
                tool_inputs={"parameter_updates": updates, "reason": adjust_reason},
                reason=adjust_reason,
            )

        # Fallback: run bounded staged optimizer if heuristic step repeats or cannot improve
        if (
            "run_optimizer" in available_tools
            and self._simulation_backend_available(state)
            and state.budget.remaining_simulations >= 2
            and tracker.strategy_switches_used < cfg.max_strategy_switches
            and not any(r.tool_name == "run_optimizer" for r in state.tool_history)
        ):
            base_cand = state.get_candidate(tracker.best_candidate_id) or cand
            return AgentAction(
                kind="call_tool",
                tool_name="run_optimizer",
                tool_inputs={
                    "topology": base_cand.topology,
                    "initial_parameters": base_cand.parameters,
                    "frequency_min_ghz": f_min,
                    "frequency_max_ghz": f_max,
                    "target_s11_db": state.requirements.get("target_s11_db", -10.0),
                    "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                    "max_iterations": min(3, state.budget.remaining_simulations),
                },
                strategy_update="staged_optimizer",
                reason="Switch to bounded staged optimizer to resolve coupled resonance/matching mismatch.",
            )

        return self._verify_or_stop(
            state,
            stop_status="completed",
            stop_classification="converged_insignificant_improvement",
            stop_reason="No further constructive geometry adjustments available within current policy.",
        )

    @staticmethod
    def _sim_action(
        state: AntennaTaskState, cand: DesignCandidateRecord, reason: str
    ) -> AgentAction:
        return AgentAction(
            kind="call_tool",
            tool_name="run_em_simulation",
            tool_inputs={
                "topology": cand.topology,
                "parameters": cand.parameters,
                "frequency_min_ghz": state.requirements["frequency_min_ghz"],
                "frequency_max_ghz": state.requirements["frequency_max_ghz"],
                "center_frequency_hz": state.requirements["center_frequency_hz"],
                "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                "project_dir": cand.project_dir,
            },
            reason=reason,
        )

    @staticmethod
    def _verify_or_stop(
        state: AntennaTaskState,
        *,
        stop_status: str,
        stop_classification: StopClassification,
        stop_reason: str,
    ) -> AgentAction:
        last_verify_idx = max(
            (i for i, r in enumerate(state.tool_history) if r.tool_name == "verify_design" and r.status == "success"),
            default=-1,
        )
        last_state_change_idx = max(
            (
                i
                for i, r in enumerate(state.tool_history)
                if r.tool_name in {
                    "generate_geometry",
                    "inspect_or_modify_geometry",
                    "run_em_simulation",
                    "run_optimizer",
                }
                and r.status == "success"
            ),
            default=-1,
        )
        if state.verification_report is None or last_verify_idx < last_state_change_idx:
            return AgentAction(
                kind="call_tool",
                tool_name="verify_design",
                tool_inputs={},
                reason="Independently verify best candidate against task requirements.",
            )
        return AgentAction(
            kind="stop",
            stop_status=stop_status,  # type: ignore[arg-type]
            stop_classification=stop_classification,
            reason=stop_reason,
        )

    @staticmethod
    def _simulation_backend_available(state: AntennaTaskState) -> bool:
        if state.solver_mode == "none":
            return False
        for cap_name in ("openems", "cst", "mock_runner"):
            cap = state.capabilities.get(cap_name)
            if cap and cap.tool_configured and cap.solver_executable_available:
                return True
        return False

    @staticmethod
    def _consecutive_sim_errors(state: AntennaTaskState) -> int:
        count = 0
        for rec in reversed(state.tool_history):
            if rec.tool_name == "run_em_simulation" and rec.status == "error":
                count += 1
            else:
                break
        return count

    @staticmethod
    def _propose_geometry_repair(cand: DesignCandidateRecord) -> dict[str, float]:
        params = dict(cand.parameters)
        repairs: dict[str, float] = {}
        for k, v in params.items():
            if not math.isfinite(v) or (
                any(tok in k.lower() for tok in ("length", "width", "height", "radius", "thick"))
                and v <= 0
            ):
                repairs[k] = 10.0 if "length" in k or "width" in k else 2.0
            elif any(tok in k.lower() for tok in ("offset", "depth", "gap")) and v < 0:
                repairs[k] = 1.0

        rad_len = (
            repairs.get("radiator_length_mm")
            or params.get("radiator_length_mm")
            or repairs.get("patch_length_mm")
            or params.get("patch_length_mm")
        )
        if rad_len is not None and rad_len > 0:
            feed_off = repairs.get("feed_offset_mm", params.get("feed_offset_mm"))
            if feed_off is not None and (feed_off <= 0 or feed_off >= rad_len):
                repairs["feed_offset_mm"] = round(rad_len * 0.22, 4)
            inset = repairs.get("inset_depth_mm", params.get("inset_depth_mm"))
            if inset is not None and inset >= rad_len / 2.0:
                repairs["inset_depth_mm"] = round(rad_len * 0.30, 4)

        if "pifa_length_scale" in params and not (0.6 <= params["pifa_length_scale"] <= 1.6):
            repairs["pifa_length_scale"] = max(0.6, min(1.6, params["pifa_length_scale"]))
        if "pifa_feed_fraction" in params and not (0.05 <= params["pifa_feed_fraction"] <= 0.95):
            repairs["pifa_feed_fraction"] = max(0.05, min(0.95, params["pifa_feed_fraction"]))
        return repairs

    @staticmethod
    def _propose_exploratory_perturbation(
        state: AntennaTaskState, cand: DesignCandidateRecord
    ) -> dict[str, float]:
        params = cand.parameters
        if "pifa_feed_fraction" in params:
            for delta in (-0.08, 0.08, -0.12, 0.12):
                val = round(max(0.05, min(0.95, params["pifa_feed_fraction"] + delta)), 4)
                if not DeterministicEngineeringPolicy._would_repeat_candidate(
                    state, cand, {"pifa_feed_fraction": val}
                ):
                    return {"pifa_feed_fraction": val}
        for key in ("patch_length_mm", "radiator_length_mm", "wire_length_mm", "dipole_length_mm"):
            if key in params and params[key] > 0:
                for factor in (0.95, 1.05, 0.90, 1.10):
                    val = round(params[key] * factor, 4)
                    if not DeterministicEngineeringPolicy._would_repeat_candidate(state, cand, {key: val}):
                        return {key: val}
        return {}

    @staticmethod
    def _propose_rf_adjustment(
        *,
        state: AntennaTaskState,
        cand: DesignCandidateRecord,
        f_res: float | None,
        target_ghz: float,
        tol_ghz: float,
        z_real: float | None,
        z0: float,
    ) -> tuple[dict[str, float], str]:
        params = cand.parameters
        if f_res is not None and abs(float(f_res) - target_ghz) > tol_ghz:
            ratio = float(f_res) / target_ghz
            ratio = max(0.75, min(1.35, ratio))
            direction = "below" if f_res < target_ghz else "above"
            action_word = "Decrease" if f_res < target_ghz else "Increase"

            if "pifa_length_scale" in params:
                new_scale = round(max(0.6, min(1.6, params["pifa_length_scale"] * ratio)), 4)
                if not math.isclose(new_scale, params["pifa_length_scale"], abs_tol=1e-4):
                    return (
                        {"pifa_length_scale": new_scale},
                        f"Resonance ({f_res:.3f} GHz) is {direction} target ({target_ghz:.3f} GHz); "
                        f"{action_word.lower()} pifa_length_scale to {new_scale}.",
                    )

            for key in ("radiator_length_mm", "patch_length_mm", "wire_length_mm", "dipole_length_mm"):
                if key in params and params[key] > 0:
                    new_val = round(params[key] * ratio, 4)
                    return (
                        {key: new_val},
                        f"Resonance ({f_res:.3f} GHz) is {direction} target ({target_ghz:.3f} GHz); "
                        f"{action_word.lower()} {key} from {params[key]:.2f} to {new_val:.2f} mm.",
                    )

        if z_real is not None:
            if "pifa_feed_fraction" in params:
                cur = params["pifa_feed_fraction"]
                step = -0.05 if z_real > z0 else 0.05
                new_frac = round(max(0.05, min(0.95, cur + step)), 4)
                if not math.isclose(new_frac, cur, abs_tol=1e-4):
                    return (
                        {"pifa_feed_fraction": new_frac},
                        f"Impedance Re(Z)={z_real:.1f} ohm vs {z0:.0f} ohm; adjust pifa_feed_fraction to {new_frac}.",
                    )
            if "inset_depth_mm" in params and "patch_length_mm" in params:
                cur = params["inset_depth_mm"]
                max_inset = params["patch_length_mm"] * 0.45
                step = 1.0 if z_real > z0 else -1.0
                new_inset = round(max(0.5, min(max_inset, cur + step)), 4)
                if not math.isclose(new_inset, cur, abs_tol=1e-4):
                    return (
                        {"inset_depth_mm": new_inset},
                        f"Impedance Re(Z)={z_real:.1f} ohm vs {z0:.0f} ohm; adjust inset_depth_mm to {new_inset:.2f} mm.",
                    )
            if "feed_offset_mm" in params and "radiator_length_mm" in params:
                cur = params["feed_offset_mm"]
                rad_len = params["radiator_length_mm"]
                step = -0.5 if z_real > z0 else 0.5
                new_off = round(max(0.5, min(rad_len * 0.9, cur + step)), 4)
                if not math.isclose(new_off, cur, abs_tol=1e-4):
                    return (
                        {"feed_offset_mm": new_off},
                        f"Impedance Re(Z)={z_real:.1f} ohm vs {z0:.0f} ohm; adjust feed_offset_mm to {new_off:.2f} mm.",
                    )

        return {}, "No matching parameter adjustment identified."

    @staticmethod
    def _would_repeat_candidate(
        state: AntennaTaskState,
        cand: DesignCandidateRecord,
        updates: dict[str, float],
    ) -> bool:
        proposed = dict(cand.parameters)
        proposed.update(updates)
        all_cands = list(state.candidate_history) + [cand]
        for prev in all_cands:
            if all(
                k in prev.parameters and math.isclose(prev.parameters[k], v, abs_tol=1e-4)
                for k, v in proposed.items()
            ):
                return True
        return False
