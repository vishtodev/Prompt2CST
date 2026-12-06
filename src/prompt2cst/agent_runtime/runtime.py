"""Core Antenna Agent Runtime: execution loop, adaptive optimization tracking, checkpoints, and reporting."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal

from ..surrogate import AntennaSurrogate
from .objective import evaluate_candidate_objective
from .policy import DecisionPolicy, DeterministicEngineeringPolicy
from .state import (
    CHECKPOINT_FILENAME,
    EVALUATION_FILENAME,
    TRACE_FILENAME,
    AgentAction,
    AgentBudget,
    AntennaTaskState,
    DecisionRecord,
    DesignCandidateRecord,
    EvaluationSummary,
    EvidenceKind,
    ExecutionTraceEntry,
    OptimizationConfig,
    OptimizationIterationRecord,
    ToolExecutionRecord,
    VerificationReport,
    load_task_checkpoint,
    save_task_checkpoint,
)
from .tools import (
    ToolContext,
    ToolRegistry,
    ToolResult,
    build_default_registry,
    find_solver_evidence_candidates,
    probe_capabilities,
)

logger = logging.getLogger(__name__)


class WorkspaceProtectedError(FileExistsError):
    """Raised when a new task would overwrite a workspace holding real solver evidence."""


def ensure_workspace_writable(workspace_dir: str | Path) -> None:
    """Refuse new tasks in workspaces whose candidates contain real solver artifacts.

    Validated baselines (e.g. frozen openEMS candidates) live in such workspaces; a
    fresh task would truncate their trace/checkpoint and reuse candidate IDs.
    """
    protected = find_solver_evidence_candidates(workspace_dir)
    if protected:
        names = ", ".join(p.name for p in protected)
        raise WorkspaceProtectedError(
            f"Workspace {Path(workspace_dir).resolve()} contains solver evidence in candidates "
            f"[{names}]; refusing to start a new task there. Use a fresh workspace directory."
        )


class AntennaAgentRuntime:
    """Autonomous, observation-driven runtime for antenna-design tasks."""

    def __init__(
        self,
        workspace_dir: str | Path,
        *,
        registry: ToolRegistry | None = None,
        policy: DecisionPolicy | None = None,
        solver_mode: Literal["auto", "openems", "cst", "mock", "none"] = "auto",
        cst_project_path: str | None = None,
        surrogate: AntennaSurrogate | None = None,
        custom_runner: Any | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir).resolve()
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.registry = registry or build_default_registry()
        self.policy = policy or DeterministicEngineeringPolicy()
        self.solver_mode = solver_mode
        self.cst_project_path = cst_project_path
        self.surrogate = surrogate
        self.custom_runner = custom_runner

    def create_task(
        self,
        request: str,
        *,
        spec: dict[str, Any] | None = None,
        max_steps: int = 30,
        max_simulations: int = 10,
        max_iterations: int = 10,
        patience: int = 3,
        min_improvement: float = 0.01,
        max_strategy_switches: int = 2,
        optimization_config: OptimizationConfig | None = None,
    ) -> AntennaTaskState:
        """Create and checkpoint a new antenna design task."""
        ensure_workspace_writable(self.workspace_dir)
        opt_cfg = optimization_config or OptimizationConfig(
            max_iterations=max_iterations,
            max_simulations=max_simulations,
            patience=patience,
            min_improvement=min_improvement,
            max_strategy_switches=max_strategy_switches,
        )
        caps = probe_capabilities(
            solver_mode=self.solver_mode,
            cst_project_path=self.cst_project_path,
            custom_runner=self.custom_runner,
            surrogate=self.surrogate,
        )
        state = AntennaTaskState(
            original_request=request.strip(),
            spec=spec,
            solver_mode=self.solver_mode,
            design_plan=[
                "Parse and validate RF design specification",
                "Evaluate analytical sizing and candidate topology",
                "Generate and validate parameterized antenna geometry",
                "Screen with surrogate (if fitted) and run EM solver (if available)",
                "Analyze S11, resonance, impedance, and revise geometry adaptively",
                "Independently verify best candidate against requirements and constraints",
            ],
            budget=AgentBudget(max_steps=max_steps, max_simulations=opt_cfg.max_simulations),
            optimization_config=opt_cfg,
            capabilities=caps,
            status="created",
        )
        state.append_log(
            f"Task {state.task_id} created (solver_mode={self.solver_mode}, "
            f"max_sims={opt_cfg.max_simulations}, max_iters={opt_cfg.max_iterations}, "
            f"patience={opt_cfg.patience}, min_improvement={opt_cfg.min_improvement})."
        )
        trace_path = self.workspace_dir / TRACE_FILENAME
        trace_path.write_text("", encoding="utf-8")
        save_task_checkpoint(self.workspace_dir, state)
        return state

    def _append_trace_entry(self, entry: ExecutionTraceEntry) -> Path:
        trace_path = self.workspace_dir / TRACE_FILENAME
        trace_path.parent.mkdir(parents=True, exist_ok=True)
        with trace_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry.model_dump(mode="json"), sort_keys=True) + "\n")
        return trace_path

    @staticmethod
    def _summarize_observation(
        tool_name: str, result: ToolResult, state: AntennaTaskState
    ) -> str:
        if result.status != "success":
            return f"{result.status}: {result.error or 'no detail'}"
        out = result.output
        if tool_name == "parse_requirements":
            req = out.get("requirements", {})
            f_ghz = float(req.get("center_frequency_hz", 0.0)) / 1e9
            return (
                f"Parsed frequency={f_ghz:.3f} GHz, target S11<={req.get('target_s11_db')} dB, "
                f"topologies={req.get('candidate_topologies', [])}"
            )
        if tool_name == "validate_spec":
            return f"valid={out.get('valid')}, errors={len(out.get('errors', []))}"
        if tool_name == "analytical_calculations":
            return (
                f"selected={out.get('selected_topology')}, "
                f"lambda={out.get('wavelength_mm')} mm"
            )
        if tool_name in {"generate_geometry", "inspect_or_modify_geometry"}:
            return f"candidate={out.get('candidate_id')}, topology={out.get('topology')}"
        if tool_name == "validate_geometry":
            return f"valid={out.get('valid')}, warnings={len(out.get('warnings', []))}"
        if tool_name == "run_em_simulation":
            m = out.get("metrics", {})
            return (
                f"evidence={out.get('evidence_kind')}, "
                f"f_res={m.get('f_res_ghz')} GHz, s11={m.get('s11_db')} dB, "
                f"Zin={m.get('z_real')}{float(m.get('z_imag', 0.0)):+.2f}j ohm"
            )
        if tool_name == "analyze_s11_resonance":
            return (
                f"f_res={out.get('f_res_ghz')} GHz, "
                f"err={out.get('resonance_error_mhz')} MHz, "
                f"s11={out.get('s11_db')} dB, target_met={out.get('target_met')}"
            )
        if tool_name == "analyze_impedance_bandwidth":
            diags = [
                str(d.get("failure_mode"))
                for d in out.get("diagnoses", [])
                if isinstance(d, dict) and d.get("failure_mode")
            ]
            score = state.current_candidate.objective_score if state.current_candidate else None
            return (
                f"Z_err={out.get('impedance_error_ohm')} ohm, vswr={out.get('vswr')}, "
                f"bw={out.get('bandwidth_mhz')} MHz, diagnoses={diags}, score={score}"
            )
        if tool_name == "verify_design":
            rep = out.get("report", {})
            return f"status={rep.get('status')}, simulated_verified={rep.get('simulated_verified')}"
        return f"Executed {tool_name} successfully."

    def save_checkpoint(self, state: AntennaTaskState) -> Path:
        return save_task_checkpoint(self.workspace_dir, state)

    def load_checkpoint(self) -> AntennaTaskState:
        return load_task_checkpoint(self.workspace_dir)

    def _context(self, state: AntennaTaskState) -> ToolContext:
        return ToolContext(
            workspace_dir=self.workspace_dir,
            state=state,
            solver_mode=self.solver_mode,
            cst_project_path=self.cst_project_path,
            surrogate=self.surrogate,
            custom_runner=self.custom_runner,
        )

    @staticmethod
    def _ensure_decision_record(
        action: AgentAction, state: AntennaTaskState
    ) -> DecisionRecord:
        if action.decision_record is not None:
            return action.decision_record
        cand = state.current_candidate
        evidence: dict[str, Any] = {}
        if cand is not None:
            evidence["candidate_id"] = cand.candidate_id
            if cand.simulation_metrics:
                evidence["simulation_metrics"] = {
                    k: cand.simulation_metrics[k]
                    for k in ("f_res_ghz", "s11_db", "z_real", "z_imag", "vswr", "bandwidth_mhz")
                    if k in cand.simulation_metrics
                }
            if cand.objective_score is not None:
                evidence["objective_score"] = cand.objective_score
        return DecisionRecord(
            decision=(
                f"stop:{action.stop_classification or action.stop_status or 'completed'}"
                if action.kind == "stop"
                else f"call:{action.tool_name or 'unknown'}"
            ),
            reason=action.reason,
            evidence=evidence,
            expected_effect="Advance task workflow according to policy output.",
            uncertainty="Custom policy omitted structured decision metadata.",
            evaluation_plan=["tool_status", "objective_score", "verification_status"],
        )

    def step(self, state: AntennaTaskState) -> AntennaTaskState:
        """Execute one observation-driven step of the agent loop."""
        if state.is_terminal():
            return state

        state.status = "running"

        # 1. Refresh capability awareness (preserving past execution facts)
        fresh_caps = probe_capabilities(
            solver_mode=self.solver_mode,
            cst_project_path=self.cst_project_path,
            custom_runner=self.custom_runner,
            surrogate=self.surrogate,
        )
        for name, cap in fresh_caps.items():
            prev = state.capabilities.get(name)
            if prev:
                cap.simulation_executed = prev.simulation_executed
                cap.results_parsed = prev.results_parsed
                cap.independently_verified = prev.independently_verified
        state.capabilities = fresh_caps

        # 2. Decide next action from current observations
        action = self.policy.decide_next_action(state, self.registry.list_tools())
        decision_rec = self._ensure_decision_record(action, state)
        if action.decision_record is None:
            action = action.model_copy(update={"decision_record": decision_rec})

        if action.strategy_update:
            state.optimization_tracker.current_strategy = action.strategy_update
            state.optimization_tracker.strategy_switches_used += 1
            state.optimization_tracker.consecutive_no_improvement = 0
            state.append_log(
                f"Switched optimization strategy to '{action.strategy_update}' "
                f"(switch {state.optimization_tracker.strategy_switches_used}/"
                f"{state.optimization_config.max_strategy_switches})."
            )

        if action.kind == "stop":
            state.status = action.stop_status or "completed"
            state.stop_reason = action.reason
            if action.stop_classification is not None:
                state.optimization_tracker.stop_classification = action.stop_classification
            elif state.status == "stopped_budget":
                state.optimization_tracker.stop_classification = "budget_exhausted"
            elif state.status in {"stopped_blocked", "failed"}:
                state.optimization_tracker.stop_classification = "fatal_error"
            else:
                state.optimization_tracker.stop_classification = "requirements_satisfied"
            state.append_log(
                f"Stopping ({state.status} / {state.optimization_tracker.stop_classification}): "
                f"{action.reason}"
            )
            self._finalize_report(state)
            self._append_trace_entry(
                ExecutionTraceEntry(
                    step=state.budget.steps_used,
                    action_kind="stop",
                    decision_reason=action.reason,
                    decision_record=decision_rec,
                    tool_name=None,
                    tool_status="stopped",
                    candidate_id=state.current_candidate.candidate_id if state.current_candidate else None,
                    objective_score=state.optimization_tracker.best_score,
                    stop_classification=state.optimization_tracker.stop_classification,
                    evidence_kind=(
                        state.current_candidate.evidence_kind.value
                        if state.current_candidate and state.current_candidate.evidence_kind
                        else "none"
                    ),
                    observation_summary=f"status={state.status}; {action.reason}",
                )
            )
            self.save_checkpoint(state)
            return state

        if not action.tool_name:
            state.status = "failed"
            state.stop_reason = "Policy returned call_tool without tool_name."
            state.optimization_tracker.stop_classification = "fatal_error"
            state.append_log(state.stop_reason)
            self._finalize_report(state)
            self.save_checkpoint(state)
            return state

        # 3-5. Select, validate, and execute tool
        state.budget.steps_used += 1
        step_num = state.budget.steps_used
        state.append_log(f"Step {step_num}: calling {action.tool_name} — {action.reason}")
        result = self.registry.invoke(
            action.tool_name, action.tool_inputs, self._context(state)
        )

        # 6. Record tool execution
        record = ToolExecutionRecord(
            step=step_num,
            tool_name=action.tool_name,
            reason=action.reason,
            decision_record=decision_rec,
            inputs=action.tool_inputs,
            status=result.status,
            output=result.output,
            error=result.error,
            duration_seconds=result.duration_seconds,
        )
        state.tool_history.append(record)

        # 7. Update task state from tool result
        self._apply_tool_result(state, action, result)

        # 8. Append structured JSONL trace record & checkpoint
        cand_after = state.current_candidate
        self._append_trace_entry(
            ExecutionTraceEntry(
                step=step_num,
                action_kind="call_tool",
                decision_reason=action.reason,
                decision_record=decision_rec,
                tool_name=action.tool_name,
                tool_status=result.status,
                duration_seconds=result.duration_seconds,
                candidate_id=cand_after.candidate_id if cand_after else None,
                objective_score=cand_after.objective_score if cand_after else None,
                stop_classification=state.optimization_tracker.stop_classification,
                evidence_kind=(
                    cand_after.evidence_kind.value
                    if cand_after and cand_after.evidence_kind
                    else "none"
                ),
                observation_summary=self._summarize_observation(
                    action.tool_name, result, state
                ),
                inputs=action.tool_inputs,
            )
        )
        self.save_checkpoint(state)
        return state

    def run(
        self,
        request_or_state: str | AntennaTaskState,
        *,
        spec: dict[str, Any] | None = None,
        max_steps: int = 30,
        max_simulations: int = 10,
        max_iterations: int = 10,
        patience: int = 3,
        min_improvement: float = 0.01,
        max_strategy_switches: int = 2,
        optimization_config: OptimizationConfig | None = None,
    ) -> AntennaTaskState:
        """Execute the agent loop until a terminal condition is reached."""
        if isinstance(request_or_state, str):
            state = self.create_task(
                request_or_state,
                spec=spec,
                max_steps=max_steps,
                max_simulations=max_simulations,
                max_iterations=max_iterations,
                patience=patience,
                min_improvement=min_improvement,
                max_strategy_switches=max_strategy_switches,
                optimization_config=optimization_config,
            )
        else:
            state = request_or_state

        while not state.is_terminal():
            state = self.step(state)
        return state

    def resume(
        self,
        *,
        additional_steps: int = 0,
        additional_simulations: int = 0,
        additional_iterations: int = 0,
    ) -> AntennaTaskState:
        """Load saved checkpoint and resume execution without losing prior work."""
        state = self.load_checkpoint()
        if additional_steps > 0:
            state.budget.max_steps += additional_steps
        if additional_simulations > 0:
            state.budget.max_simulations += additional_simulations
            state.optimization_config.max_simulations += additional_simulations
        if additional_iterations > 0:
            state.optimization_config.max_iterations += additional_iterations
        if state.status in {"stopped_budget", "stopped_blocked", "failed"} and (
            additional_steps > 0 or additional_simulations > 0 or additional_iterations > 0
        ):
            state.status = "running"
            state.stop_reason = None
            state.optimization_tracker.stop_classification = "not_stopped"
        state.append_log(
            f"Resumed task {state.task_id} at checkpoint v{state.checkpoint_version} "
            f"(remaining_steps={state.budget.remaining_steps}, "
            f"remaining_sims={state.budget.remaining_simulations})."
        )
        return self.run(state)

    def _apply_tool_result(
        self, state: AntennaTaskState, action: AgentAction, result: ToolResult
    ) -> None:
        if action.tool_name == "run_em_simulation" and result.status in {"success", "error"}:
            state.budget.simulation_attempts += 1
            state.budget.simulations_used += 1
            state.optimization_tracker.simulation_attempts += 1

        if result.status != "success":
            state.append_log(
                f"Tool {action.tool_name} ended with status={result.status}: {result.error}"
            )
            return

        out = result.output
        name = action.tool_name

        if name == "parse_requirements":
            state.requirements = dict(out["requirements"])
            if out.get("family_evidence"):
                state.requirements["family_evidence"] = out["family_evidence"]

        elif name == "validate_spec":
            state.requirements_valid = bool(out["valid"])
            state.requirement_errors = list(out.get("errors", []))
            for w in out.get("warnings", []):
                state.append_log(f"Spec warning: {w}")

        elif name == "analytical_calculations":
            state.analytical_estimates = dict(out)
            state.selected_topology = out["selected_topology"]

        elif name == "generate_geometry":
            if state.current_candidate is not None:
                state.archive_current_candidate()
            state.current_candidate = DesignCandidateRecord(
                candidate_id=out["candidate_id"],
                iteration=len(state.candidate_history) + 1,
                topology=out["topology"],
                parameters=dict(out["parameters"]),
                project_dir=out.get("project_dir"),
                project_sha256=out.get("project_sha256"),
                design_ir_summary=dict(out.get("design_ir_summary", {})),
                evidence_kind=EvidenceKind.ANALYTICAL_ESTIMATE,
                decision_record=action.decision_record,
            )
            state.archive_current_candidate()

        elif name == "inspect_or_modify_geometry":
            if state.current_candidate is not None:
                state.archive_current_candidate()
            state.current_candidate = DesignCandidateRecord(
                candidate_id=out["candidate_id"],
                iteration=len(state.candidate_history) + 1,
                topology=out["topology"],
                parameters=dict(out["parameters"]),
                project_dir=out.get("project_dir"),
                project_sha256=out.get("project_sha256"),
                decision_record=action.decision_record,
                notes=[action.reason] if action.reason else [],
            )
            state.archive_current_candidate()

        elif name == "validate_geometry":
            if state.current_candidate is not None:
                state.current_candidate.geometry_valid = bool(out["valid"])
                state.current_candidate.geometry_errors = list(out.get("errors", []))
                state.current_candidate.geometry_warnings = list(out.get("warnings", []))
                state.archive_current_candidate()

        elif name == "predict_surrogate":
            if state.current_candidate is not None:
                state.current_candidate.surrogate_prediction = dict(out)
                if state.current_candidate.evidence_kind is None:
                    state.current_candidate.evidence_kind = EvidenceKind.SURROGATE_PREDICTION
                state.archive_current_candidate()

        elif name == "run_em_simulation":
            state.budget.successful_simulations += 1
            state.optimization_tracker.successful_simulations += 1
            ev_kind = EvidenceKind(out["evidence_kind"])
            metrics = dict(out["metrics"])
            if state.current_candidate is not None:
                state.current_candidate.evidence_kind = ev_kind
                state.current_candidate.simulation_metrics = metrics
                state.archive_current_candidate()
            state.simulation_results.append(
                {
                    "candidate_id": state.current_candidate.candidate_id if state.current_candidate else None,
                    "evidence_kind": ev_kind.value,
                    "parameters": dict(state.current_candidate.parameters) if state.current_candidate else {},
                    "metrics": metrics,
                }
            )
            self._mark_capability_executed(state, ev_kind, parsed=False)

        elif name == "analyze_s11_resonance":
            if state.current_candidate is not None:
                state.current_candidate.analysis["s11"] = dict(out)
                state.archive_current_candidate()
                if state.current_candidate.evidence_kind in {
                    EvidenceKind.OPENEMS_FDTD,
                    EvidenceKind.CST_SIMULATION,
                    EvidenceKind.MOCK_SIMULATION,
                }:
                    self._mark_capability_executed(
                        state, state.current_candidate.evidence_kind, parsed=True
                    )

        elif name == "analyze_impedance_bandwidth":
            if state.current_candidate is not None:
                state.current_candidate.analysis["impedance"] = dict(out)
                self._record_optimization_iteration(state, state.current_candidate)
                state.archive_current_candidate()

        elif name == "analyze_gain_efficiency":
            if state.current_candidate is not None:
                state.current_candidate.analysis["gain_efficiency"] = dict(out)
                state.archive_current_candidate()

        elif name == "run_optimizer":
            sims_used = max(1, int(out.get("total_simulations", 1)))
            state.budget.simulation_attempts += sims_used
            state.budget.simulations_used += sims_used
            state.budget.successful_simulations += sims_used
            state.optimization_tracker.simulation_attempts += sims_used
            state.optimization_tracker.successful_simulations += sims_used
            ev_kind = EvidenceKind(out["evidence_kind"])
            if state.current_candidate is not None:
                state.archive_current_candidate()
            iter_idx = len(state.candidate_history) + 1
            state.current_candidate = DesignCandidateRecord(
                candidate_id=f"cand_{iter_idx:03d}",
                iteration=iter_idx,
                topology=state.selected_topology or (state.current_candidate.topology if state.current_candidate else "unknown"),
                parameters=dict(out["best_parameters"]),
                geometry_valid=True,
                evidence_kind=ev_kind,
                simulation_metrics=dict(out["final_metrics"]),
                decision_record=action.decision_record,
                notes=["Generated by OptimizationPipeline"],
            )
            self._record_optimization_iteration(state, state.current_candidate)
            state.archive_current_candidate()
            state.simulation_results.append(
                {
                    "candidate_id": state.current_candidate.candidate_id,
                    "evidence_kind": ev_kind.value,
                    "parameters": dict(out["best_parameters"]),
                    "metrics": dict(out["final_metrics"]),
                }
            )
            self._mark_capability_executed(state, ev_kind, parsed=True)

        elif name == "verify_design":
            rep = VerificationReport.model_validate(out["report"])
            state.verification_report = rep
            state.verification_status = rep.status
            if rep.simulated_verified and rep.evidence_kind is not None:
                self._mark_capability_executed(state, rep.evidence_kind, parsed=True, verified=True)

    def _record_optimization_iteration(
        self, state: AntennaTaskState, cand: DesignCandidateRecord
    ) -> None:
        """Score a simulated candidate and update adaptive optimization tracking."""
        tracker = state.optimization_tracker
        if any(rec.candidate_id == cand.candidate_id for rec in tracker.history):
            return

        evaluation = evaluate_candidate_objective(cand, state.requirements)
        cand.objective_score = evaluation.score
        cand.objective_evaluation = evaluation.model_dump(mode="json")

        prev_best = tracker.best_score
        improvement: float | None = None
        meaningful = False

        if evaluation.feasible:
            if prev_best is None:
                meaningful = True
                tracker.best_score = evaluation.score
                tracker.best_candidate_id = cand.candidate_id
                tracker.consecutive_no_improvement = 0
            else:
                improvement = round(prev_best - evaluation.score, 6)
                meaningful = improvement >= state.optimization_config.min_improvement
                if evaluation.score < prev_best:
                    tracker.best_score = evaluation.score
                    tracker.best_candidate_id = cand.candidate_id
                if meaningful:
                    tracker.consecutive_no_improvement = 0
                else:
                    tracker.consecutive_no_improvement += 1
        else:
            improvement = 0.0
            meaningful = False
            tracker.consecutive_no_improvement += 1

        tracker.iterations_completed += 1
        tracker.history.append(
            OptimizationIterationRecord(
                iteration=tracker.iterations_completed,
                candidate_id=cand.candidate_id,
                strategy=tracker.current_strategy,
                objective_score=evaluation.score,
                improvement=improvement,
                meaningful_improvement=meaningful,
                requirements_satisfied=evaluation.all_requirements_satisfied,
                feasible=evaluation.feasible,
                satisfied_requirements=evaluation.satisfied_requirements,
                unsatisfied_requirements=evaluation.unsatisfied_requirements,
                missing_metrics=evaluation.missing_metrics,
            )
        )
        state.append_log(
            f"Optimization iteration {tracker.iterations_completed} ({cand.candidate_id}): "
            f"score={evaluation.score:.4f}, improvement={improvement}, "
            f"meaningful={meaningful}, stall={tracker.consecutive_no_improvement}/"
            f"{state.optimization_config.patience}."
        )

    @staticmethod
    def _mark_capability_executed(
        state: AntennaTaskState,
        ev_kind: EvidenceKind,
        *,
        parsed: bool = False,
        verified: bool = False,
    ) -> None:
        key = (
            "openems"
            if ev_kind == EvidenceKind.OPENEMS_FDTD
            else "cst"
            if ev_kind == EvidenceKind.CST_SIMULATION
            else "mock_runner"
            if ev_kind == EvidenceKind.MOCK_SIMULATION
            else None
        )
        if key and key in state.capabilities:
            cap = state.capabilities[key]
            cap.simulation_executed = True
            if parsed:
                cap.results_parsed = True
            if verified:
                cap.independently_verified = True

    def _finalize_report(self, state: AntennaTaskState) -> None:
        tracker = state.optimization_tracker
        best_cand = state.get_candidate(tracker.best_candidate_id) or state.current_candidate
        ver = state.verification_report

        satisfied: list[str] = []
        unsatisfied: list[str] = []
        unavailable: list[str] = []
        if best_cand and best_cand.objective_evaluation:
            ev = best_cand.objective_evaluation
            satisfied = list(ev.get("satisfied_requirements", []))
            unsatisfied = list(ev.get("unsatisfied_requirements", []))
            unavailable = list(ev.get("unavailable_requirements", []))
        elif ver is not None:
            for chk in ver.checks:
                if chk.passed is True:
                    satisfied.append(chk.name)
                elif chk.passed is False:
                    unsatisfied.append(chk.name)
                else:
                    unavailable.append(chk.name)

        ev_kind = best_cand.evidence_kind.value if best_cand and best_cand.evidence_kind else "none"
        sim_verified = bool(ver.simulated_verified) if ver is not None else False

        lines = [
            f"# Prompt2CST Antenna Agent Report ({state.task_id})",
            "",
            f"- **Request:** {state.original_request}",
            f"- **Status:** `{state.status}`",
            f"- **Stopping Classification:** `{tracker.stop_classification}`",
            f"- **Stopping Reason:** {state.stop_reason or ''}",
            f"- **Topology:** `{state.selected_topology or 'unspecified'}`",
            f"- **Best Candidate:** `{best_cand.candidate_id if best_cand else 'none'}`",
            f"- **Best Objective Score:** `{tracker.best_score if tracker.best_score is not None else 'n/a'}`",
            f"- **Simulations Attempted / Successful:** {tracker.simulation_attempts} attempted, {tracker.successful_simulations} successful (budget {state.budget.max_simulations})",
            f"- **Optimization Iterations:** {tracker.iterations_completed}/{state.optimization_config.max_iterations}",
            f"- **Evidence Kind:** `{ev_kind}`",
            f"- **Independently Verified (Full-Wave EM):** `{sim_verified}` (`{state.verification_status.value}`)",
            f"- **Satisfied Specifications:** `{satisfied}`",
            f"- **Unsatisfied Specifications:** `{unsatisfied}`",
            f"- **Unavailable / Port-Only Metrics:** `{unavailable}`",
            "",
        ]
        if best_cand is not None:
            lines.extend(
                [
                    "## Best Design Candidate",
                    f"- **Candidate ID:** `{best_cand.candidate_id}`",
                    f"- **Parameters:** `{best_cand.parameters}`",
                    "",
                ]
            )
            if best_cand.simulation_metrics:
                lines.append(f"- **Simulation Metrics:** `{best_cand.simulation_metrics}`")
                lines.append("")
        if ver is not None:
            lines.extend(["## Independent Verification Checks", ""])
            for chk in ver.checks:
                lines.append(
                    f"- **{chk.name}**: passed=`{chk.passed}` | required=`{chk.required}` | "
                    f"observed=`{chk.observed}` | evidence=`{chk.evidence_kind}`"
                )
            if ver.limitations:
                lines.extend(["", "## Limitations", ""])
                lines.extend(f"- {lim}" for lim in ver.limitations)

        design_decisions = [
            rec for rec in state.tool_history
            if rec.decision_record is not None
            and rec.tool_name in {"generate_geometry", "inspect_or_modify_geometry", "run_optimizer"}
        ]
        if design_decisions:
            lines.extend(["", "## Design Decision Records", ""])
            for rec in design_decisions:
                dr = rec.decision_record
                assert dr is not None
                lines.append(
                    f"- **Step {rec.step} (`{rec.tool_name}`):** {dr.decision} — {dr.reason} "
                    f"(expected: {dr.expected_effect} | uncertainty: {dr.uncertainty})"
                )

        markdown = "\n".join(lines) + "\n"
        report_path = self.workspace_dir / "final_report.md"
        report_path.write_text(markdown, encoding="utf-8")

        eval_path = self.workspace_dir / EVALUATION_FILENAME
        trace_path = self.workspace_dir / TRACE_FILENAME
        ckpt_path = self.workspace_dir / CHECKPOINT_FILENAME
        eval_summary = EvaluationSummary(
            task_id=state.task_id,
            original_request=state.original_request,
            solver_mode=state.solver_mode,
            task_completed=(
                state.status == "completed"
                and tracker.stop_classification == "requirements_satisfied"
            ),
            status=state.status,
            stop_classification=tracker.stop_classification,
            stop_reason=state.stop_reason or "",
            constraints_satisfied=satisfied,
            constraints_unsatisfied=unsatisfied,
            constraints_unavailable=unavailable,
            tool_calls=len(state.tool_history),
            simulation_attempts=tracker.simulation_attempts,
            successful_simulations=tracker.successful_simulations,
            iterations=tracker.iterations_completed,
            best_candidate_id=best_cand.candidate_id if best_cand else None,
            best_objective_score=tracker.best_score,
            best_parameters=dict(best_cand.parameters) if best_cand else {},
            evidence_kind=ev_kind,
            independently_verified=sim_verified,
            verification_status=state.verification_status.value,
            checkpoint_version=state.checkpoint_version,
            artifacts={
                "checkpoint": str(ckpt_path),
                "trace_jsonl": str(trace_path),
                "evaluation_summary": str(eval_path),
                "final_report": str(report_path),
            },
        )
        eval_path.write_text(
            json.dumps(eval_summary.model_dump(mode="json"), indent=2, sort_keys=True),
            encoding="utf-8",
        )

        state.final_report = {
            "report_path": str(report_path),
            "trace_path": str(trace_path),
            "evaluation_summary_path": str(eval_path),
            "task_id": state.task_id,
            "status": state.status,
            "stop_classification": tracker.stop_classification,
            "stop_reason": state.stop_reason,
            "best_candidate_id": best_cand.candidate_id if best_cand else None,
            "best_parameters": dict(best_cand.parameters) if best_cand else {},
            "best_objective_score": tracker.best_score,
            "tool_calls": len(state.tool_history),
            "simulations_attempted": tracker.simulation_attempts,
            "successful_simulations": tracker.successful_simulations,
            "iterations": tracker.iterations_completed,
            "satisfied_specifications": satisfied,
            "unsatisfied_specifications": unsatisfied,
            "unavailable_specifications": unavailable,
            "evidence_kind": ev_kind,
            "independently_verified": sim_verified,
            "verification_status": state.verification_status.value,
            "markdown": markdown,
        }
