"""Observation-driven decision policies for the Antenna Agent Runtime.

Defines the abstract DecisionPolicy protocol (extensible for future learned
antenna-specific decision models) and a modular DeterministicEngineeringPolicy
with adaptive, improvement-based stopping and bounded strategy switching.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from typing import Any

from .objective import evaluate_candidate_objective
from .state import (
    AgentAction,
    AntennaTaskState,
    DecisionRecord,
    DesignCandidateRecord,
    StopClassification,
)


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
            return self._stop_action(
                stop_status="stopped_budget",
                stop_classification="budget_exhausted",
                reason="Step budget exhausted.",
                evidence={"steps_used": state.budget.steps_used, "max_steps": state.budget.max_steps},
                expected_effect="Halt safely and preserve latest checkpointed state.",
                uncertainty="Further design revisions remain unexplored due to step limit.",
            )

        # 1. Parse requirements if missing
        if not state.requirements:
            return self._tool_action(
                tool_name="parse_requirements",
                tool_inputs={"prompt": state.original_request, "spec": state.spec},
                decision="parse_requirements",
                reason="Extract structured RF requirements from user request.",
                evidence={"original_request": state.original_request, "spec_provided": state.spec is not None},
                expected_effect="Produce machine-checkable center frequency, band edges, and S11/impedance targets.",
                uncertainty="Natural-language requests may omit dielectric, loss, or envelope assumptions.",
                evaluation_plan=["requirements.center_frequency_hz", "requirements.target_s11_db"],
            )

        # 2. Validate specification
        if not state.requirements_valid:
            if state.requirement_errors:
                return self._stop_action(
                    stop_status="stopped_blocked",
                    stop_classification="fatal_error",
                    reason="Requirement validation failed: " + "; ".join(state.requirement_errors),
                    evidence={"requirement_errors": list(state.requirement_errors)},
                    expected_effect="Stop cleanly instead of generating geometry for an invalid specification.",
                    uncertainty="Requires user correction of conflicting or unsupported constraints.",
                )
            return self._tool_action(
                tool_name="validate_spec",
                tool_inputs={"requirements": state.requirements},
                decision="validate_spec",
                reason="Validate extracted RF requirements and topology support.",
                evidence={"requirements": {k: state.requirements.get(k) for k in ("center_frequency_hz", "target_s11_db", "candidate_topologies")}},
                expected_effect="Confirm physical validity and backend topology support before sizing.",
                uncertainty="Unsupported families or inconsistent band limits may block autonomous sizing.",
                evaluation_plan=["requirements_valid", "requirement_errors"],
            )

        # 3. Analytical sizing & topology screening
        if not state.analytical_estimates:
            return self._tool_action(
                tool_name="analytical_calculations",
                tool_inputs={
                    "frequency_min_ghz": state.requirements["frequency_min_ghz"],
                    "frequency_max_ghz": state.requirements["frequency_max_ghz"],
                    "center_frequency_hz": state.requirements["center_frequency_hz"],
                    "candidate_topologies": state.requirements.get("candidate_topologies", []),
                    "wearable": bool(state.requirements.get("wearable", False)),
                },
                decision="analytical_sizing",
                reason="Compute analytical wavelength and first-pass sizing estimates.",
                evidence={
                    "frequency_min_ghz": state.requirements["frequency_min_ghz"],
                    "frequency_max_ghz": state.requirements["frequency_max_ghz"],
                    "candidate_topologies": state.requirements.get("candidate_topologies", []),
                },
                expected_effect="Provide initial dimensions from closed-form antenna equations (analytical estimate only).",
                uncertainty="Closed-form equations ignore full 3D fringing, finite ground diffraction, and probe reactance.",
                evaluation_plan=["selected_topology", "analytical_estimates.initial_parameters"],
            )

        # 4. Generate initial candidate geometry
        if state.current_candidate is None:
            topology = state.selected_topology or state.analytical_estimates["selected_topology"]
            init_params = dict(state.analytical_estimates.get("initial_parameters", {}))
            return self._tool_action(
                tool_name="generate_geometry",
                tool_inputs={
                    "topology": topology,
                    "center_frequency_hz": state.requirements["center_frequency_hz"],
                    "frequency_min_ghz": state.requirements["frequency_min_ghz"],
                    "frequency_max_ghz": state.requirements["frequency_max_ghz"],
                    "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                    "parameters": init_params,
                },
                decision=f"initialize_geometry:{topology}",
                reason=f"Generate parameterized initial geometry for {topology}.",
                evidence={
                    "source": "analytical_estimate",
                    "selected_topology": topology,
                    "initial_parameters": init_params,
                },
                expected_effect="Create an inspectable baseline candidate ready for validation and EM simulation.",
                uncertainty="Initial analytical dimensions commonly require full-wave tuning once simulated.",
                evaluation_plan=["geometry_valid", "f_res_ghz", "s11_db", "z_real", "z_imag"],
            )

        cand = state.current_candidate

        # 5. Validate current candidate geometry
        if cand.geometry_valid is None:
            return self._tool_action(
                tool_name="validate_geometry",
                tool_inputs={"topology": cand.topology, "parameters": cand.parameters},
                decision=f"validate_geometry:{cand.candidate_id}",
                reason="Verify physical dimensions and manufacturing constraints before simulation.",
                evidence={"candidate_id": cand.candidate_id, "parameters": cand.parameters},
                expected_effect="Catch invalid or out-of-bounds geometry before spending solver budget.",
                uncertainty="Geometric feasibility does not guarantee electromagnetic resonance or matching.",
                evaluation_plan=["geometry_valid", "geometry_errors", "geometry_warnings"],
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
                    return self._tool_action(
                        tool_name="inspect_or_modify_geometry",
                        tool_inputs={"parameter_updates": repairs, "reason": "Repair invalid geometry"},
                        decision=f"repair_geometry:{cand.candidate_id}",
                        reason="Repair invalid geometry parameters observed during validation.",
                        evidence={
                            "candidate_id": cand.candidate_id,
                            "geometry_errors": list(cand.geometry_errors),
                            "proposed_repairs": repairs,
                        },
                        expected_effect="Restore positive, physically valid dimensions and feed bounds.",
                        uncertainty="Repaired dimensions prioritize geometric validity and may need RF retuning.",
                        evaluation_plan=["geometry_valid", "geometry_errors"],
                    )
            return self._stop_action(
                stop_status="stopped_blocked",
                stop_classification="fatal_error",
                reason="Geometry remained invalid: " + "; ".join(cand.geometry_errors),
                evidence={"candidate_id": cand.candidate_id, "geometry_errors": list(cand.geometry_errors)},
                expected_effect="Halt cleanly without simulating invalid geometry.",
                uncertainty="Constraint conflicts prevented valid geometric repair.",
            )

        # 7. Surrogate screening if a fitted surrogate is configured
        surrogate_cap = state.capabilities.get("surrogate")
        if (
            surrogate_cap is not None
            and surrogate_cap.tool_configured
            and not cand.surrogate_prediction
            and "predict_surrogate" in available_tools
        ):
            return self._tool_action(
                tool_name="predict_surrogate",
                tool_inputs={"parameters": cand.parameters},
                decision=f"screen_surrogate:{cand.candidate_id}",
                reason="Screen candidate with surrogate model prior to full-wave simulation.",
                evidence={"candidate_id": cand.candidate_id, "parameters": cand.parameters},
                expected_effect="Estimate candidate performance and predictive uncertainty prior to full-wave solve.",
                uncertainty="Surrogate accuracy depends on training coverage around the current parameters.",
                evaluation_plan=["surrogate_prediction.uncertain", "s11_db", "f_res_ghz"],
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
                        return self._sim_action(
                            state,
                            cand,
                            "Retry failed simulation once.",
                            evidence={
                                "candidate_id": cand.candidate_id,
                                "previous_error": last_tool.error,
                                "consecutive_errors": recent_errors,
                            },
                            uncertainty="Transient solver error may recur if caused by mesh or model setup.",
                        )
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
                return self._sim_action(
                    state,
                    cand,
                    reason,
                    evidence={
                        "candidate_id": cand.candidate_id,
                        "parameters": cand.parameters,
                        "surrogate_prediction": cand.surrogate_prediction or None,
                    },
                    uncertainty=(
                        "Surrogate prediction flagged high uncertainty; true full-wave S11/Zin unknown until simulated."
                        if cand.surrogate_prediction.get("uncertain")
                        else "EM metrics are unverified until full-wave simulation completes."
                    ),
                )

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
            return self._tool_action(
                tool_name="analyze_s11_resonance",
                tool_inputs={
                    "simulation_metrics": cand.simulation_metrics,
                    "center_frequency_hz": state.requirements["center_frequency_hz"],
                    "target_s11_db": state.requirements.get("target_s11_db", -10.0),
                    "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                },
                decision=f"analyze_s11:{cand.candidate_id}",
                reason="Analyze S11 curve, resonance offset, and match bandwidth.",
                evidence=self._candidate_evidence(cand),
                expected_effect="Quantify resonance detuning and return-loss margin against target band.",
                uncertainty="Port-only S11 analysis does not establish radiation efficiency or pattern.",
                evaluation_plan=["analysis.s11.f_res_ghz", "analysis.s11.resonance_error_mhz", "analysis.s11.target_met"],
            )

        if "impedance" not in cand.analysis:
            return self._tool_action(
                tool_name="analyze_impedance_bandwidth",
                tool_inputs={
                    "simulation_metrics": cand.simulation_metrics,
                    "center_frequency_hz": state.requirements["center_frequency_hz"],
                    "target_s11_db": state.requirements.get("target_s11_db", -10.0),
                    "target_impedance_ohm": state.requirements.get("target_impedance_ohm", 50.0),
                },
                decision=f"analyze_impedance:{cand.candidate_id}",
                reason="Analyze input impedance, VSWR, and mismatch failure modes.",
                evidence=self._candidate_evidence(cand),
                expected_effect="Separate resistive vs reactive mismatch and score multi-metric objective.",
                uncertainty="Impedance trends across feed/geometry perturbations remain coupled.",
                evaluation_plan=["analysis.impedance.z_real_ohm", "analysis.impedance.z_imag_ohm", "objective_score"],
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
                    reason = (
                        f"Improvement stalled for {tracker.consecutive_no_improvement} iterations; "
                        "switching strategy to bounded staged optimizer."
                    )
                    return self._tool_action(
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
                        decision=f"switch_to_staged_optimizer:{base_cand.candidate_id}",
                        reason=reason,
                        evidence={
                            "base_candidate": self._candidate_evidence(base_cand),
                            "consecutive_no_improvement": tracker.consecutive_no_improvement,
                            "best_score": tracker.best_score,
                        },
                        expected_effect="Explore coupled parameter combinations with staged search within remaining simulation budget.",
                        uncertainty="Limited remaining budget may stop before global convergence if search landscape is flat or multimodal.",
                        evaluation_plan=["objective_score", "s11_db", "f_res_ghz", "z_real", "z_imag"],
                    )
                if tracker.current_strategy != "exploratory_perturbation":
                    perturbation, p_reason = self._propose_exploratory_perturbation(state, base_cand)
                    if perturbation and not self._would_repeat_candidate(state, base_cand, perturbation):
                        updates = self._merge_reversion_updates(cand, base_cand, perturbation)
                        reason = (
                            f"Improvement stalled for {tracker.consecutive_no_improvement} iterations; "
                            f"switching to bounded exploratory perturbation ({p_reason})."
                        )
                        return self._tool_action(
                            tool_name="inspect_or_modify_geometry",
                            tool_inputs={
                                "parameter_updates": updates,
                                "reason": "Exploratory perturbation after optimization stall",
                            },
                            strategy_update="exploratory_perturbation",
                            decision=f"exploratory_perturbation:{base_cand.candidate_id}->{list(perturbation.keys())}",
                            reason=reason,
                            evidence={
                                "base_candidate": self._candidate_evidence(base_cand),
                                "consecutive_no_improvement": tracker.consecutive_no_improvement,
                                "perturbation": perturbation,
                            },
                            expected_effect="Test an untried neighborhood point around the best candidate to escape local stall.",
                            uncertainty="Exploratory perturbations are unvalidated heuristics and may improve or degrade objective_score.",
                            evaluation_plan=["f_res_ghz", "s11_db", "z_real", "z_imag", "objective_score"],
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

        # 11. Observation-driven parameter adjustment grounded in recorded evidence
        target_ghz = float(state.requirements["center_frequency_hz"]) / 1e9
        f_min = float(state.requirements["frequency_min_ghz"])
        f_max = float(state.requirements["frequency_max_ghz"])
        tol_ghz = (
            self.resonance_tolerance_ghz
            if self.resonance_tolerance_ghz is not None
            else max(0.015, (f_max - f_min) * 0.5)
        )
        ref_cand, reverted, revert_evidence = self._select_reference_candidate(state, cand)
        updates, adjust_decision = self._propose_rf_adjustment(
            state=state,
            cand=ref_cand,
            current_cand=cand,
            reverted_from_worse=reverted,
            revert_evidence=revert_evidence,
            target_ghz=target_ghz,
            tol_ghz=tol_ghz,
            z0=float(state.requirements.get("target_impedance_ohm", 50.0)),
        )

        if updates and not self._would_repeat_candidate(state, ref_cand, updates):
            merged_updates = self._merge_reversion_updates(cand, ref_cand, updates)
            return self._tool_action(
                tool_name="inspect_or_modify_geometry",
                tool_inputs={"parameter_updates": merged_updates, "reason": adjust_decision.reason},
                decision=adjust_decision.decision,
                reason=adjust_decision.reason,
                evidence=adjust_decision.evidence,
                expected_effect=adjust_decision.expected_effect,
                uncertainty=adjust_decision.uncertainty,
                evaluation_plan=adjust_decision.evaluation_plan,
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
            return self._tool_action(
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
                decision=f"fallback_staged_optimizer:{base_cand.candidate_id}",
                reason="Switch to bounded staged optimizer to resolve coupled resonance/matching mismatch.",
                evidence={
                    "base_candidate": self._candidate_evidence(base_cand),
                    "heuristic_status": adjust_decision.reason,
                    "heuristic_uncertainty": adjust_decision.uncertainty,
                },
                expected_effect="Coordinate multi-parameter adjustments within bounded simulation budget.",
                uncertainty="Coupled geometry/feed interactions may remain only partially resolved in limited iterations.",
                evaluation_plan=["objective_score", "s11_db", "f_res_ghz", "z_real", "z_imag"],
            )

        return self._verify_or_stop(
            state,
            stop_status="completed",
            stop_classification="converged_insignificant_improvement",
            stop_reason=(
                "No further non-repeating constructive geometry adjustments available within current policy."
            ),
        )

    @staticmethod
    def _decision_record(
        *,
        decision: str,
        reason: str,
        evidence: dict[str, Any] | None = None,
        expected_effect: str = "",
        uncertainty: str = "",
        evaluation_plan: list[str] | None = None,
    ) -> DecisionRecord:
        return DecisionRecord(
            decision=decision,
            reason=reason,
            evidence=evidence or {},
            expected_effect=expected_effect,
            uncertainty=uncertainty,
            evaluation_plan=evaluation_plan or [],
        )

    @classmethod
    def _tool_action(
        cls,
        *,
        tool_name: str,
        tool_inputs: dict[str, Any],
        decision: str,
        reason: str,
        evidence: dict[str, Any] | None = None,
        expected_effect: str = "",
        uncertainty: str = "",
        evaluation_plan: list[str] | None = None,
        strategy_update: str | None = None,
    ) -> AgentAction:
        return AgentAction(
            kind="call_tool",
            tool_name=tool_name,
            tool_inputs=tool_inputs,
            reason=reason,
            strategy_update=strategy_update,
            decision_record=cls._decision_record(
                decision=decision,
                reason=reason,
                evidence=evidence,
                expected_effect=expected_effect,
                uncertainty=uncertainty,
                evaluation_plan=evaluation_plan,
            ),
        )

    @classmethod
    def _stop_action(
        cls,
        *,
        stop_status: str,
        stop_classification: StopClassification,
        reason: str,
        evidence: dict[str, Any] | None = None,
        expected_effect: str = "",
        uncertainty: str = "",
    ) -> AgentAction:
        return AgentAction(
            kind="stop",
            stop_status=stop_status,  # type: ignore[arg-type]
            stop_classification=stop_classification,
            reason=reason,
            decision_record=cls._decision_record(
                decision=f"stop:{stop_classification}",
                reason=reason,
                evidence=evidence,
                expected_effect=expected_effect or f"Terminate run cleanly with status '{stop_status}'.",
                uncertainty=uncertainty,
                evaluation_plan=["verification_status", "final_report"],
            ),
        )

    @classmethod
    def _sim_action(
        cls,
        state: AntennaTaskState,
        cand: DesignCandidateRecord,
        reason: str,
        *,
        evidence: dict[str, Any] | None = None,
        uncertainty: str = "EM metrics are unverified until full-wave simulation completes.",
    ) -> AgentAction:
        return cls._tool_action(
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
            decision=f"simulate:{cand.candidate_id}",
            reason=reason,
            evidence=evidence or {"candidate_id": cand.candidate_id, "parameters": cand.parameters},
            expected_effect="Measure S11, resonant frequency, complex Zin, and bandwidth from configured solver.",
            uncertainty=uncertainty,
            evaluation_plan=["f_res_ghz", "s11_db", "z_real", "z_imag", "vswr", "bandwidth_mhz"],
        )

    @classmethod
    def _verify_or_stop(
        cls,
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
        best_cand = state.get_candidate(state.optimization_tracker.best_candidate_id) or state.current_candidate
        ev = cls._candidate_evidence(best_cand) if best_cand is not None else {}
        if state.verification_report is None or last_verify_idx < last_state_change_idx:
            return cls._tool_action(
                tool_name="verify_design",
                tool_inputs={},
                decision=f"verify_design:{best_cand.candidate_id if best_cand else 'none'}",
                reason="Independently verify best candidate against task requirements.",
                evidence=ev,
                expected_effect="Produce evidence-classified verification status without conflating mock/estimated and full-wave metrics.",
                uncertainty="Verification scope is limited to metrics actually computed by the active solver.",
                evaluation_plan=["verification_status", "independently_verified"],
            )
        return cls._stop_action(
            stop_status=stop_status,
            stop_classification=stop_classification,
            reason=stop_reason,
            evidence={
                **ev,
                "verification_status": state.verification_status.value,
                "iterations_completed": state.optimization_tracker.iterations_completed,
            },
            expected_effect=f"Finalize artifacts and report with stop_classification='{stop_classification}'.",
            uncertainty=(
                "Design requirements were not fully satisfied before stopping."
                if stop_classification != "requirements_satisfied"
                else "Verification reflects simulated port metrics within configured solver assumptions."
            ),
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
    def _candidate_evidence(cand: DesignCandidateRecord | None) -> dict[str, Any]:
        if cand is None:
            return {}
        ev: dict[str, Any] = {
            "candidate_id": cand.candidate_id,
            "evidence_kind": cand.evidence_kind.value if cand.evidence_kind else "none",
        }
        if cand.simulation_metrics:
            sim = cand.simulation_metrics
            ev["metrics"] = {
                k: sim[k]
                for k in (
                    "f_res_ghz",
                    "s11_db",
                    "target_s11_db_at_center",
                    "z_real",
                    "z_imag",
                    "vswr",
                    "bandwidth_mhz",
                )
                if k in sim and sim[k] is not None
            }
        if cand.objective_score is not None:
            ev["objective_score"] = cand.objective_score
        if cand.objective_evaluation:
            ev["unsatisfied_requirements"] = list(
                cand.objective_evaluation.get("unsatisfied_requirements", [])
            )
            ev["satisfied_requirements"] = list(
                cand.objective_evaluation.get("satisfied_requirements", [])
            )
        return ev

    @staticmethod
    def _select_reference_candidate(
        state: AntennaTaskState, current_cand: DesignCandidateRecord
    ) -> tuple[DesignCandidateRecord, bool, dict[str, Any]]:
        """Return best candidate if current_cand worsened objective vs best, plus evidence."""
        best_id = state.optimization_tracker.best_candidate_id
        best_cand = state.get_candidate(best_id) if best_id else None
        if (
            best_cand is not None
            and best_cand.candidate_id != current_cand.candidate_id
            and best_cand.objective_score is not None
            and current_cand.objective_score is not None
            and current_cand.objective_score > best_cand.objective_score
            and best_cand.simulation_metrics
        ):
            return (
                best_cand,
                True,
                {
                    "worse_candidate_id": current_cand.candidate_id,
                    "worse_objective_score": current_cand.objective_score,
                    "reverted_to_candidate_id": best_cand.candidate_id,
                    "best_objective_score": best_cand.objective_score,
                },
            )
        return current_cand, False, {}

    @staticmethod
    def _merge_reversion_updates(
        current_cand: DesignCandidateRecord,
        base_cand: DesignCandidateRecord,
        updates: dict[str, float],
    ) -> dict[str, float]:
        if current_cand.candidate_id == base_cand.candidate_id:
            return dict(updates)
        merged: dict[str, float] = {}
        for k, v in base_cand.parameters.items():
            cur_v = current_cand.parameters.get(k)
            if cur_v is None or not math.isclose(float(cur_v), float(v), abs_tol=1e-6):
                merged[k] = float(v)
        merged.update(updates)
        return merged

    @staticmethod
    def _recent_parameter_effects(state: AntennaTaskState) -> dict[str, Any]:
        """Summarize observed parameter transitions across simulated candidates."""
        simulated = [
            c for c in list(state.candidate_history)
            if c.simulation_metrics and c.objective_score is not None
        ]
        if (
            state.current_candidate is not None
            and state.current_candidate.simulation_metrics
            and state.current_candidate.objective_score is not None
            and all(c.candidate_id != state.current_candidate.candidate_id for c in simulated)
        ):
            simulated.append(state.current_candidate)

        transitions: list[dict[str, Any]] = []
        regressed_directions: set[tuple[str, int]] = set()
        improved_directions: set[tuple[str, int]] = set()
        for prev, curr in zip(simulated, simulated[1:]):
            changed: dict[str, dict[str, float]] = {}
            for k, v_curr in curr.parameters.items():
                v_prev = prev.parameters.get(k)
                if v_prev is not None and not math.isclose(float(v_prev), float(v_curr), abs_tol=1e-6):
                    changed[k] = {
                        "from": round(float(v_prev), 4),
                        "to": round(float(v_curr), 4),
                        "delta": round(float(v_curr) - float(v_prev), 4),
                    }
            if not changed:
                continue
            delta_score = round(float(curr.objective_score) - float(prev.objective_score), 6)
            improved = delta_score < 0.0
            s11_prev = prev.simulation_metrics.get("s11_db")
            s11_curr = curr.simulation_metrics.get("s11_db")
            delta_s11 = (
                round(float(s11_curr) - float(s11_prev), 4)
                if isinstance(s11_prev, (int, float)) and isinstance(s11_curr, (int, float))
                else None
            )
            f_prev = prev.simulation_metrics.get("f_res_ghz")
            f_curr = curr.simulation_metrics.get("f_res_ghz")
            transitions.append({
                "from_candidate_id": prev.candidate_id,
                "to_candidate_id": curr.candidate_id,
                "changed_parameters": changed,
                "delta_score": delta_score,
                "delta_s11_db": delta_s11,
                "f_res_from_ghz": f_prev,
                "f_res_to_ghz": f_curr,
                "improved": improved,
            })
            derived_keys: set[str] = set()
            if "inset_depth_mm" in changed:
                derived_keys.add("feed_offset_mm")
            if "patch_length_mm" in changed:
                derived_keys.add("ground_length_mm")
            if "patch_width_mm" in changed:
                derived_keys.add("ground_width_mm")
            logical_keys = set(changed.keys()) - derived_keys
            if len(logical_keys) == 1:
                for key, info in changed.items():
                    sign = 1 if info["delta"] > 0 else -1
                    if delta_score > 0.0:
                        regressed_directions.add((key, sign))
                    elif delta_score < 0.0:
                        improved_directions.add((key, sign))
                        regressed_directions.discard((key, sign))

        return {
            "transitions": transitions[-4:],
            "regressed_directions": regressed_directions,
            "improved_directions": improved_directions,
        }

    @staticmethod
    def _propose_exploratory_perturbation(
        state: AntennaTaskState, cand: DesignCandidateRecord
    ) -> tuple[dict[str, float], str]:
        params = cand.parameters
        if "pifa_feed_fraction" in params:
            for delta in (-0.08, 0.08, -0.12, 0.12):
                val = round(max(0.05, min(0.95, params["pifa_feed_fraction"] + delta)), 4)
                if not DeterministicEngineeringPolicy._would_repeat_candidate(
                    state, cand, {"pifa_feed_fraction": val}
                ):
                    return {"pifa_feed_fraction": val}, f"pifa_feed_fraction={val}"
        for key in ("inset_depth_mm", "patch_width_mm"):
            if key in params and params[key] > 0:
                for factor in (0.94, 1.06):
                    val = round(params[key] * factor, 4)
                    upd = (
                        DeterministicEngineeringPolicy._patch_inset_updates(params, val)
                        if key == "inset_depth_mm"
                        else {key: val}
                    )
                    if not DeterministicEngineeringPolicy._would_repeat_candidate(state, cand, upd):
                        return upd, f"{key}={val}"
        for key in ("patch_length_mm", "radiator_length_mm", "wire_length_mm", "dipole_length_mm"):
            if key in params and params[key] > 0:
                for factor in (0.95, 1.05, 0.90, 1.10):
                    val = round(params[key] * factor, 4)
                    if not DeterministicEngineeringPolicy._would_repeat_candidate(state, cand, {key: val}):
                        return {key: val}, f"{key}={val}"
        return {}, ""

    @classmethod
    def _propose_rf_adjustment(
        cls,
        *,
        state: AntennaTaskState,
        cand: DesignCandidateRecord,
        current_cand: DesignCandidateRecord,
        reverted_from_worse: bool,
        revert_evidence: dict[str, Any],
        target_ghz: float,
        tol_ghz: float,
        z0: float,
    ) -> tuple[dict[str, float], DecisionRecord]:
        params = cand.parameters
        s11_info = cand.analysis.get("s11", {})
        imp_info = cand.analysis.get("impedance", {})
        f_res = s11_info.get("f_res_ghz")
        z_real = imp_info.get("z_real_ohm")
        z_imag = imp_info.get("z_imag_ohm")
        history_fx = cls._recent_parameter_effects(state)
        regressed: set[tuple[str, int]] = history_fx["regressed_directions"]
        transitions: list[dict[str, Any]] = history_fx["transitions"]

        base_evidence = cls._candidate_evidence(cand)
        if reverted_from_worse:
            base_evidence["reversion"] = revert_evidence
        if transitions:
            base_evidence["prior_transitions"] = transitions[-2:]

        # Insufficient evidence check
        if f_res is None and z_real is None:
            return (
                {},
                cls._decision_record(
                    decision="no_adjustment:insufficient_evidence",
                    reason="Cannot propose parameter update because f_res_ghz and z_real are missing from candidate analysis.",
                    evidence=base_evidence,
                    expected_effect="Avoid arbitrary geometry changes when core EM metrics are absent.",
                    uncertainty="True resonance frequency and input impedance could not be observed.",
                    evaluation_plan=["f_res_ghz", "z_real", "s11_db"],
                ),
            )

        reverted_note = (
            f" Reverted from worse {current_cand.candidate_id} (score={current_cand.objective_score:.4f}) "
            f"to best {cand.candidate_id} (score={cand.objective_score:.4f})."
            if reverted_from_worse
            else ""
        )

        # 1. Off-resonance -> tune resonant length (with overshoot bisection & regression avoidance)
        if f_res is not None and abs(float(f_res) - target_ghz) > tol_ghz:
            ratio = max(0.75, min(1.35, float(f_res) / target_ghz))
            direction_txt = "below" if float(f_res) < target_ghz else "above"
            action_word = "Decrease" if float(f_res) < target_ghz else "Increase"

            if "pifa_length_scale" in params:
                new_scale = round(max(0.6, min(1.6, params["pifa_length_scale"] * ratio)), 4)
                sign = 1 if new_scale > params["pifa_length_scale"] else -1
                if not math.isclose(new_scale, params["pifa_length_scale"], abs_tol=1e-4) and (
                    ("pifa_length_scale", sign) not in regressed
                ):
                    reason = (
                        f"Resonance ({float(f_res):.3f} GHz) is {direction_txt} target ({target_ghz:.3f} GHz); "
                        f"{action_word.lower()} pifa_length_scale from {params['pifa_length_scale']:.4f} to {new_scale}.{reverted_note}"
                    )
                    return (
                        {"pifa_length_scale": new_scale},
                        cls._decision_record(
                            decision=f"adjust_resonance:pifa_length_scale={new_scale}",
                            reason=reason,
                            evidence=base_evidence,
                            expected_effect=f"Shift resonance frequency toward {target_ghz:.3f} GHz and reduce frequency error.",
                            uncertainty="Scaling assumes approximate inverse proportionality f_res ~ 1/L_eff; feed coupling may also alter impedance.",
                            evaluation_plan=["f_res_ghz", "s11_db", "objective_score"],
                        ),
                    )

            for key in ("radiator_length_mm", "patch_length_mm", "wire_length_mm", "dipole_length_mm"):
                if key in params and params[key] > 0:
                    cur_val = float(params[key])
                    # Check prior transition on the same key for target overshoot
                    new_val = round(cur_val * ratio, 4)
                    overshot = False
                    for tr in reversed(transitions):
                        if tr["to_candidate_id"] == cand.candidate_id and key in tr["changed_parameters"]:
                            f_prev = tr.get("f_res_from_ghz")
                            if isinstance(f_prev, (int, float)) and (
                                (float(f_prev) - target_ghz) * (float(f_res) - target_ghz) < 0
                            ):
                                prev_val = float(tr["changed_parameters"][key]["from"])
                                new_val = round(0.5 * (prev_val + cur_val), 4)
                                overshot = True
                                break
                    sign = 1 if new_val > cur_val else -1
                    if not math.isclose(new_val, cur_val, abs_tol=1e-4) and (
                        overshot or (key, sign) not in regressed
                    ) and not cls._would_repeat_candidate(state, cand, {key: new_val}):
                        reason = (
                            f"Previous {key} step overshot {target_ghz:.3f} GHz (f_res={float(f_res):.3f} GHz); bisect {key} to {new_val:.2f} mm.{reverted_note}"
                            if overshot
                            else f"Resonance ({float(f_res):.3f} GHz) is {direction_txt} target ({target_ghz:.3f} GHz); {action_word.lower()} {key} from {cur_val:.2f} to {new_val:.2f} mm.{reverted_note}"
                        )
                        return (
                            {key: new_val},
                            cls._decision_record(
                                decision=f"adjust_resonance:{key}={new_val}",
                                reason=reason,
                                evidence=base_evidence,
                                expected_effect=f"Move resonance closer to {target_ghz:.3f} GHz with guided length adjustment.",
                                uncertainty="Fringing fields, dielectric dispersion, and probe reactance coupling make resonance shifts approximate rather than exact.",
                                evaluation_plan=["f_res_ghz", "s11_db", "z_real", "objective_score"],
                            ),
                        )

        # 2. Resonance near target (or length exhausted): prioritize matching parameters over changing resonant length
        if z_real is not None:
            if "pifa_feed_fraction" in params:
                cur = float(params["pifa_feed_fraction"])
                pref_dir = -1 if float(z_real) > z0 else 1
                candidate_steps = [pref_dir * 0.05, pref_dir * 0.025, -pref_dir * 0.05]
                for step in candidate_steps:
                    sign = 1 if step > 0 else -1
                    if (
                        sign != pref_dir
                        and ("pifa_feed_fraction", pref_dir) not in regressed
                    ):
                        continue
                    if ("pifa_feed_fraction", sign) in regressed:
                        continue
                    new_frac = round(max(0.05, min(0.95, cur + step)), 4)
                    if not math.isclose(new_frac, cur, abs_tol=1e-4) and not cls._would_repeat_candidate(
                        state, cand, {"pifa_feed_fraction": new_frac}
                    ):
                        alt_note = " (avoiding previously regressive direction)" if sign != pref_dir else ""
                        reason = (
                            f"Resonance is near target while impedance Re(Z)={float(z_real):.1f} ohm vs {z0:.0f} ohm; "
                            f"adjust pifa_feed_fraction from {cur:.4f} to {new_frac:.4f}{alt_note}.{reverted_note}"
                        )
                        return (
                            {"pifa_feed_fraction": new_frac},
                            cls._decision_record(
                                decision=f"adjust_matching:pifa_feed_fraction={new_frac}",
                                reason=reason,
                                evidence=base_evidence,
                                expected_effect=f"Shift input resistance toward {z0:.0f} ohm and deepen S11 without disturbing target resonance length.",
                                uncertainty="Feed relocation also shifts input reactance and can slightly detune resonance depending on short-wall coupling.",
                                evaluation_plan=["z_real", "z_imag", "s11_db", "vswr", "objective_score"],
                            ),
                        )

            if "inset_depth_mm" in params and "patch_length_mm" in params:
                cur = float(params["inset_depth_mm"])
                max_inset = float(params["patch_length_mm"]) * 0.45
                pref_dir = 1 if float(z_real) > z0 else -1
                for step in (pref_dir * 1.0, pref_dir * 0.5, -pref_dir * 1.0):
                    sign = 1 if step > 0 else -1
                    pref_val = round(max(0.5, min(max_inset, cur + pref_dir * 1.0)), 4)
                    if (
                        sign != pref_dir
                        and ("inset_depth_mm", pref_dir) not in regressed
                        and not cls._would_repeat_candidate(
                            state, cand, cls._patch_inset_updates(params, pref_val)
                        )
                    ):
                        continue
                    if ("inset_depth_mm", sign) in regressed:
                        continue
                    new_inset = round(max(0.5, min(max_inset, cur + step)), 4)
                    inset_upd = cls._patch_inset_updates(params, new_inset)
                    if not math.isclose(new_inset, cur, abs_tol=1e-4) and not cls._would_repeat_candidate(
                        state, cand, inset_upd
                    ):
                        alt_note = " (pivoting away from previously regressive direction)" if sign != pref_dir else ""
                        reason = (
                            f"Resonance is near target while Re(Z)={float(z_real):.1f} ohm (Im(Z)={float(z_imag or 0.0):.1f} ohm) vs {z0:.0f} ohm; "
                            f"adjust inset_depth_mm from {cur:.2f} to {new_inset:.2f} mm{alt_note}.{reverted_note}"
                        )
                        return (
                            inset_upd,
                            cls._decision_record(
                                decision=f"adjust_matching:inset_depth_mm={new_inset}",
                                reason=reason,
                                evidence=base_evidence,
                                expected_effect=f"Move feed offset toward a better {z0:.0f} ohm match and lower S11 while holding patch_length_mm fixed.",
                                uncertainty="Patch input impedance varies nonlinearly with feed position and probe inductance; resonance may shift slightly.",
                                evaluation_plan=["s11_db", "z_real", "z_imag", "vswr", "objective_score"],
                            ),
                        )

                # Secondary matching lever for patch if primary inset direction regressed or saturated
                if "patch_width_mm" in params and float(params["patch_width_mm"]) > 0:
                    cur_w = float(params["patch_width_mm"])
                    w_factor = 0.95 if float(z_real) > z0 else 1.05
                    new_w = round(cur_w * w_factor, 4)
                    w_sign = 1 if w_factor > 1.0 else -1
                    if ("patch_width_mm", w_sign) not in regressed and not cls._would_repeat_candidate(
                        state, cand, {"patch_width_mm": new_w}
                    ):
                        reason = (
                            f"Primary feed inset adjustments were exhausted or regressed; adjust secondary matching width patch_width_mm "
                            f"from {cur_w:.2f} to {new_w:.2f} mm (Re(Z)={float(z_real):.1f} ohm vs {z0:.0f} ohm).{reverted_note}"
                        )
                        return (
                            {"patch_width_mm": new_w},
                            cls._decision_record(
                                decision=f"adjust_matching:patch_width_mm={new_w}",
                                reason=reason,
                                evidence=base_evidence,
                                expected_effect="Adjust radiating-edge conductance and bandwidth toward improved impedance matching.",
                                uncertainty="Changing patch width alters effective permittivity slightly and may shift resonance and bandwidth simultaneously.",
                                evaluation_plan=["s11_db", "z_real", "f_res_ghz", "bandwidth_mhz", "objective_score"],
                            ),
                        )

            if "feed_offset_mm" in params and "radiator_length_mm" in params:
                cur = float(params["feed_offset_mm"])
                rad_len = float(params["radiator_length_mm"])
                pref_dir = -1 if float(z_real) > z0 else 1
                for step in (pref_dir * 0.5, -pref_dir * 0.5):
                    sign = 1 if step > 0 else -1
                    if sign != pref_dir and ("feed_offset_mm", pref_dir) not in regressed:
                        continue
                    if ("feed_offset_mm", sign) in regressed:
                        continue
                    new_off = round(max(0.5, min(rad_len * 0.9, cur + step)), 4)
                    if not math.isclose(new_off, cur, abs_tol=1e-4) and not cls._would_repeat_candidate(
                        state, cand, {"feed_offset_mm": new_off}
                    ):
                        reason = (
                            f"Impedance Re(Z)={float(z_real):.1f} ohm vs {z0:.0f} ohm; "
                            f"adjust feed_offset_mm from {cur:.2f} to {new_off:.2f} mm.{reverted_note}"
                        )
                        return (
                            {"feed_offset_mm": new_off},
                            cls._decision_record(
                                decision=f"adjust_matching:feed_offset_mm={new_off}",
                                reason=reason,
                                evidence=base_evidence,
                                expected_effect=f"Adjust feed spacing relative to short wall to move input resistance toward {z0:.0f} ohm.",
                                uncertainty="Feed offset shifts both resistive and reactive components and may perturb resonance.",
                                evaluation_plan=["z_real", "z_imag", "s11_db", "objective_score"],
                            ),
                        )

        return (
            {},
            cls._decision_record(
                decision="no_adjustment:exhausted_non_repeating_moves",
                reason="No non-repeating, non-regressive parameter adjustment identified under current evidence.",
                evidence=base_evidence,
                expected_effect="Avoid repeating previously failed or worsening geometry edits.",
                uncertainty="Missing z_real or coupled resonance-matching trade-offs may require multi-parameter search.",
                evaluation_plan=["objective_score", "verification_status"],
            ),
        )

    @staticmethod
    def _patch_inset_updates(params: dict[str, float], new_inset: float) -> dict[str, float]:
        upd = {"inset_depth_mm": float(new_inset)}
        if "feed_offset_mm" in params:
            upd["feed_offset_mm"] = float(new_inset)
        return upd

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
