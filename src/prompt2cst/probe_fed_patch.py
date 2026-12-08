"""Probe-fed rectangular microstrip patch DesignIR builder.

This is the CST-side counterpart of the openEMS ``patch`` family used by the
frozen ``cand_005`` baseline.  It is deliberately separate from the legacy
``patch_to_design_ir`` adapter, which builds an *inset microstrip-fed* patch
without an excitation and is therefore not equivalent.

Coordinate system (identical to the openEMS builder):

* millimetres, Cartesian, origin at the centre of the ground/substrate top face
  of the ground plane (``z = 0``);
* patch resonant length along ``x``, patch width along ``y``;
* substrate occupies ``0 <= z <= substrate_height_mm``;
* the feed is a vertical edge from the ground (``z = 0``) to the underside of
  the patch (``z = substrate_height_mm``) at
  ``x = -patch_length_mm / 2 + feed_offset_mm``, ``y = 0``.

The openEMS reference uses an ideal 50-ohm lumped port spanning the substrate
(no physical coaxial probe).  The equivalent CST excitation is a discrete
S-parameter port along the same edge, so no metal probe pin is added here.
All coordinates are CST parameter expressions so ``StoreParameter -> Rebuild``
moves the real solids and the port.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from .design_ir import (
    Boundary,
    Brick,
    DesignIR,
    Excitation,
    Material,
    MaterialKind,
    MeshConfiguration,
    Parameter,
    ProjectMetadata,
    SolverConfiguration,
    Traceability,
)

TOPOLOGY = "probe-fed rectangular microstrip patch"

# Known, documented modelling differences against the openEMS patch family.
OPENEMS_EQUIVALENCE_NOTES: tuple[str, ...] = (
    "Patch and ground are PEC bricks of metal_thickness_mm placed outside the "
    "substrate (ground below z=0, patch above the substrate); openEMS uses "
    "zero-thickness PEC sheets. The dielectric gap is unchanged.",
    "Feed is a CST discrete S-parameter port along the openEMS lumped-port edge; "
    "neither model includes a physical coaxial probe pin or connector.",
    "Boundaries are CST 'expanded open'; openEMS uses PML_8 with a quarter-wave "
    "airbox. The CST added-space distance is not controlled by the compiler.",
)

# Solver-specific meshing note appended to the notes above.
MESH_NOTES: dict[str, str] = {
    "time_domain": (
        "CST time-domain (FIT, hexahedral mesh) and openEMS FDTD are both time-domain "
        "methods but use different meshes; no CST mesh-convergence study has been run, "
        "so differences cannot yet be attributed to modelling or discretisation."
    ),
    "frequency_domain": (
        "CST frequency-domain (tetrahedral mesh) differs from openEMS FDTD; results are "
        "comparable only after CST mesh convergence is checked."
    ),
}
SOLVER_TYPES: tuple[str, ...] = tuple(MESH_NOTES)


@dataclass(frozen=True)
class ProbeFedPatchInputs:
    """Physical inputs for a probe-fed rectangular patch on a finite ground."""

    frequency_ghz: float
    patch_length_mm: float
    patch_width_mm: float
    feed_offset_mm: float
    ground_length_mm: float
    ground_width_mm: float
    substrate_height_mm: float
    relative_permittivity: float
    loss_tangent: float
    sweep_start_ghz: float = 2.2
    sweep_stop_ghz: float = 2.7
    metal_thickness_mm: float = 0.035
    port_impedance_ohm: float = 50.0

    def validate(self) -> None:
        values = asdict(self)
        if any(not math.isfinite(float(v)) for v in values.values()):
            raise ValueError("probe-fed patch inputs must be finite")
        positive = (
            "frequency_ghz",
            "patch_length_mm",
            "patch_width_mm",
            "feed_offset_mm",
            "ground_length_mm",
            "ground_width_mm",
            "substrate_height_mm",
            "metal_thickness_mm",
            "port_impedance_ohm",
        )
        bad = [name for name in positive if values[name] <= 0]
        if bad:
            raise ValueError(f"probe-fed patch values must be positive: {', '.join(bad)}")
        if self.relative_permittivity < 1.0:
            raise ValueError("relative_permittivity must be >= 1")
        if not 0.0 <= self.loss_tangent <= 1.0:
            raise ValueError("loss_tangent must lie in [0, 1]")
        if not 0 < self.sweep_start_ghz < self.sweep_stop_ghz:
            raise ValueError("sweep must satisfy 0 < start < stop")
        if not self.sweep_start_ghz <= self.frequency_ghz <= self.sweep_stop_ghz:
            raise ValueError("frequency_ghz must lie inside the sweep")
        if self.ground_length_mm < self.patch_length_mm or self.ground_width_mm < self.patch_width_mm:
            raise ValueError("ground plane must be at least as large as the patch")
        if not self.feed_offset_mm < self.patch_length_mm / 2:
            raise ValueError(
                "feed_offset_mm must lie between the radiating edge and the patch centre"
            )
        if self.metal_thickness_mm >= self.substrate_height_mm:
            raise ValueError("metal_thickness_mm must be thinner than the substrate")

    @property
    def feed_x_mm(self) -> float:
        return -self.patch_length_mm / 2 + self.feed_offset_mm


def probe_fed_patch_to_design_ir(
    inputs: ProbeFedPatchInputs,
    project_name: str = "probe_fed_patch",
    *,
    source_reference: str = "",
    solver_type: str = "time_domain",
    mesh: MeshConfiguration | None = None,
) -> DesignIR:
    """Build validated-schema DesignIR for a probe-fed rectangular patch.

    ``solver_type`` defaults to ``time_domain``: the CST transient solver is the
    path proven live on CST 2026 (including the Learning Edition) and is the same
    method family as the openEMS FDTD baseline.  ``frequency_domain`` remains
    available but its ``FDSolver`` start call is not yet live-verified.
    """
    if solver_type not in SOLVER_TYPES:
        raise ValueError(f"solver_type must be one of {SOLVER_TYPES}, got {solver_type!r}")
    inputs.validate()

    def param(value: float, minimum: float, maximum: float, description: str) -> Parameter:
        return Parameter(
            value=float(value), unit="mm", minimum=minimum, maximum=maximum, description=description
        )

    parameters = {
        "patch_length_mm": param(inputs.patch_length_mm, 0.1, 2000.0, "Resonant patch length along x."),
        "patch_width_mm": param(inputs.patch_width_mm, 0.1, 2000.0, "Patch width along y."),
        "feed_offset_mm": param(
            inputs.feed_offset_mm, 0.001, 1000.0, "Probe distance from the x = -L/2 radiating edge."
        ),
        "ground_length_mm": param(inputs.ground_length_mm, 0.1, 4000.0, "Ground/substrate extent along x."),
        "ground_width_mm": param(inputs.ground_width_mm, 0.1, 4000.0, "Ground/substrate extent along y."),
        "substrate_height_mm": param(inputs.substrate_height_mm, 0.01, 100.0, "Dielectric thickness."),
        "metal_thickness_mm": param(inputs.metal_thickness_mm, 0.001, 10.0, "PEC patch/ground thickness."),
    }
    feed_x = "-patch_length_mm / 2 + feed_offset_mm"
    gx = ("-ground_length_mm / 2", "ground_length_mm / 2")
    gy = ("-ground_width_mm / 2", "ground_width_mm / 2")

    return DesignIR(
        project=ProjectMetadata(
            name=project_name,
            requested_topology=TOPOLOGY,
            description=(
                f"Probe-fed patch, {inputs.frequency_ghz:g} GHz design target, "
                f"discrete {inputs.port_impedance_ohm:g}-ohm feed."
            ),
        ),
        parameters=parameters,
        materials=[
            Material(
                id="substrate_fr4",
                name="Prompt2CST_FR4",
                kind=MaterialKind.DIELECTRIC,
                relative_permittivity=inputs.relative_permittivity,
                loss_tangent=inputs.loss_tangent,
            )
        ],
        geometry=[
            Brick(
                id="substrate",
                name="Substrate",
                material="substrate_fr4",
                x=gx,
                y=gy,
                z=(0, "substrate_height_mm"),
                operation_order=1,
            ),
            Brick(
                id="ground",
                name="Ground",
                material="PEC",
                x=gx,
                y=gy,
                z=("-metal_thickness_mm", 0),
                operation_order=2,
            ),
            Brick(
                id="patch",
                name="Patch",
                material="PEC",
                x=("-patch_length_mm / 2", "patch_length_mm / 2"),
                y=("-patch_width_mm / 2", "patch_width_mm / 2"),
                z=("substrate_height_mm", "substrate_height_mm + metal_thickness_mm"),
                operation_order=3,
            ),
        ],
        excitations=[
            Excitation(
                id="probe_feed",
                type="discrete_port",
                name="Probe_Feed",
                p1=(feed_x, 0, 0),
                p2=(feed_x, 0, "substrate_height_mm"),
                impedance_ohm=inputs.port_impedance_ohm,
                negative_conductor="ground",
                positive_conductor="patch",
            )
        ],
        boundaries=Boundary(
            xmin="expanded_open",
            xmax="expanded_open",
            ymin="expanded_open",
            ymax="expanded_open",
            zmin="expanded_open",
            zmax="expanded_open",
        ),
        solver=SolverConfiguration(
            type=solver_type,
            frequency_min=inputs.sweep_start_ghz,
            frequency_max=inputs.sweep_stop_ghz,
        ),
        requested_outputs=["s_parameters"],
        source_traceability=[
            Traceability(
                source_stage="probe_fed_patch_builder",
                source_reference=source_reference or "ProbeFedPatchInputs",
            )
        ],
        mesh=mesh,
        warnings=[*OPENEMS_EQUIVALENCE_NOTES, MESH_NOTES[solver_type]],
    )


def _box_bounds(primitive: Any) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]]:
    start, stop = primitive.start, primitive.stop
    return tuple((min(a, b), max(a, b)) for a, b in zip(start, stop))  # type: ignore[return-value]


def probe_fed_patch_inputs_from_openems_project(
    project: Any,
    *,
    sweep_start_ghz: float = 2.2,
    sweep_stop_ghz: float = 2.7,
    metal_thickness_mm: float = 0.035,
    tolerance_mm: float = 1e-6,
) -> ProbeFedPatchInputs:
    """Adapt an openEMS ``patch`` project into probe-fed inputs, or fail explicitly.

    Only the exact topology the openEMS patch builder emits is accepted: centred
    ground/substrate/patch boxes and a vertical lumped port from the ground to
    the patch on ``y = 0``.  Anything else raises ``ValueError`` rather than
    being approximated.
    """
    if getattr(project, "family", None) != "patch":
        raise ValueError(f"unsupported openEMS family for probe-fed patch: {getattr(project, 'family', None)!r}")
    if not math.isclose(float(project.unit_m), 1e-3):
        raise ValueError("openEMS project must use millimetre units")
    prims = {p.name: p for p in project.primitives}
    missing = [name for name in ("ground", "substrate", "patch") if name not in prims]
    if missing:
        raise ValueError(f"openEMS patch project is missing primitives: {', '.join(missing)}")
    extra = sorted(set(prims) - {"ground", "substrate", "patch"})
    if extra:
        raise ValueError(f"unsupported extra openEMS primitives: {', '.join(extra)}")
    if any(p.kind != "box" for p in prims.values()):
        raise ValueError("probe-fed patch adapter supports box primitives only")

    materials = {m.name: m for m in project.materials}
    sub_mat = materials.get(prims["substrate"].material)
    if sub_mat is None or sub_mat.kind != "dielectric":
        raise ValueError("substrate must use a dielectric material")
    for name in ("ground", "patch"):
        mat = materials.get(prims[name].material)
        if mat is None or mat.kind != "metal":
            raise ValueError(f"{name} must use a metal (PEC) material")

    (gx0, gx1), (gy0, gy1), (gz0, gz1) = _box_bounds(prims["ground"])
    (sx0, sx1), (sy0, sy1), (sz0, sz1) = _box_bounds(prims["substrate"])
    (px0, px1), (py0, py1), (pz0, pz1) = _box_bounds(prims["patch"])

    def close(a: float, b: float) -> bool:
        return abs(a - b) <= tolerance_mm

    if not (close(gz0, 0) and close(gz1, 0)):
        raise ValueError("ground must be a sheet at z = 0")
    if not (close(sz0, 0) and close(pz0, pz1) and close(pz0, sz1)):
        raise ValueError("substrate must span 0..h and the patch must be a sheet at z = h")
    if not all(close(a, b) for a, b in ((gx0, sx0), (gx1, sx1), (gy0, sy0), (gy1, sy1))):
        raise ValueError("ground and substrate footprints must coincide")
    for lo, hi, label in ((gx0, gx1, "ground x"), (gy0, gy1, "ground y"), (px0, px1, "patch x"), (py0, py1, "patch y")):
        if not close(lo, -hi):
            raise ValueError(f"{label} extent must be centred on the origin")

    port = project.port
    if port.kind != "lumped" or port.direction != "z":
        raise ValueError("feed must be a vertical (z-directed) lumped port")
    (fx0, fx1), (fy0, fy1), (fz0, fz1) = _box_bounds(port)
    if not (close(fx0, fx1) and close(fy0, fy1)):
        raise ValueError("lumped feed must be a single vertical edge")
    if not close(fy0, 0):
        raise ValueError("feed must lie on the patch centre line y = 0")
    if not (close(fz0, 0) and close(fz1, sz1)):
        raise ValueError("feed must run from the ground (z = 0) to the patch (z = h)")
    if not px0 < fx0 < px1:
        raise ValueError("feed must lie under the patch")

    center_ghz = (project.frequency_min_hz + project.frequency_max_hz) / 2e9
    inputs = ProbeFedPatchInputs(
        frequency_ghz=round(center_ghz, 9),
        patch_length_mm=round(px1 - px0, 9),
        patch_width_mm=round(py1 - py0, 9),
        feed_offset_mm=round(fx0 - px0, 9),
        ground_length_mm=round(gx1 - gx0, 9),
        ground_width_mm=round(gy1 - gy0, 9),
        substrate_height_mm=round(sz1 - sz0, 9),
        relative_permittivity=float(sub_mat.epsilon_r),
        loss_tangent=float(sub_mat.loss_tangent),
        sweep_start_ghz=sweep_start_ghz,
        sweep_stop_ghz=sweep_stop_ghz,
        metal_thickness_mm=metal_thickness_mm,
        port_impedance_ohm=float(port.resistance_ohm),
    )
    inputs.validate()
    return inputs
