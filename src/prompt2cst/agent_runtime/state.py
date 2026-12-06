"""Typed task state, capability status, and atomic checkpointing for the Antenna Agent Runtime."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictRuntimeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceKind(StrEnum):
    ANALYTICAL_ESTIMATE = "analytical_estimate"
    SURROGATE_PREDICTION = "surrogate_prediction"
    MOCK_SIMULATION = "mock_simulation"
    OPENEMS_FDTD = "openems_fdtd"
    CST_SIMULATION = "cst_simulation"


class VerificationStatus(StrEnum):
    NOT_VERIFIED = "NOT_VERIFIED"
    ESTIMATED_ONLY = "ESTIMATED_ONLY"
    MOCK_SIMULATED_ONLY = "MOCK_SIMULATED_ONLY"
    SIMULATION_FAILED = "SIMULATION_FAILED"
    PARTIAL_VERIFIED = "PARTIAL_VERIFIED"
    VERIFIED_SIMULATION = "VERIFIED_SIMULATION"
    REJECTED = "REJECTED"


class CapabilityStatus(StrictRuntimeModel):
    """Explicit distinction between implementation, configuration, and execution truth."""

    name: str
    tool_implemented: bool = False
    tool_configured: bool = False
    solver_executable_available: bool = False
    simulation_executed: bool = False
    results_parsed: bool = False
    independently_verified: bool = False
    notes: list[str] = Field(default_factory=list)


class AgentBudget(StrictRuntimeModel):
    max_steps: int = Field(default=30, ge=1)
    max_simulations: int = Field(default=10, ge=0)
    steps_used: int = Field(default=0, ge=0)
    simulations_used: int = Field(default=0, ge=0)
    simulation_attempts: int = Field(default=0, ge=0)
    successful_simulations: int = Field(default=0, ge=0)

    @property
    def remaining_steps(self) -> int:
        return max(0, self.max_steps - self.steps_used)

    @property
    def remaining_simulations(self) -> int:
        return max(0, self.max_simulations - self.simulations_used)

    @property
    def steps_exhausted(self) -> bool:
        return self.steps_used >= self.max_steps

    @property
    def simulations_exhausted(self) -> bool:
        return self.simulations_used >= self.max_simulations


class OptimizationConfig(StrictRuntimeModel):
    """Configurable adaptive optimization and stopping parameters."""

    max_iterations: int = Field(default=10, ge=1)
    max_simulations: int = Field(default=10, ge=0)
    patience: int = Field(default=3, ge=1)
    min_improvement: float = Field(default=0.01, ge=0.0)
    max_strategy_switches: int = Field(default=2, ge=0)


class OptimizationIterationRecord(StrictRuntimeModel):
    iteration: int
    candidate_id: str
    strategy: str
    objective_score: float
    improvement: float | None = None
    meaningful_improvement: bool = False
    requirements_satisfied: bool = False
    feasible: bool = True
    satisfied_requirements: list[str] = Field(default_factory=list)
    unsatisfied_requirements: list[str] = Field(default_factory=list)
    missing_metrics: list[str] = Field(default_factory=list)


StopClassification = Literal[
    "not_stopped",
    "requirements_satisfied",
    "converged_insignificant_improvement",
    "budget_exhausted",
    "max_iterations_reached",
    "solver_unavailable",
    "fatal_error",
]


class OptimizationTracker(StrictRuntimeModel):
    """Tracks optimization trajectory, best candidate, and stopping state."""

    best_score: float | None = None
    best_candidate_id: str | None = None
    iterations_completed: int = Field(default=0, ge=0)
    simulation_attempts: int = Field(default=0, ge=0)
    successful_simulations: int = Field(default=0, ge=0)
    consecutive_no_improvement: int = Field(default=0, ge=0)
    strategy_switches_used: int = Field(default=0, ge=0)
    current_strategy: str = "heuristic_rf"
    stop_classification: StopClassification = "not_stopped"
    history: list[OptimizationIterationRecord] = Field(default_factory=list)


class DecisionRecord(StrictRuntimeModel):
    """Concise evidence-grounded rationale for an agent action or design change."""

    decision: str
    reason: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    expected_effect: str = ""
    uncertainty: str = ""
    evaluation_plan: list[str] = Field(default_factory=list)


class ToolExecutionRecord(StrictRuntimeModel):
    step: int
    tool_name: str
    reason: str = ""
    decision_record: DecisionRecord | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    status: Literal["success", "error", "blocked", "skipped"]
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    duration_seconds: float = 0.0
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class DesignCandidateRecord(StrictRuntimeModel):
    candidate_id: str
    iteration: int
    topology: str
    parameters: dict[str, float] = Field(default_factory=dict)
    geometry_valid: bool | None = None
    geometry_errors: list[str] = Field(default_factory=list)
    geometry_warnings: list[str] = Field(default_factory=list)
    project_dir: str | None = None
    project_sha256: str | None = None
    design_ir_summary: dict[str, Any] = Field(default_factory=dict)
    evidence_kind: EvidenceKind | None = None
    simulation_metrics: dict[str, Any] = Field(default_factory=dict)
    analysis: dict[str, Any] = Field(default_factory=dict)
    objective_score: float | None = None
    objective_evaluation: dict[str, Any] = Field(default_factory=dict)
    surrogate_prediction: dict[str, Any] = Field(default_factory=dict)
    decision_record: DecisionRecord | None = None
    notes: list[str] = Field(default_factory=list)


class VerificationCheck(StrictRuntimeModel):
    name: str
    passed: bool | None
    required: Any = None
    observed: Any = None
    evidence_kind: str = "none"
    detail: str = ""


class VerificationReport(StrictRuntimeModel):
    status: VerificationStatus
    passed: bool
    simulated_verified: bool
    evidence_kind: EvidenceKind | None = None
    checks: list[VerificationCheck] = Field(default_factory=list)
    summary: str = ""
    limitations: list[str] = Field(default_factory=list)


class AgentAction(StrictRuntimeModel):
    """Decision returned by a DecisionPolicy for the next runtime step."""

    kind: Literal["call_tool", "stop"]
    tool_name: str | None = None
    tool_inputs: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    decision_record: DecisionRecord | None = None
    stop_status: Literal["completed", "stopped_budget", "stopped_blocked", "failed"] | None = None
    stop_classification: StopClassification | None = None
    strategy_update: str | None = None


class AntennaTaskState(StrictRuntimeModel):
    """Complete, resumable state of an autonomous antenna design task."""

    schema_version: str = "1.0"
    task_id: str = Field(default_factory=lambda: f"task-{uuid.uuid4().hex[:12]}")
    original_request: str
    spec: dict[str, Any] | None = None
    solver_mode: Literal["auto", "openems", "cst", "mock", "none"] = "auto"
    requirements: dict[str, Any] = Field(default_factory=dict)
    requirements_valid: bool = False
    requirement_errors: list[str] = Field(default_factory=list)
    design_plan: list[str] = Field(default_factory=list)
    analytical_estimates: dict[str, Any] = Field(default_factory=dict)
    selected_topology: str | None = None
    current_candidate: DesignCandidateRecord | None = None
    candidate_history: list[DesignCandidateRecord] = Field(default_factory=list)
    tool_history: list[ToolExecutionRecord] = Field(default_factory=list)
    simulation_results: list[dict[str, Any]] = Field(default_factory=list)
    budget: AgentBudget = Field(default_factory=AgentBudget)
    optimization_config: OptimizationConfig = Field(default_factory=OptimizationConfig)
    optimization_tracker: OptimizationTracker = Field(default_factory=OptimizationTracker)
    capabilities: dict[str, CapabilityStatus] = Field(default_factory=dict)
    verification_status: VerificationStatus = VerificationStatus.NOT_VERIFIED
    verification_report: VerificationReport | None = None
    final_report: dict[str, Any] | None = None
    status: Literal[
        "created", "running", "completed", "stopped_budget", "stopped_blocked", "failed"
    ] = "created"
    stop_reason: str | None = None
    logs: list[str] = Field(default_factory=list)
    checkpoint_version: int = 0
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def append_log(self, message: str) -> None:
        stamp = datetime.now(UTC).strftime("%H:%M:%S")
        self.logs.append(f"[{stamp}] {message}")

    def is_terminal(self) -> bool:
        return self.status in {"completed", "stopped_budget", "stopped_blocked", "failed"}

    def archive_current_candidate(self) -> None:
        """Preserve the current candidate in candidate_history without duplication."""
        if self.current_candidate is None:
            return
        for idx, existing in enumerate(self.candidate_history):
            if existing.candidate_id == self.current_candidate.candidate_id:
                self.candidate_history[idx] = self.current_candidate.model_copy(deep=True)
                return
        self.candidate_history.append(self.current_candidate.model_copy(deep=True))

    def get_candidate(self, candidate_id: str | None) -> DesignCandidateRecord | None:
        """Look up a candidate by ID across current_candidate and candidate_history."""
        if not candidate_id:
            return None
        if self.current_candidate and self.current_candidate.candidate_id == candidate_id:
            return self.current_candidate
        for cand in self.candidate_history:
            if cand.candidate_id == candidate_id:
                return cand
        return None


CHECKPOINT_FILENAME = "agent_checkpoint.json"
TRACE_FILENAME = "agent_trace.jsonl"
EVALUATION_FILENAME = "evaluation_summary.json"
SUPPORTED_SCHEMA_VERSIONS = {"1.0"}


class ExecutionTraceEntry(StrictRuntimeModel):
    """Single structured step record persisted to ``agent_trace.jsonl``."""

    step: int
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    action_kind: Literal["call_tool", "stop"]
    decision_reason: str = ""
    decision_record: DecisionRecord | None = None
    tool_name: str | None = None
    tool_status: Literal["success", "error", "blocked", "skipped", "stopped"] | None = None
    duration_seconds: float = 0.0
    candidate_id: str | None = None
    objective_score: float | None = None
    stop_classification: StopClassification = "not_stopped"
    evidence_kind: str = "none"
    observation_summary: str = ""
    inputs: dict[str, Any] = Field(default_factory=dict)


class EvaluationSummary(StrictRuntimeModel):
    """Compact machine-readable task evaluation written to ``evaluation_summary.json``."""

    task_id: str
    original_request: str
    solver_mode: str
    task_completed: bool
    status: str
    stop_classification: StopClassification
    stop_reason: str
    constraints_satisfied: list[str] = Field(default_factory=list)
    constraints_unsatisfied: list[str] = Field(default_factory=list)
    constraints_unavailable: list[str] = Field(default_factory=list)
    tool_calls: int = 0
    simulation_attempts: int = 0
    successful_simulations: int = 0
    iterations: int = 0
    best_candidate_id: str | None = None
    best_objective_score: float | None = None
    best_parameters: dict[str, float] = Field(default_factory=dict)
    evidence_kind: str = "none"
    independently_verified: bool = False
    verification_status: str = VerificationStatus.NOT_VERIFIED.value
    checkpoint_version: int = 0
    artifacts: dict[str, str] = Field(default_factory=dict)


def save_task_checkpoint(workspace_dir: str | Path, state: AntennaTaskState) -> Path:
    """Atomically persist AntennaTaskState to disk using temp-file replacement."""
    root = Path(workspace_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    updated = state.model_copy(
        update={
            "checkpoint_version": state.checkpoint_version + 1,
            "updated_at": datetime.now(UTC).isoformat(),
        }
    )
    target = root / CHECKPOINT_FILENAME
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(updated.model_dump(mode="json"), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    tmp.replace(target)
    state.checkpoint_version = updated.checkpoint_version
    state.updated_at = updated.updated_at
    return target


def load_task_checkpoint(workspace_dir: str | Path) -> AntennaTaskState:
    """Load and strictly validate a saved AntennaTaskState checkpoint."""
    target = Path(workspace_dir).resolve() / CHECKPOINT_FILENAME
    if not target.is_file():
        raise FileNotFoundError(f"Agent checkpoint not found: {target}")
    raw = target.read_text(encoding="utf-8")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Corrupted agent checkpoint JSON at {target}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"Invalid agent checkpoint root object at {target}")
    schema_version = payload.get("schema_version")
    if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(
            f"Unsupported agent checkpoint schema_version={schema_version!r} "
            f"(supported: {sorted(SUPPORTED_SCHEMA_VERSIONS)})"
        )
    return AntennaTaskState.model_validate(payload)
