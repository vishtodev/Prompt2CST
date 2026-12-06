"""Standardized engineering tool interface and registry for the Antenna Agent Runtime.

Every tool wraps existing deterministic Prompt2CST modules rather than
reimplementing RF math, geometry builders, solvers, or surrogate logic.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..adapters import (
    dipole_to_design_ir,
    monopole_to_design_ir,
    patch_to_design_ir,
    temple_pifa_to_design_ir,
    TemplePifaInputs,
)
from ..antenna_knowledge import family_evidence, load_antenna_knowledge_base
from ..architect import AntennaTopology, RFArchitectureAgent
from ..autonomous import extract_requirements
from ..calculations import free_space_wavelength
from ..cst_bridge import CSTBridge
from ..design import (
    DipoleInputs,
    MonopoleInputs,
    PatchInputs,
    calculate_center_fed_dipole,
    calculate_rectangular_patch,
    calculate_wire_monopole,
)
from ..openems_backend import (
    OpenEMSProject,
    backend_status,
    build_project,
    execute_project,
    extract_openems_metrics,
    patch_dimensions,
    pifa_dimensions,
    sampled_s11_band,
    write_project,
)
from ..optimizer.pipeline import OptimizationPipeline, OptimizationPipelineConfig
from ..optimizer.runner import (
    MockCSTRunner,
    OpenEMSRunner,
    OpenEMSUnavailableError,
    RealCSTRunner,
)
from ..optimizer.schema import (
    FrequencyRange,
    OptimizationGoalConfig,
    ParameterBound,
    impedance_error,
    normalized_impedance_error,
    s11_from_impedance,
)
from ..optimizer.supervisor import classify_failure
from ..surrogate import AntennaSurrogate
from ..validation import validate_design
from .objective import evaluate_candidate_objective
from .state import (
    AntennaTaskState,
    CapabilityStatus,
    DesignCandidateRecord,
    EvidenceKind,
    StrictRuntimeModel,
)
from .verifier import verify_candidate

logger = logging.getLogger(__name__)


class ToolResult(StrictRuntimeModel):
    tool_name: str
    status: Literal["success", "error", "blocked"]
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    logs: list[str] = Field(default_factory=list)
    duration_seconds: float = 0.0


@dataclass
class ToolContext:
    workspace_dir: Path
    state: AntennaTaskState
    solver_mode: str = "auto"
    cst_project_path: str | None = None
    surrogate: AntennaSurrogate | None = None
    custom_runner: Any | None = None


class ToolBlockedError(RuntimeError):
    """Raised cleanly when a tool cannot run due to missing solver or prerequisite."""


class OptimizerRunFailedError(RuntimeError):
    """Raised when OptimizationPipeline returns a non-completed result."""


class CandidateOverwriteError(RuntimeError):
    """Raised instead of overwriting a candidate directory that holds solver evidence."""


# Files/directories written only by a real solver execution inside a candidate directory.
SOLVER_EVIDENCE_MARKERS: tuple[str, ...] = ("results.json", "solver.log", "simulation")


def candidate_has_solver_evidence(candidate_dir: str | Path) -> bool:
    """Return True when ``candidate_dir`` contains artifacts from a real solver run."""
    root = Path(candidate_dir)
    return any((root / marker).exists() for marker in SOLVER_EVIDENCE_MARKERS)


def find_solver_evidence_candidates(workspace_dir: str | Path) -> list[Path]:
    """List candidate directories under ``workspace_dir/candidates`` holding solver evidence."""
    cand_root = Path(workspace_dir) / "candidates"
    if not cand_root.is_dir():
        return []
    return sorted(p for p in cand_root.iterdir() if p.is_dir() and candidate_has_solver_evidence(p))


# ------------------------------------------------------------------
# Input / Output Schemas
# ------------------------------------------------------------------


class ParseRequirementsInput(StrictRuntimeModel):
    prompt: str = Field(min_length=1)
    spec: dict[str, Any] | None = None


class ParseRequirementsOutput(StrictRuntimeModel):
    requirements: dict[str, Any]
    family_evidence: dict[str, Any] | None = None


class ValidateSpecInput(StrictRuntimeModel):
    requirements: dict[str, Any]


class ValidateSpecOutput(StrictRuntimeModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    supported_topologies: list[str] = Field(default_factory=list)


class AnalyticalCalcInput(StrictRuntimeModel):
    frequency_min_ghz: float = Field(gt=0)
    frequency_max_ghz: float = Field(gt=0)
    center_frequency_hz: float = Field(gt=0)
    candidate_topologies: list[str] = Field(default_factory=list)
    wearable: bool = False


class AnalyticalCalcOutput(StrictRuntimeModel):
    selected_topology: str
    wavelength_mm: float
    initial_parameters: dict[str, float]
    equations_used: list[str] = Field(default_factory=list)
    candidate_scores: list[dict[str, Any]] = Field(default_factory=list)
    evidence_kind: str = EvidenceKind.ANALYTICAL_ESTIMATE.value


class GenerateGeometryInput(StrictRuntimeModel):
    topology: str = Field(min_length=1)
    center_frequency_hz: float = Field(gt=0)
    frequency_min_ghz: float = Field(gt=0)
    frequency_max_ghz: float = Field(gt=0)
    target_impedance_ohm: float = Field(default=50.0, gt=0)
    parameters: dict[str, float] = Field(default_factory=dict)


class GenerateGeometryOutput(StrictRuntimeModel):
    candidate_id: str
    topology: str
    parameters: dict[str, float]
    project_dir: str | None = None
    project_sha256: str | None = None
    design_ir_summary: dict[str, Any] = Field(default_factory=dict)
    backend_family_support: str


class ModifyGeometryInput(StrictRuntimeModel):
    parameter_updates: dict[str, float] = Field(default_factory=dict)
    reason: str = ""


class ModifyGeometryOutput(StrictRuntimeModel):
    candidate_id: str
    topology: str
    previous_parameters: dict[str, float]
    parameters: dict[str, float]
    project_dir: str | None = None
    project_sha256: str | None = None


class ValidateGeometryInput(StrictRuntimeModel):
    topology: str
    parameters: dict[str, float]
    min_feature_mm: float = Field(default=0.2, gt=0)


class ValidateGeometryOutput(StrictRuntimeModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RunSimulationInput(StrictRuntimeModel):
    topology: str
    parameters: dict[str, float]
    frequency_min_ghz: float = Field(gt=0)
    frequency_max_ghz: float = Field(gt=0)
    center_frequency_hz: float = Field(gt=0)
    target_impedance_ohm: float = Field(default=50.0, gt=0)
    project_dir: str | None = None


class RunSimulationOutput(StrictRuntimeModel):
    evidence_kind: str
    metrics: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)


class AnalyzeS11Input(StrictRuntimeModel):
    simulation_metrics: dict[str, Any]
    center_frequency_hz: float = Field(gt=0)
    target_s11_db: float = -10.0
    target_impedance_ohm: float = Field(default=50.0, gt=0)


class AnalyzeS11Output(StrictRuntimeModel):
    f_res_ghz: float | None = None
    resonance_error_mhz: float | None = None
    s11_db: float | None = None
    target_s11_db: float
    target_met: bool
    bandwidth_mhz: float | None = None
    sampled_band: dict[str, Any] | None = None


class AnalyzeImpedanceInput(StrictRuntimeModel):
    simulation_metrics: dict[str, Any]
    center_frequency_hz: float = Field(gt=0)
    target_s11_db: float = -10.0
    target_impedance_ohm: float = Field(default=50.0, gt=0)


class AnalyzeImpedanceOutput(StrictRuntimeModel):
    z_real_ohm: float | None = None
    z_imag_ohm: float | None = None
    impedance_error_ohm: float | None = None
    normalized_impedance_error: float | None = None
    vswr: float | None = None
    bandwidth_mhz: float | None = None
    diagnoses: list[dict[str, Any]] = Field(default_factory=list)


class AnalyzeGainEfficiencyInput(StrictRuntimeModel):
    simulation_metrics: dict[str, Any]


class AnalyzeGainEfficiencyOutput(StrictRuntimeModel):
    available: bool
    gain_dbi: float | None = None
    directivity_dbi: float | None = None
    efficiency_pct: float | None = None
    note: str = ""


class CompareCandidatesInput(StrictRuntimeModel):
    center_frequency_hz: float = Field(gt=0)
    target_s11_db: float = -10.0
    target_impedance_ohm: float = Field(default=50.0, gt=0)


class CompareCandidatesOutput(StrictRuntimeModel):
    candidate_count: int
    ranked: list[dict[str, Any]] = Field(default_factory=list)
    best_candidate_id: str | None = None


class RunOptimizerInput(StrictRuntimeModel):
    topology: str
    initial_parameters: dict[str, float]
    frequency_min_ghz: float = Field(gt=0)
    frequency_max_ghz: float = Field(gt=0)
    target_s11_db: float = -10.0
    target_impedance_ohm: float = Field(default=50.0, gt=0)
    max_iterations: int = Field(default=3, ge=1, le=20)


class RunOptimizerOutput(StrictRuntimeModel):
    best_parameters: dict[str, float]
    final_metrics: dict[str, Any]
    total_simulations: int
    evidence_kind: str


class PredictSurrogateInput(StrictRuntimeModel):
    parameters: dict[str, float]


class PredictSurrogateOutput(StrictRuntimeModel):
    target_metric: str
    predicted_value: float
    uncertain: bool
    limitations: list[str] = Field(default_factory=list)
    evidence_kind: str = EvidenceKind.SURROGATE_PREDICTION.value


class VerifyDesignInput(StrictRuntimeModel):
    min_feature_mm: float = Field(default=0.2, gt=0)


class VerifyDesignOutput(StrictRuntimeModel):
    report: dict[str, Any]


# ------------------------------------------------------------------
# AgentTool and ToolRegistry
# ------------------------------------------------------------------


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    handler: Callable[[Any, ToolContext], dict[str, Any]]
    requires_solver: str | None = None


class ToolRegistry:
    """Registry of validated, observable antenna-engineering tools."""

    def __init__(self) -> None:
        self._tools: dict[str, AgentTool] = {}

    def register(self, tool: AgentTool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool name: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def list_tools(self) -> list[str]:
        return sorted(self._tools)

    def invoke(
        self, name: str, raw_inputs: dict[str, Any], context: ToolContext
    ) -> ToolResult:
        started = time.monotonic()
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(
                tool_name=name,
                status="error",
                error=f"Unknown tool: {name}",
                duration_seconds=time.monotonic() - started,
            )
        try:
            validated_input = tool.input_schema.model_validate(raw_inputs)
        except ValidationError as exc:
            return ToolResult(
                tool_name=name,
                status="error",
                error=f"Invalid inputs for {name}: {exc}",
                duration_seconds=time.monotonic() - started,
            )
        try:
            raw_output = tool.handler(validated_input, context)
            validated_output = tool.output_schema.model_validate(raw_output)
            return ToolResult(
                tool_name=name,
                status="success",
                output=validated_output.model_dump(mode="json"),
                logs=[f"Executed {name} successfully."],
                duration_seconds=round(time.monotonic() - started, 4),
            )
        except ToolBlockedError as exc:
            return ToolResult(
                tool_name=name,
                status="blocked",
                error=str(exc),
                logs=[f"Tool {name} blocked: {exc}"],
                duration_seconds=round(time.monotonic() - started, 4),
            )
        except Exception as exc:
            logger.exception("Tool %s failed", name)
            return ToolResult(
                tool_name=name,
                status="error",
                error=f"{type(exc).__name__}: {exc}",
                logs=[f"Tool {name} failed: {type(exc).__name__}: {exc}"],
                duration_seconds=round(time.monotonic() - started, 4),
            )


# ------------------------------------------------------------------
# Capability Discovery
# ------------------------------------------------------------------


def probe_capabilities(
    *,
    solver_mode: str = "auto",
    cst_project_path: str | None = None,
    custom_runner: Any | None = None,
    surrogate: AntennaSurrogate | None = None,
) -> dict[str, CapabilityStatus]:
    """Inspect which tools and EM solvers are genuinely available right now."""
    openems_info = backend_status()
    openems_available = bool(openems_info.get("available"))
    try:
        cst_info = CSTBridge().status(test_connection=False)
        cst_registered = bool(cst_info.get("registered"))
    except (OSError, RuntimeError):
        cst_registered = False

    caps: dict[str, CapabilityStatus] = {
        "planning_and_analytics": CapabilityStatus(
            name="planning_and_analytics",
            tool_implemented=True,
            tool_configured=True,
            solver_executable_available=True,
            notes=["Deterministic requirement extraction, sizing, and validation ready."],
        ),
        "openems": CapabilityStatus(
            name="openems",
            tool_implemented=True,
            tool_configured=solver_mode in {"auto", "openems"},
            solver_executable_available=openems_available,
            notes=[
                "openEMS FDTD executable and Python bindings available."
                if openems_available
                else "openEMS native solver / CSXCAD bindings not installed on this machine."
            ],
        ),
        "cst": CapabilityStatus(
            name="cst",
            tool_implemented=True,
            tool_configured=bool(cst_project_path) and solver_mode in {"auto", "cst"},
            solver_executable_available=cst_registered,
            notes=[
                f"CST registered={cst_registered}; project_path={'provided' if cst_project_path else 'not provided'}."
            ],
        ),
        "surrogate": CapabilityStatus(
            name="surrogate",
            tool_implemented=True,
            tool_configured=surrogate is not None and bool(getattr(surrogate, "_fitted", False)),
            solver_executable_available=surrogate is not None,
            notes=[
                "Fitted AntennaSurrogate provided."
                if surrogate is not None and getattr(surrogate, "_fitted", False)
                else "No fitted surrogate model attached; analytical + EM tools remain available."
            ],
        ),
        "mock_runner": CapabilityStatus(
            name="mock_runner",
            tool_implemented=True,
            tool_configured=solver_mode == "mock" or custom_runner is not None,
            solver_executable_available=solver_mode == "mock" or custom_runner is not None,
            notes=[
                "Explicit offline synthetic runner configured (labeled MOCK_SIMULATION; never real EM)."
                if solver_mode == "mock"
                else (
                    "Custom runner injected for controlled execution."
                    if custom_runner is not None
                    else "Mock physics disabled unless solver_mode='mock' is explicitly requested."
                )
            ],
        ),
    }
    return caps


# ------------------------------------------------------------------
# Tool Handlers (Delegating to Existing Repository Modules)
# ------------------------------------------------------------------


def _handle_parse_requirements(
    inp: ParseRequirementsInput, _ctx: ToolContext
) -> dict[str, Any]:
    req = extract_requirements(inp.prompt, inp.spec)
    # Preserve optional constraints from spec
    spec_req = (inp.spec or {}).get("requirements", {})
    if isinstance(spec_req, dict):
        if "bandwidth_mhz" in spec_req:
            req["target_bandwidth_mhz"] = float(spec_req["bandwidth_mhz"])
        if "gain_dbi" in spec_req:
            req["target_gain_dbi"] = float(spec_req["gain_dbi"])
        if "efficiency_pct" in spec_req:
            req["target_efficiency_pct"] = float(spec_req["efficiency_pct"])
        if "max_dimension_mm" in spec_req:
            req["max_dimension_mm"] = float(spec_req["max_dimension_mm"])
    ev = None
    topos = req.get("candidate_topologies") or []
    if topos:
        try:
            ev = family_evidence(str(topos[0]))
        except KeyError:
            ev = None
    return {"requirements": req, "family_evidence": ev}


def _handle_validate_spec(
    inp: ValidateSpecInput, _ctx: ToolContext
) -> dict[str, Any]:
    req = inp.requirements
    errors: list[str] = []
    warnings: list[str] = []

    f_min = req.get("frequency_min_ghz")
    f_max = req.get("frequency_max_ghz")
    f_center = req.get("center_frequency_hz")
    if not isinstance(f_min, (int, float)) or not math.isfinite(f_min) or f_min <= 0:
        errors.append("frequency_min_ghz must be positive and finite.")
    if not isinstance(f_max, (int, float)) or not math.isfinite(f_max) or f_max <= 0:
        errors.append("frequency_max_ghz must be positive and finite.")
    if isinstance(f_min, (int, float)) and isinstance(f_max, (int, float)) and f_max <= f_min:
        errors.append("frequency_max_ghz must exceed frequency_min_ghz.")
    if not isinstance(f_center, (int, float)) or not math.isfinite(f_center) or f_center <= 0:
        errors.append("center_frequency_hz must be positive and finite.")
    elif isinstance(f_min, (int, float)) and isinstance(f_max, (int, float)):
        center_ghz = f_center / 1e9
        if not (f_min <= center_ghz <= f_max):
            warnings.append("center_frequency_hz lies outside [frequency_min_ghz, frequency_max_ghz].")

    s11 = req.get("target_s11_db", -10.0)
    if not isinstance(s11, (int, float)) or not math.isfinite(s11) or s11 >= 0:
        errors.append("target_s11_db must be finite and negative.")

    z0 = req.get("target_impedance_ohm", 50.0)
    if not isinstance(z0, (int, float)) or not math.isfinite(z0) or z0 <= 0:
        errors.append("target_impedance_ohm must be positive.")

    kb = load_antenna_knowledge_base()
    supported: list[str] = []
    for name in req.get("candidate_topologies", []):
        try:
            fam = kb.family(str(name))
            supported.append(fam.family)
        except KeyError:
            errors.append(f"Unsupported antenna family: {name}")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "supported_topologies": supported,
    }


def _handle_analytical_calc(
    inp: AnalyticalCalcInput, _ctx: ToolContext
) -> dict[str, Any]:
    center_ghz = inp.center_frequency_hz / 1e9
    wl_mm = free_space_wavelength(center_ghz).output_value
    agent = RFArchitectureAgent()
    topos: list[AntennaTopology] = []
    for t in inp.candidate_topologies:
        try:
            topos.append(AntennaTopology(t))
        except ValueError:
            continue
    if not topos and inp.wearable:
        topos = [AntennaTopology.PIFA, AntennaTopology.IFA, AntennaTopology.MEANDER]
    evaluation = agent.full_evaluation(
        inp.frequency_min_ghz, inp.frequency_max_ghz, topologies=topos or None
    )
    selected = evaluation["selected"]
    sizing = evaluation["initial_sizing"]
    return {
        "selected_topology": str(selected["topology"]),
        "wavelength_mm": round(wl_mm, 4),
        "initial_parameters": {k: float(v) for k, v in sizing["parameters"].items()},
        "equations_used": list(sizing.get("equations_used", [])),
        "candidate_scores": list(evaluation.get("scores", [])),
        "evidence_kind": EvidenceKind.ANALYTICAL_ESTIMATE.value,
    }


def _build_candidate_geometry(
    topology: str,
    center_hz: float,
    f_min_ghz: float,
    f_max_ghz: float,
    z0: float,
    params: dict[str, float],
    candidate_dir: Path,
) -> dict[str, Any]:
    """Generate parameterized openEMS or DesignIR geometry using existing builders."""
    topo = topology.lower()
    center_ghz = center_hz / 1e9
    openems_supported = {"patch", "pifa", "helix", "yagi_uda", "horn", "vivaldi"}

    if topo in openems_supported:
        bw_frac = max(0.05, min(0.95, (f_max_ghz - f_min_ghz) / max(1e-6, center_ghz)))
        kwargs: dict[str, Any] = {"bandwidth_fraction": bw_frac}
        out_params = dict(params)
        design_ir_meta: dict[str, Any] = {}
        if topo == "patch":
            design = calculate_rectangular_patch(
                PatchInputs(
                    frequency_ghz=center_ghz,
                    feed_impedance_ohm=z0,
                )
            )
            kwargs["patch_length_mm"] = float(params.get("patch_length_mm", design.patch_length_mm))
            kwargs["patch_width_mm"] = float(params.get("patch_width_mm", design.patch_width_mm))
            kwargs["substrate_height_mm"] = float(
                params.get("substrate_height_mm", design.inputs.substrate_height_mm)
            )
            feed_off = float(
                params.get("feed_offset_mm", params.get("inset_depth_mm", design.inset_depth_mm))
            )
            kwargs["feed_offset_mm"] = feed_off
            kwargs["target_impedance_ohm"] = float(z0)
            out_params.setdefault("feed_width_mm", float(design.feed_width_mm))
            out_params["inset_depth_mm"] = feed_off
            dir_ir = patch_to_design_ir(design)
            design_ir_meta = {
                "design_ir_topology": dir_ir.project.requested_topology,
                "geometry_count": len(dir_ir.geometry),
            }
        elif topo == "pifa":
            length_scale = float(params.get("pifa_length_scale", 1.0))
            feed_frac = float(params.get("pifa_feed_fraction", 0.22))
            if "radiator_length_mm" in params and "pifa_length_scale" not in params:
                ref_len = 0.64 * (299_792_458.0 / center_hz * 1000.0 / 4.0)
                length_scale = max(0.6, min(1.6, float(params["radiator_length_mm"]) / ref_len))
            if "feed_offset_mm" in params and "pifa_feed_fraction" not in params:
                ref_len = 0.64 * (299_792_458.0 / center_hz * 1000.0 / 4.0) * length_scale
                feed_frac = max(0.05, min(0.95, float(params["feed_offset_mm"]) / max(1e-6, ref_len)))
            kwargs["pifa_length_scale"] = length_scale
            kwargs["pifa_feed_fraction"] = feed_frac
        project = build_project(topo, center_hz, **kwargs)
        if candidate_has_solver_evidence(candidate_dir):
            raise CandidateOverwriteError(
                f"Refusing to overwrite candidate directory with existing solver evidence: {candidate_dir}. "
                "Use a fresh workspace for new experiments."
            )
        written = write_project(project, candidate_dir)
        if topo == "pifa":
            dims = pifa_dimensions(project)
            out_params.update(dims)
            out_params["pifa_length_scale"] = kwargs["pifa_length_scale"]
            out_params["pifa_feed_fraction"] = kwargs["pifa_feed_fraction"]
        elif topo == "patch":
            dims = patch_dimensions(project)
            out_params.update(dims)
        return {
            "parameters": out_params,
            "project_dir": str(candidate_dir),
            "project_sha256": project.canonical_sha256,
            "design_ir_summary": {
                "kind": "openems_project",
                "family": project.family,
                "primitive_count": len(project.primitives),
                "plan_path": written["plan"],
                **design_ir_meta,
            },
            "backend_family_support": "openems_generator_available",
        }

    # CST / DesignIR families
    if topo == "patch":
        design = calculate_rectangular_patch(
            PatchInputs(
                frequency_ghz=center_ghz,
                feed_impedance_ohm=z0,
            )
        )
        merged = {
            "patch_width_mm": float(params.get("patch_width_mm", design.patch_width_mm)),
            "patch_length_mm": float(params.get("patch_length_mm", design.patch_length_mm)),
            "inset_depth_mm": float(params.get("inset_depth_mm", design.inset_depth_mm)),
            "feed_width_mm": float(params.get("feed_width_mm", design.feed_width_mm)),
            "substrate_height_mm": float(params.get("substrate_height_mm", design.inputs.substrate_height_mm)),
        }
        dir_ir = patch_to_design_ir(design)
        return {
            "parameters": merged,
            "project_dir": None,
            "project_sha256": None,
            "design_ir_summary": {
                "kind": "design_ir",
                "topology": dir_ir.project.requested_topology,
                "geometry_count": len(dir_ir.geometry),
            },
            "backend_family_support": "cst_compiler_available",
        }

    if topo == "monopole":
        wl_mm = 299_792_458.0 / center_hz * 1000.0
        wire_len = float(params.get("wire_length_mm", wl_mm / 4.0))
        design = calculate_wire_monopole(
            MonopoleInputs(
                frequency_ghz=center_ghz,
                wire_length_mm=wire_len,
                ground_size_mm=float(params.get("ground_size_mm", wl_mm / 2.0)),
                port_impedance_ohm=z0,
                sweep_start_ghz=f_min_ghz,
                sweep_stop_ghz=f_max_ghz,
            )
        )
        dir_ir = monopole_to_design_ir(design)
        return {
            "parameters": {
                "wire_length_mm": wire_len,
                "wire_radius_mm": design.inputs.wire_radius_mm,
                "ground_size_mm": design.inputs.ground_size_mm,
            },
            "project_dir": None,
            "project_sha256": None,
            "design_ir_summary": {
                "kind": "design_ir",
                "topology": dir_ir.project.requested_topology,
                "geometry_count": len(dir_ir.geometry),
            },
            "backend_family_support": "cst_compiler_available",
        }

    if topo == "dipole":
        wl_mm = 299_792_458.0 / center_hz * 1000.0
        total_len = float(params.get("dipole_length_mm", wl_mm * 0.47))
        design = calculate_center_fed_dipole(
            DipoleInputs(
                frequency_ghz=center_ghz,
                total_conductor_length_mm=total_len,
                port_impedance_ohm=z0,
                sweep_start_ghz=f_min_ghz,
                sweep_stop_ghz=f_max_ghz,
            )
        )
        dir_ir = dipole_to_design_ir(design)
        return {
            "parameters": {
                "dipole_length_mm": total_len,
                "feed_gap_mm": design.inputs.feed_gap_mm,
                "wire_radius_mm": design.inputs.wire_radius_mm,
            },
            "project_dir": None,
            "project_sha256": None,
            "design_ir_summary": {
                "kind": "design_ir",
                "topology": dir_ir.project.requested_topology,
                "geometry_count": len(dir_ir.geometry),
            },
            "backend_family_support": "cst_compiler_available",
        }

    raise ValueError(f"Geometry generator not available for topology '{topology}'.")


def _handle_generate_geometry(
    inp: GenerateGeometryInput, ctx: ToolContext
) -> dict[str, Any]:
    iteration = len(ctx.state.candidate_history) + (1 if ctx.state.current_candidate else 0) + 1
    cand_id = f"cand_{iteration:03d}"
    cand_dir = ctx.workspace_dir / "candidates" / cand_id
    built = _build_candidate_geometry(
        inp.topology,
        inp.center_frequency_hz,
        inp.frequency_min_ghz,
        inp.frequency_max_ghz,
        inp.target_impedance_ohm,
        inp.parameters,
        cand_dir,
    )
    return {
        "candidate_id": cand_id,
        "topology": inp.topology,
        **built,
    }


def _handle_modify_geometry(
    inp: ModifyGeometryInput, ctx: ToolContext
) -> dict[str, Any]:
    current = ctx.state.current_candidate
    if current is None:
        raise RuntimeError("No current candidate exists to inspect or modify.")
    prev_params = dict(current.parameters)
    updated_params = dict(prev_params)
    updated_params.update({k: float(v) for k, v in inp.parameter_updates.items()})
    if "radiator_length_mm" in inp.parameter_updates and "pifa_length_scale" not in inp.parameter_updates:
        updated_params.pop("pifa_length_scale", None)
    if "feed_offset_mm" in inp.parameter_updates and "pifa_feed_fraction" not in inp.parameter_updates:
        updated_params.pop("pifa_feed_fraction", None)
    if current.topology.lower() == "patch":
        if "inset_depth_mm" in inp.parameter_updates and "feed_offset_mm" not in inp.parameter_updates:
            updated_params["feed_offset_mm"] = float(inp.parameter_updates["inset_depth_mm"])
        elif "feed_offset_mm" in inp.parameter_updates and "inset_depth_mm" not in inp.parameter_updates:
            updated_params["inset_depth_mm"] = float(inp.parameter_updates["feed_offset_mm"])

    iteration = len(ctx.state.candidate_history) + 2
    cand_id = f"cand_{iteration:03d}"
    cand_dir = ctx.workspace_dir / "candidates" / cand_id
    req = ctx.state.requirements
    center_hz = float(req.get("center_frequency_hz", 2.45e9))
    f_min = float(req.get("frequency_min_ghz", center_hz / 1e9 * 0.95))
    f_max = float(req.get("frequency_max_ghz", center_hz / 1e9 * 1.05))
    z0 = float(req.get("target_impedance_ohm", 50.0))

    # Try rebuilding project if openEMS parameters are valid; if invalid, still return modified params so validate_geometry catches it!
    project_dir = None
    project_sha = None
    try:
        built = _build_candidate_geometry(
            current.topology, center_hz, f_min, f_max, z0, updated_params, cand_dir
        )
        updated_params = built["parameters"]
        project_dir = built["project_dir"]
        project_sha = built["project_sha256"]
    except ValueError:
        pass

    return {
        "candidate_id": cand_id,
        "topology": current.topology,
        "previous_parameters": prev_params,
        "parameters": updated_params,
        "project_dir": project_dir,
        "project_sha256": project_sha,
    }


def _handle_validate_geometry(
    inp: ValidateGeometryInput, _ctx: ToolContext
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    params = inp.parameters
    if not params:
        errors.append("Candidate has no geometry parameters.")

    for name, value in params.items():
        if not math.isfinite(value):
            errors.append(f"{name} = {value} (must be finite)")
            continue
        if any(k in name.lower() for k in ("length", "width", "height", "radius", "thick")):
            if value <= 0:
                errors.append(f"{name} = {value} (must be positive)")
            elif value < inp.min_feature_mm and not name.startswith("pifa_"):
                warnings.append(
                    f"{name} = {value:.3f} mm is below manufacturing threshold {inp.min_feature_mm} mm"
                )
            elif value > 1000.0:
                warnings.append(f"{name} = {value:.1f} mm is unusually large")
        elif any(k in name.lower() for k in ("offset", "depth", "gap", "margin", "spacing")):
            if value < 0:
                errors.append(f"{name} = {value} (must be non-negative)")

    rad_len = params.get("radiator_length_mm") or params.get("patch_length_mm")
    if rad_len is not None and rad_len > 0:
        feed_off = params.get("feed_offset_mm")
        if feed_off is not None and (feed_off <= 0 or feed_off >= rad_len):
            errors.append(
                f"feed_offset_mm ({feed_off}) must lie strictly within (0, {rad_len})"
            )
        inset = params.get("inset_depth_mm")
        if inset is not None and inset >= rad_len / 2.0:
            errors.append(
                f"inset_depth_mm ({inset}) must be less than radiator length / 2 ({rad_len / 2.0})"
            )

    if "pifa_length_scale" in params and not (0.6 <= params["pifa_length_scale"] <= 1.6):
        errors.append("pifa_length_scale must lie within [0.6, 1.6]")
    if "pifa_feed_fraction" in params and not (0.05 <= params["pifa_feed_fraction"] <= 0.95):
        errors.append("pifa_feed_fraction must lie within [0.05, 0.95]")

    if inp.topology == "pifa" and not errors and "radiator_length_mm" in params and "feed_offset_mm" in params:
        try:
            tp = TemplePifaInputs(
                radiator_length_mm=min(38.0, max(12.0, params["radiator_length_mm"])),
                feed_offset_mm=params["feed_offset_mm"],
            )
            ir = temple_pifa_to_design_ir(tp)
            rep = validate_design(ir)
            if rep.blocking:
                errors.extend(f.message for f in rep.findings if f.severity == "BLOCKING_ERROR")
        except ValueError:
            pass

    return {"valid": len(errors) == 0, "errors": errors, "warnings": warnings}


def _handle_run_simulation(
    inp: RunSimulationInput, ctx: ToolContext
) -> dict[str, Any]:
    if ctx.state.budget.simulations_exhausted:
        raise ToolBlockedError("Simulation budget exhausted.")

    # Check if geometry is valid before running simulation
    geom_check = _handle_validate_geometry(
        ValidateGeometryInput(topology=inp.topology, parameters=inp.parameters), ctx
    )
    if not geom_check["valid"]:
        raise ValueError("Cannot simulate invalid geometry: " + "; ".join(geom_check["errors"]))

    mode = ctx.solver_mode
    if ctx.custom_runner is not None:
        raw = ctx.custom_runner.run(inp.parameters, inp.frequency_min_ghz, inp.frequency_max_ghz)
        label = str(raw.get("source_label") or getattr(ctx.custom_runner, "label", lambda: "CUSTOM")())
        ev_kind = (
            EvidenceKind.OPENEMS_FDTD.value
            if "OPENEMS" in label.upper()
            else EvidenceKind.CST_SIMULATION.value
            if "CST" in label.upper()
            else EvidenceKind.MOCK_SIMULATION.value
        )
        return {"evidence_kind": ev_kind, "metrics": raw, "warnings": []}

    openems_ready = bool(backend_status().get("available"))
    if mode in {"openems", "auto"} and inp.project_dir and Path(inp.project_dir).is_dir():
        if openems_ready:
            exec_out = execute_project(inp.project_dir)
            res = exec_out["result"]
            metrics = extract_openems_metrics(
                res,  # type: ignore[arg-type]
                inp.center_frequency_hz,
                target_s11_db=float(ctx.state.requirements.get("target_s11_db", -10.0)),
            )
            metrics["project_dir"] = str(inp.project_dir)
            metrics["solver_log"] = str(exec_out.get("solver_log", ""))
            return {"evidence_kind": EvidenceKind.OPENEMS_FDTD.value, "metrics": metrics, "warnings": []}
        elif mode == "openems":
            raise ToolBlockedError("openEMS native solver is not installed/available on this machine.")
    elif mode == "openems":
        raise ToolBlockedError(
            "openEMS simulation requires a generated openEMS project directory for a supported topology."
        )

    if mode == "cst" or (mode == "auto" and ctx.cst_project_path):
        try:
            cst_status = CSTBridge().status(test_connection=False)
        except (OSError, RuntimeError):
            cst_status = {"registered": False}
        if not cst_status.get("registered"):
            raise ToolBlockedError("CST Studio Suite 2026 COM server is not registered on this machine.")
        if not ctx.cst_project_path:
            raise ToolBlockedError("CST simulation requires an existing parameterized cst_project_path.")
        runner = RealCSTRunner(project_path=ctx.cst_project_path, output_dir=str(ctx.workspace_dir / "cst"))
        raw = runner.run(inp.parameters, inp.frequency_min_ghz, inp.frequency_max_ghz)
        return {"evidence_kind": EvidenceKind.CST_SIMULATION.value, "metrics": raw, "warnings": []}

    if mode == "mock":
        runner = MockCSTRunner(
            topology=inp.topology,
            center_freq_ghz=inp.center_frequency_hz / 1e9,
        )
        raw = runner.run(inp.parameters, inp.frequency_min_ghz, inp.frequency_max_ghz)
        return {
            "evidence_kind": EvidenceKind.MOCK_SIMULATION.value,
            "metrics": raw,
            "warnings": ["MOCK_SIMULATION: closed-form synthetic physics, not a real EM solver."],
        }

    raise ToolBlockedError(
        "No EM solver is available (openEMS is not installed and CST is unavailable). "
        "Simulation cannot run without fabricating results."
    )


def _handle_analyze_s11(inp: AnalyzeS11Input, _ctx: ToolContext) -> dict[str, Any]:
    sim = inp.simulation_metrics
    target_ghz = inp.center_frequency_hz / 1e9
    s11 = sim.get("s11_db")
    if s11 is None and sim.get("z_real") is not None and sim.get("z_imag") is not None:
        s11 = s11_from_impedance(float(sim["z_real"]), float(sim["z_imag"]), inp.target_impedance_ohm)
    f_res = sim.get("f_res_ghz")
    if f_res is None and isinstance(sim.get("best_frequency_hz"), (int, float)):
        f_res = float(sim["best_frequency_hz"]) / 1e9
    res_err_mhz = abs(float(f_res) - target_ghz) * 1000.0 if f_res is not None else None
    sampled_band = None
    if isinstance(sim.get("frequency_hz"), list) and isinstance(sim.get("s11_curve_db"), list):
        sampled_band = sampled_s11_band(
            {"frequency_hz": sim["frequency_hz"], "s11_db": sim["s11_curve_db"]},
            inp.center_frequency_hz,
            inp.target_s11_db,
        )
    bw = sim.get("bandwidth_mhz")
    if bw is None and sampled_band is not None:
        bw = float(sampled_band["sampled_bandwidth_hz"]) / 1e6
    target_met = s11 is not None and float(s11) <= inp.target_s11_db
    return {
        "f_res_ghz": float(f_res) if f_res is not None else None,
        "resonance_error_mhz": round(res_err_mhz, 3) if res_err_mhz is not None else None,
        "s11_db": float(s11) if s11 is not None else None,
        "target_s11_db": inp.target_s11_db,
        "target_met": target_met,
        "bandwidth_mhz": float(bw) if bw is not None else None,
        "sampled_band": sampled_band,
    }


def _handle_analyze_impedance(
    inp: AnalyzeImpedanceInput, _ctx: ToolContext
) -> dict[str, Any]:
    sim = inp.simulation_metrics
    z_re = sim.get("z_real", sim.get("z_real_ohm"))
    z_im = sim.get("z_imag", sim.get("z_imag_ohm"))
    z_err = (
        impedance_error(float(z_re), float(z_im), inp.target_impedance_ohm)
        if z_re is not None and z_im is not None
        else None
    )
    norm_err = (
        normalized_impedance_error(float(z_re), float(z_im), inp.target_impedance_ohm)
        if z_re is not None and z_im is not None
        else None
    )
    s11 = sim.get("s11_db")
    vswr = sim.get("vswr")
    if vswr is None and s11 is not None and math.isfinite(float(s11)):
        gamma = min(max(10.0 ** (float(s11) / 20.0), 0.0), 0.999999)
        vswr = (1.0 + gamma) / (1.0 - gamma)
    diagnoses = [
        d.to_dict()
        for d in classify_failure(
            sim,
            target_freq_ghz=inp.center_frequency_hz / 1e9,
            target_s11_db=inp.target_s11_db,
            z0=inp.target_impedance_ohm,
        )
    ]
    return {
        "z_real_ohm": float(z_re) if z_re is not None else None,
        "z_imag_ohm": float(z_im) if z_im is not None else None,
        "impedance_error_ohm": round(z_err, 4) if z_err is not None else None,
        "normalized_impedance_error": round(norm_err, 4) if norm_err is not None else None,
        "vswr": round(float(vswr), 4) if vswr is not None else None,
        "bandwidth_mhz": float(sim["bandwidth_mhz"]) if sim.get("bandwidth_mhz") is not None else None,
        "diagnoses": diagnoses,
    }


def _handle_analyze_gain_efficiency(
    inp: AnalyzeGainEfficiencyInput, _ctx: ToolContext
) -> dict[str, Any]:
    sim = inp.simulation_metrics
    gain = sim.get("gain_dbi")
    dir_dbi = sim.get("directivity_dbi")
    eff = sim.get("efficiency_pct")
    avail = gain is not None or eff is not None or dir_dbi is not None
    return {
        "available": avail,
        "gain_dbi": float(gain) if gain is not None else None,
        "directivity_dbi": float(dir_dbi) if dir_dbi is not None else None,
        "efficiency_pct": float(eff) if eff is not None else None,
        "note": (
            "Far-field metrics extracted."
            if avail
            else "No far-field gain/efficiency metrics in simulation output (port-only run)."
        ),
    }


def _handle_compare_candidates(
    inp: CompareCandidatesInput, ctx: ToolContext
) -> dict[str, Any]:
    target_ghz = inp.center_frequency_hz / 1e9
    all_cands = list(ctx.state.candidate_history)
    if ctx.state.current_candidate and all(
        c.candidate_id != ctx.state.current_candidate.candidate_id for c in all_cands
    ):
        all_cands.append(ctx.state.current_candidate)
    req = dict(ctx.state.requirements)
    req.setdefault("center_frequency_hz", inp.center_frequency_hz)
    req.setdefault("target_s11_db", inp.target_s11_db)
    req.setdefault("target_impedance_ohm", inp.target_impedance_ohm)

    ranked: list[dict[str, Any]] = []
    for c in all_cands:
        sim = c.simulation_metrics
        if not sim:
            continue
        ev = evaluate_candidate_objective(c, req)
        f_res = sim.get("f_res_ghz")
        s11 = sim.get("s11_db")
        z_re = sim.get("z_real", sim.get("z_real_ohm"))
        z_im = sim.get("z_imag", sim.get("z_imag_ohm"))
        z_err = (
            round(impedance_error(float(z_re), float(z_im), inp.target_impedance_ohm), 3)
            if z_re is not None and z_im is not None
            else None
        )
        ranked.append(
            {
                "candidate_id": c.candidate_id,
                "evidence_kind": c.evidence_kind.value if c.evidence_kind else "none",
                "feasible": ev.feasible,
                "objective_score": ev.score,
                "all_requirements_satisfied": ev.all_requirements_satisfied,
                "satisfied_requirements": ev.satisfied_requirements,
                "unsatisfied_requirements": ev.unsatisfied_requirements,
                "missing_metrics": ev.missing_metrics,
                "f_res_ghz": float(f_res) if f_res is not None else None,
                "freq_error_mhz": round(abs(float(f_res) - target_ghz) * 1000.0, 3) if f_res is not None else None,
                "s11_db": float(s11) if s11 is not None else None,
                "impedance_error_ohm": z_err,
                "target_met": ev.all_requirements_satisfied,
            }
        )
    ranked.sort(
        key=lambda r: (
            not r["feasible"],
            not r["all_requirements_satisfied"],
            r["objective_score"],
        )
    )
    return {
        "candidate_count": len(ranked),
        "ranked": ranked,
        "best_candidate_id": ranked[0]["candidate_id"] if ranked else None,
    }


def _handle_run_optimizer(
    inp: RunOptimizerInput, ctx: ToolContext
) -> dict[str, Any]:
    if ctx.state.budget.simulations_exhausted:
        raise ToolBlockedError("Simulation budget exhausted; cannot launch optimizer.")

    if ctx.custom_runner is not None:
        runner = ctx.custom_runner
        lbl = str(getattr(runner, "label", lambda: "MOCK_SIMULATION")()).upper()
        exec_mode = (
            "openems" if "OPENEMS" in lbl else "cst" if "CST" in lbl else "mock"
        )
    elif ctx.solver_mode == "openems" or (
        ctx.solver_mode == "auto" and bool(backend_status().get("available"))
    ):
        if not backend_status().get("available"):
            raise ToolBlockedError(
                "openEMS native solver or CSXCAD bindings are unavailable; cannot launch openEMS optimizer."
            )
        runner = OpenEMSRunner(
            topology=inp.topology,
            output_dir=str(ctx.workspace_dir / "openems_opt"),
            center_freq_ghz=(inp.frequency_min_ghz + inp.frequency_max_ghz) / 2.0,
            target_impedance_ohm=inp.target_impedance_ohm,
            target_s11_db=inp.target_s11_db,
        )
        exec_mode = "openems"
    elif ctx.solver_mode == "mock":
        runner = MockCSTRunner(
            topology=inp.topology,
            center_freq_ghz=(inp.frequency_min_ghz + inp.frequency_max_ghz) / 2.0,
        )
        exec_mode = "mock"
    elif ctx.solver_mode == "cst" and ctx.cst_project_path:
        runner = RealCSTRunner(
            project_path=ctx.cst_project_path,
            output_dir=str(ctx.workspace_dir / "cst_opt"),
        )
        exec_mode = "cst"
    else:
        raise ToolBlockedError(
            "OptimizationPipeline requires an active solver runner (openEMS, CST project, or explicit mock mode)."
        )

    bounds = [
        ParameterBound(
            name=name,
            min_value=max(0.05, val * 0.7),
            max_value=val * 1.3,
            default_value=val,
        )
        for name, val in inp.initial_parameters.items()
        if isinstance(val, (int, float)) and val > 0
    ]
    goal = OptimizationGoalConfig(
        reference_impedance_ohm=inp.target_impedance_ohm,
        frequency_range=FrequencyRange(inp.frequency_min_ghz, inp.frequency_max_ghz),
        early_stop_s11_db=inp.target_s11_db,
    )
    budget_iters = min(inp.max_iterations, max(1, ctx.state.budget.remaining_simulations))
    remaining_sims = max(1, ctx.state.budget.remaining_simulations)

    class _BudgetBoundedRunner:
        def __init__(self, inner: Any, max_calls: int) -> None:
            self._inner = inner
            self._max_calls = max_calls
            self.actual_calls = 0
            self._local_cache: dict[tuple[tuple[str, float], ...], dict[str, float]] = {}

        def label(self) -> str:
            return str(getattr(self._inner, "label", lambda: "MOCK_SIMULATION")())

        def cache_identity(self) -> str:
            return str(getattr(self._inner, "cache_identity", self.label)())

        def run(
            self,
            parameters: dict[str, float],
            freq_min_ghz: float = 2.0,
            freq_max_ghz: float = 3.0,
        ) -> dict[str, float]:
            key = tuple(sorted((k, round(float(v), 6)) for k, v in parameters.items()))
            if key in self._local_cache:
                return dict(self._local_cache[key])
            if self.actual_calls >= self._max_calls:
                return {
                    "f_res_ghz": 0.0,
                    "z_real": 0.0,
                    "z_imag": 0.0,
                    "s11_db": 0.0,
                    "bandwidth_mhz": 0.0,
                    "is_feasible": 0.0,
                    "infeasible": 1.0,
                    "infeasibility_reasons": ["Simulation budget limit reached during optimizer sweep."],
                    "source_label": "INFEASIBLE_GEOMETRY",
                }
            self.actual_calls += 1
            res = dict(self._inner.run(parameters, freq_min_ghz, freq_max_ghz))
            self._local_cache[key] = res
            return dict(res)

    bounded_runner = _BudgetBoundedRunner(runner, remaining_sims)
    cfg = OptimizationPipelineConfig(
        project_name=ctx.state.task_id,
        topology_name=inp.topology,
        goal=goal,
        bounds=bounds,
        output_dir=ctx.workspace_dir / "optimizer",
        max_iterations=budget_iters,
        execution_mode=exec_mode,
    )
    pipeline = OptimizationPipeline(cfg, runner=bounded_runner)
    try:
        res = pipeline.run(initial_params=inp.initial_parameters)
    finally:
        pipeline.cache.close()

    if res.get("status") != "completed" or "best_parameters" not in res or "final" not in res:
        raise OptimizerRunFailedError(
            "Optimizer did not complete "
            f"(status={res.get('status', 'unknown')}, stage={res.get('stage', 'unknown')}): "
            f"{res.get('errors', [])}"
        )

    ev_kind = (
        EvidenceKind.OPENEMS_FDTD.value
        if exec_mode == "openems"
        else EvidenceKind.CST_SIMULATION.value
        if exec_mode == "cst"
        else EvidenceKind.MOCK_SIMULATION.value
    )
    return {
        "best_parameters": {k: float(v) for k, v in res["best_parameters"].items()},
        "final_metrics": res["final"]["result"],
        "total_simulations": max(1, min(remaining_sims, bounded_runner.actual_calls or int(res["total_simulations"]))),
        "evidence_kind": ev_kind,
    }


def _handle_predict_surrogate(
    inp: PredictSurrogateInput, ctx: ToolContext
) -> dict[str, Any]:
    surrogate = ctx.surrogate
    if surrogate is None or not getattr(surrogate, "_fitted", False):
        raise ToolBlockedError("No fitted surrogate model is available.")
    import numpy as np

    row = [float(inp.parameters.get(name, 0.0)) for name in surrogate.feature_names]
    pred = float(surrogate.predict(np.array([row], dtype=np.float64))[0])
    missing_features = [f for f in surrogate.feature_names if f not in inp.parameters]
    uncertain = bool(missing_features)
    limitations = [
        "Surrogate prediction is an approximation and requires EM simulation verification."
    ]
    if missing_features:
        limitations.append(f"Missing feature(s) filled with 0.0: {', '.join(missing_features)}")
    return {
        "target_metric": surrogate.target_metric,
        "predicted_value": round(pred, 6),
        "uncertain": uncertain,
        "limitations": limitations,
        "evidence_kind": EvidenceKind.SURROGATE_PREDICTION.value,
    }


def _handle_verify_design(
    inp: VerifyDesignInput, ctx: ToolContext
) -> dict[str, Any]:
    best_id = ctx.state.optimization_tracker.best_candidate_id
    target_cand = ctx.state.get_candidate(best_id) or ctx.state.current_candidate
    report = verify_candidate(ctx.state, candidate=target_cand, min_feature_mm=inp.min_feature_mm)
    return {"report": report.model_dump(mode="json")}


def build_default_registry() -> ToolRegistry:
    """Create the default standardized registry of antenna-engineering tools."""
    registry = ToolRegistry()
    tools = [
        AgentTool(
            name="parse_requirements",
            description="Parse natural-language prompt and optional YAML/JSON spec into structured RF requirements.",
            input_schema=ParseRequirementsInput,
            output_schema=ParseRequirementsOutput,
            handler=_handle_parse_requirements,
        ),
        AgentTool(
            name="validate_spec",
            description="Validate frequency band, target S11, impedance, and topology compatibility.",
            input_schema=ValidateSpecInput,
            output_schema=ValidateSpecOutput,
            handler=_handle_validate_spec,
        ),
        AgentTool(
            name="analytical_calculations",
            description="Screen candidate topologies and compute closed-form initial sizing estimates.",
            input_schema=AnalyticalCalcInput,
            output_schema=AnalyticalCalcOutput,
            handler=_handle_analytical_calc,
        ),
        AgentTool(
            name="generate_geometry",
            description="Build parameterized antenna geometry (openEMS project or DesignIR).",
            input_schema=GenerateGeometryInput,
            output_schema=GenerateGeometryOutput,
            handler=_handle_generate_geometry,
        ),
        AgentTool(
            name="inspect_or_modify_geometry",
            description="Apply targeted, bounded geometry parameter revisions to the current candidate.",
            input_schema=ModifyGeometryInput,
            output_schema=ModifyGeometryOutput,
            handler=_handle_modify_geometry,
        ),
        AgentTool(
            name="validate_geometry",
            description="Validate dimensions, feed bounds, and manufacturing feature constraints.",
            input_schema=ValidateGeometryInput,
            output_schema=ValidateGeometryOutput,
            handler=_handle_validate_geometry,
        ),
        AgentTool(
            name="run_em_simulation",
            description="Run electromagnetic solver (openEMS, CST, or explicit mock) with strict provenance labeling.",
            input_schema=RunSimulationInput,
            output_schema=RunSimulationOutput,
            handler=_handle_run_simulation,
            requires_solver="em_solver",
        ),
        AgentTool(
            name="analyze_s11_resonance",
            description="Extract resonance frequency, target S11 compliance, and sampled match band.",
            input_schema=AnalyzeS11Input,
            output_schema=AnalyzeS11Output,
            handler=_handle_analyze_s11,
        ),
        AgentTool(
            name="analyze_impedance_bandwidth",
            description="Compute complex impedance error, VSWR, bandwidth, and failure diagnoses.",
            input_schema=AnalyzeImpedanceInput,
            output_schema=AnalyzeImpedanceOutput,
            handler=_handle_analyze_impedance,
        ),
        AgentTool(
            name="analyze_gain_efficiency",
            description="Extract far-field gain, directivity, and radiation efficiency when available.",
            input_schema=AnalyzeGainEfficiencyInput,
            output_schema=AnalyzeGainEfficiencyOutput,
            handler=_handle_analyze_gain_efficiency,
        ),
        AgentTool(
            name="compare_candidates",
            description="Rank simulated candidates across iterations by resonance accuracy and matching.",
            input_schema=CompareCandidatesInput,
            output_schema=CompareCandidatesOutput,
            handler=_handle_compare_candidates,
        ),
        AgentTool(
            name="run_optimizer",
            description="Run bounded staged optimization using OptimizationPipeline.",
            input_schema=RunOptimizerInput,
            output_schema=RunOptimizerOutput,
            handler=_handle_run_optimizer,
            requires_solver="em_solver",
        ),
        AgentTool(
            name="predict_surrogate",
            description="Predict RF metrics with attached scikit-learn surrogate model and report uncertainty.",
            input_schema=PredictSurrogateInput,
            output_schema=PredictSurrogateOutput,
            handler=_handle_predict_surrogate,
        ),
        AgentTool(
            name="verify_design",
            description="Independently verify candidate against requirements while separating estimates from simulations.",
            input_schema=VerifyDesignInput,
            output_schema=VerifyDesignOutput,
            handler=_handle_verify_design,
        ),
    ]
    for t in tools:
        registry.register(t)
    return registry
