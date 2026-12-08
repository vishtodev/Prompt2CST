"""Strict, versioned schema for antenna-design training records (v1).

One ``DatasetRecord`` describes one CST simulation attempt of one physical
design under one specification.  Three record kinds keep performance data
apart from everything else:

``simulation``
    The solver completed and fresh exports produced valid S11 metrics.  Only
    these records carry a ``result`` and an ``outcome``.
``workflow_failure``
    A plan was rejected, or creation, solving, extraction or metric
    validation failed.  No performance values are recorded.
``geometry_rejection``
    Deterministic validation refused the design before any CST write.

Identifiers
-----------
``design_id``
    Hash of the physical antenna only (family, geometry in mm, materials).
    Mesh variants, sweeps and repeated runs of the same antenna share it, so
    splits must group by ``design_id`` (and ``spec_id``) to avoid leakage.
``simulation_config_id``
    Hash of solver, sweep, boundaries and mesh settings.
``simulation_id``
    Unique per simulation attempt (DesignIR hash, plan content hash and raw
    export hash).
``spec_id``
    Hash of the target specification.

Outcome labels (simulation records only; first matching rule wins)
------------------------------------------------------------------
1. ``edge_resonance``   - the S11 minimum lies on the first or last sample.
2. ``no_match``         - the S11 minimum is above ``spec.s11_max_db``.
3. ``off_target``       - S11 at f0 is above ``spec.s11_max_db`` (a matched
                          dip exists elsewhere).
4. ``band_not_covered`` - a target band is specified and the contiguous
                          sampled band at or below the threshold that contains
                          f0 does not span it.
5. ``spec_met``         - none of the above.
All comparisons use the sampled values from ``prompt2cst.rf_metrics``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "1.0"
OUTCOME_RULE_VERSION = "1.0"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RecordKind(StrEnum):
    SIMULATION = "simulation"
    WORKFLOW_FAILURE = "workflow_failure"
    GEOMETRY_REJECTION = "geometry_rejection"


class Outcome(StrEnum):
    EDGE_RESONANCE = "edge_resonance"
    NO_MATCH = "no_match"
    OFF_TARGET = "off_target"
    BAND_NOT_COVERED = "band_not_covered"
    SPEC_MET = "spec_met"


class Substrate(StrictModel):
    relative_permittivity: float = Field(gt=1.0)
    loss_tangent: float = Field(ge=0.0)
    height_mm: float = Field(gt=0.0)


class Spec(StrictModel):
    spec_id: str
    family: Literal["probe_fed_rect_patch"]
    f0_ghz: float = Field(gt=0.0)
    target_band_ghz: tuple[float, float] | None = None
    s11_max_db: float = Field(lt=0.0)
    substrate: Substrate
    source: str  # where the specification comes from (provenance, not free text)


class PatchGeometryMM(StrictModel):
    """Physical dimensions exactly as simulated (millimetres)."""

    patch_length_mm: float = Field(gt=0.0)  # along x, the resonant dimension
    patch_width_mm: float = Field(gt=0.0)  # along y
    feed_offset_from_radiating_edge_mm: float = Field(gt=0.0)  # probe x = -L/2 + offset
    ground_length_mm: float = Field(gt=0.0)
    ground_width_mm: float = Field(gt=0.0)
    substrate_height_mm: float = Field(gt=0.0)
    metal_thickness_mm: float = Field(gt=0.0)


class PatchNormalized(StrictModel):
    """Dimensionless coordinates relative to the reference design (reversible)."""

    length_ratio: float  # L / L_ref
    width_ratio: float  # W / W_ref
    feed_inset_ratio: float  # feed offset from radiating edge / (L / 2): 0 = edge, 1 = centre
    ground_margin_x_h: float  # (ground_length - L) / (2 h)
    ground_margin_y_h: float  # (ground_width - W) / (2 h)
    metal_thickness_h: float  # t / h


class ReferenceDesign(StrictModel):
    method: str
    function: str
    inputs: dict[str, float]
    length_mm: float
    width_mm: float
    effective_permittivity: float
    fringing_extension_mm: float
    assumptions: tuple[str, ...]


class SolverSettings(StrictModel):
    solver_type: str
    frequency_min_ghz: float
    frequency_max_ghz: float
    boundaries: dict[str, str | None]


class MeshSettings(StrictModel):
    label: str  # "cst_default" when the plan sets no mesh
    lines_per_wavelength: float | None = None
    cells_per_max_box_edge: float | None = None
    mesh_cells: int | None = None  # from CST's own Result/Model.log
    mesh_cells_source: str | None = None


class SimulationResult(StrictModel):
    data_valid: bool
    sample_count: int
    sweep_ghz: tuple[float, float]
    resonance_ghz: float | None
    resonance_at_sweep_edge: bool
    s11_min_db: float | None
    s11_at_f0_db: float | None
    band_containing_f0_ghz: tuple[float, float] | None
    bandwidth_containing_f0_mhz: float | None
    zin_at_f0_ohm: tuple[float, float] | None
    zin_at_resonance_ohm: tuple[float, float] | None
    vswr_at_resonance: float | None
    ascii_touchstone_consistency: str | None
    steady_state_reached: bool | None
    solver_time_s: float | None
    unavailable: dict[str, str] = Field(default_factory=dict)


class Failure(StrictModel):
    stage: str
    status: str
    error: str | None = None


class Provenance(StrictModel):
    source_summary_path: str
    project_path: str | None
    plan_id: str | None
    plan_content_sha256: str | None
    design_ir_sha256: str | None
    raw_ascii_path: str | None = None
    raw_ascii_sha256: str | None = None
    raw_touchstone_path: str | None = None
    raw_touchstone_sha256: str | None = None
    evidence_kind: str | None
    run_created_at: str | None
    source_references: tuple[str, ...] = ()
    summary_metrics_match: bool | None = None  # recomputed metrics agree with the run record
    converter_version: str
    exported_at: str


class DatasetRecord(StrictModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    outcome_rule_version: str = OUTCOME_RULE_VERSION
    record_kind: RecordKind
    record_id: str
    design_id: str
    simulation_id: str
    simulation_config_id: str
    topology: Literal["probe_fed_rect_patch"]
    spec: Spec | None
    geometry_mm: PatchGeometryMM
    substrate: Substrate
    reference_design: ReferenceDesign
    normalized: PatchNormalized
    solver: SolverSettings
    mesh: MeshSettings
    result: SimulationResult | None = None
    outcome: Outcome | None = None
    failure: Failure | None = None
    provenance: Provenance

    @model_validator(mode="after")
    def _kind_matches_payload(self) -> "DatasetRecord":
        if self.record_kind is RecordKind.SIMULATION:
            if self.result is None or self.failure is not None:
                raise ValueError("simulation records need a result and no failure")
            if self.outcome is None and self.spec is not None:
                raise ValueError("simulation records with a spec need an outcome")
        else:
            if self.result is not None or self.outcome is not None:
                raise ValueError(f"{self.record_kind.value} records must not carry results or outcomes")
            if self.failure is None:
                raise ValueError(f"{self.record_kind.value} records need a failure description")
        return self
