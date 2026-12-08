"""Convert existing approval-gated CST runs into v1 training records (JSON Lines).

Read-only with respect to every simulation folder.  Sources are
``validation_summary.json`` files written by ``cst_validation`` (single runs and
mesh-study levels) together with their sibling ``design_ir.json`` and the raw
ASCII/Touchstone S11 exports they reference.  Metrics are recomputed from
the raw exports with ``prompt2cst.rf_metrics`` and checked against the run
record.

Every S11 export found under the source root is accounted for: converted,
or listed in ``export_summary.json`` with the reason it was skipped.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..cst_bridge import parse_touchstone_s1p, read_cst_ascii_curve, read_cst_solver_log
from ..cst_validation import ensure_safe_output_dir
from ..rf_metrics import sampled_s11_metrics
from .normalize import normalize_patch, reference_patch
from .schema import (
    SCHEMA_VERSION,
    DatasetRecord,
    Failure,
    MeshSettings,
    Outcome,
    PatchGeometryMM,
    Provenance,
    RecordKind,
    SimulationResult,
    SolverSettings,
    Spec,
    Substrate,
)

CONVERTER_VERSION = "1.0"
PROBE_PATCH_TOPOLOGY = "probe-fed rectangular microstrip patch"

# Specifications are not stored in CST run records (only f0 and the -10 dB
# threshold are).  They are registered here per source design, with provenance.
SPEC_REGISTRY: dict[str, dict[str, Any]] = {
    "openems_plan_sha256:5a2cabae127a66e184f8f4fd008eaca6a054f83b4d8cbcbfdbd7aed0c193be42": {
        "f0_ghz": 2.45,
        "target_band_ghz": (2.42, 2.48),
        "s11_max_db": -10.0,
        "source": (
            "cand_005 agent task request 'Design a rectangular patch antenna for 2.42 to 2.48 GHz "
            "with S11 <= -10 dB' (outputs/agent_patch_openems/evaluation_summary.json); f0 is the band centre"
        ),
    },
}

# Run statuses where CST was never asked to do anything: not a simulation attempt.
NOT_ATTEMPTED_STATUSES = {"approval_required", "unsafe_output_dir"}


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_hash(payload: Any, length: int = 24) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def label_outcome(result: SimulationResult, spec: Spec) -> Outcome:
    """Mutually exclusive outcome label; first matching rule wins (see schema docstring)."""
    if result.resonance_at_sweep_edge:
        return Outcome.EDGE_RESONANCE
    if result.s11_min_db is None or result.s11_min_db > spec.s11_max_db:
        return Outcome.NO_MATCH
    if result.s11_at_f0_db is None or result.s11_at_f0_db > spec.s11_max_db:
        return Outcome.OFF_TARGET
    if spec.target_band_ghz is not None:
        band = result.band_containing_f0_ghz
        lo, hi = spec.target_band_ghz
        if band is None or band[0] > lo or band[1] < hi:
            return Outcome.BAND_NOT_COVERED
    return Outcome.SPEC_MET


def _spec_for(design_ir: dict[str, Any], substrate: Substrate) -> Spec | None:
    for trace in design_ir.get("source_traceability", []):
        entry = SPEC_REGISTRY.get(trace.get("source_reference", ""))
        if entry:
            body = {
                "family": "probe_fed_rect_patch",
                "f0_ghz": entry["f0_ghz"],
                "target_band_ghz": entry["target_band_ghz"],
                "s11_max_db": entry["s11_max_db"],
                "substrate": substrate.model_dump(),
                "source": entry["source"],
            }
            return Spec(spec_id=_canonical_hash(body), **body)
    return None


def _geometry(design_ir: dict[str, Any]) -> PatchGeometryMM:
    p = {k: v["value"] for k, v in design_ir["parameters"].items()}
    return PatchGeometryMM(
        patch_length_mm=p["patch_length_mm"],
        patch_width_mm=p["patch_width_mm"],
        feed_offset_from_radiating_edge_mm=p["feed_offset_mm"],
        ground_length_mm=p["ground_length_mm"],
        ground_width_mm=p["ground_width_mm"],
        substrate_height_mm=p["substrate_height_mm"],
        metal_thickness_mm=p["metal_thickness_mm"],
    )


def _substrate(design_ir: dict[str, Any], height_mm: float) -> Substrate:
    dielectrics = [m for m in design_ir["materials"] if m.get("kind") == "dielectric"]
    if len(dielectrics) != 1:
        raise ValueError(f"expected one dielectric material, found {len(dielectrics)}")
    d = dielectrics[0]
    return Substrate(relative_permittivity=d["relative_permittivity"], loss_tangent=d["loss_tangent"] or 0.0,
                     height_mm=height_mm)


def _mesh(design_ir: dict[str, Any], summary: dict[str, Any]) -> MeshSettings:
    cfg = design_ir.get("mesh")
    log = (summary.get("stages", {}).get("solver") or {}).get("solver_log") or {}
    cells, source = log.get("mesh_cells"), "run record solver_log" if log.get("mesh_cells") else None
    if cells is None and summary.get("project_path"):
        fallback = read_cst_solver_log(summary["project_path"])  # read-only
        if fallback.get("mesh_cells"):
            cells, source = fallback["mesh_cells"], "CST Result/Model.log (read at export)"
    if not cfg:
        return MeshSettings(label="cst_default", mesh_cells=cells, mesh_cells_source=source)
    lpw, box = cfg.get("lines_per_wavelength"), cfg.get("cells_per_max_box_edge")
    return MeshSettings(label=f"wave{lpw:g}_box{box:g}" if box else f"wave{lpw:g}",
                        lines_per_wavelength=lpw, cells_per_max_box_edge=box,
                        mesh_cells=cells, mesh_cells_source=source)


def _solver_log_value(summary: dict[str, Any], key: str) -> Any:
    log = (summary.get("stages", {}).get("solver") or {}).get("solver_log") or {}
    if key in log:
        return log[key]
    if summary.get("project_path"):
        return read_cst_solver_log(summary["project_path"]).get(key)
    return None


def _failed_stage(summary: dict[str, Any]) -> tuple[str, str | None]:
    for name, stage in summary.get("stages", {}).items():
        if isinstance(stage, dict) and stage.get("status") in {"failed", "rejected"}:
            return name, stage.get("error") or stage.get("reason")
    return "unknown", None


def convert_summary(summary_path: Path, exported_at: str) -> tuple[DatasetRecord | None, str | None]:
    """Return (record, None) or (None, skip_reason) for one run record."""
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if summary.get("kind") != "cst_probe_patch_validation":
        return None, f"unsupported run record kind {summary.get('kind')!r}"
    status = summary.get("status")
    if status in NOT_ATTEMPTED_STATUSES:
        return None, f"run not attempted (status {status})"
    ir_path = summary_path.parent / "design_ir.json"
    if not ir_path.is_file():
        return None, "no design_ir.json beside the run record"
    design_ir = json.loads(ir_path.read_text(encoding="utf-8"))
    if design_ir.get("project", {}).get("requested_topology") != PROBE_PATCH_TOPOLOGY:
        return None, f"unsupported topology {design_ir.get('project', {}).get('requested_topology')!r}"

    geometry = _geometry(design_ir)
    substrate = _substrate(design_ir, geometry.substrate_height_mm)
    spec = _spec_for(design_ir, substrate)
    if spec is None:
        return None, "no registered specification for this design's source (cannot normalize or label)"
    reference = reference_patch(spec.f0_ghz, substrate)
    normalized = normalize_patch(geometry, reference)
    solver_cfg = design_ir.get("solver") or {}
    solver = SolverSettings(
        solver_type=solver_cfg.get("type", "unknown"),
        frequency_min_ghz=float(solver_cfg.get("frequency_min")),
        frequency_max_ghz=float(solver_cfg.get("frequency_max")),
        boundaries={k: v for k, v in (design_ir.get("boundaries") or {}).items()},
    )
    mesh = _mesh(design_ir, summary)
    design_id = _canonical_hash({"family": spec.family, "geometry_mm": geometry.model_dump(),
                                 "substrate": substrate.model_dump()})
    sim_config_id = _canonical_hash({"solver": solver.model_dump(),
                                     "mesh": [mesh.lines_per_wavelength, mesh.cells_per_max_box_edge]})
    prov_src = summary.get("provenance") or {}
    artifacts = (summary.get("stages", {}).get("extraction") or {}).get("artifacts") or {}

    kind, result, outcome, failure = RecordKind.WORKFLOW_FAILURE, None, None, None
    ascii_path = Path(artifacts["ascii_path"]) if artifacts.get("ascii_path") else None
    ts_path = Path(artifacts["touchstone_path"]) if artifacts.get("touchstone_path") else None
    match = None
    if status == "completed":
        if ascii_path is None or not ascii_path.is_file():
            failure = Failure(stage="raw_exports", status="missing", error="raw ASCII S11 export not found")
        else:
            points = read_cst_ascii_curve(ascii_path)["points"]
            gammas = parse_touchstone_s1p(ts_path) if ts_path and ts_path.is_file() else []
            m = sampled_s11_metrics(points, gammas, spec.f0_ghz, threshold_db=spec.s11_max_db)  # type: ignore[arg-type]
            if not m["data_valid"]:
                failure = Failure(stage="metrics", status="invalid", error="; ".join(m["data_errors"]))
            else:
                ref_m = summary.get("metrics") or {}
                match = all(
                    ref_m.get(k) == m.get(k) for k in ("resonance_ghz", "s11_min_db", "s11_at_f0_db")
                ) and abs(float(ref_m.get("threshold_db", spec.s11_max_db)) - spec.s11_max_db) < 1e-12
                band = m.get("band_10db") or {}
                band_t = ((band["sampled_lower_ghz"], band["sampled_upper_ghz"])
                          if band.get("sampled_lower_ghz") is not None else None)

                def pair(a: str, b: str) -> tuple[float, float] | None:
                    return (m[a], m[b]) if m.get(a) is not None and m.get(b) is not None else None

                result = SimulationResult(
                    data_valid=True,
                    sample_count=m["sample_count"],
                    sweep_ghz=tuple(m["sweep_ghz"]),
                    resonance_ghz=m.get("resonance_ghz"),
                    resonance_at_sweep_edge=bool(m.get("resonance_at_sweep_edge")),
                    s11_min_db=m.get("s11_min_db"),
                    s11_at_f0_db=m.get("s11_at_f0_db"),
                    band_containing_f0_ghz=band_t,
                    bandwidth_containing_f0_mhz=m.get("bandwidth_10db_mhz"),
                    zin_at_f0_ohm=pair("zin_at_f0_real_ohm", "zin_at_f0_imag_ohm"),
                    zin_at_resonance_ohm=pair("zin_at_resonance_real_ohm", "zin_at_resonance_imag_ohm"),
                    vswr_at_resonance=m.get("vswr_at_resonance"),
                    ascii_touchstone_consistency=(m.get("consistency") or {}).get("status"),
                    steady_state_reached=_solver_log_value(summary, "steady_state_reached"),
                    solver_time_s=_solver_log_value(summary, "total_solver_time_s"),
                    unavailable=dict(m.get("unavailable") or {}),
                )
                outcome = label_outcome(result, spec)
                kind = RecordKind.SIMULATION
    else:
        stage, error = _failed_stage(summary)
        failure = Failure(stage=stage, status=str(status), error=error)

    raw_sha = _sha256_file(ascii_path) if ascii_path and ascii_path.is_file() else None
    simulation_id = _canonical_hash({"design_ir": prov_src.get("design_ir_sha256"),
                                     "plan": summary.get("approval_hash"),
                                     "raw": raw_sha})
    provenance = Provenance(
        source_summary_path=str(summary_path.resolve()),
        project_path=summary.get("project_path"),
        plan_id=summary.get("plan_id"),
        plan_content_sha256=summary.get("approval_hash"),
        design_ir_sha256=prov_src.get("design_ir_sha256"),
        raw_ascii_path=str(ascii_path) if ascii_path else None,
        raw_ascii_sha256=raw_sha,
        raw_touchstone_path=str(ts_path) if ts_path else None,
        raw_touchstone_sha256=_sha256_file(ts_path) if ts_path and ts_path.is_file() else None,
        evidence_kind=summary.get("evidence_kind"),
        run_created_at=summary.get("created_at"),
        source_references=tuple(prov_src.get("source_references") or
                                [t.get("source_reference") for t in design_ir.get("source_traceability", [])]),
        summary_metrics_match=match,
        converter_version=CONVERTER_VERSION,
        exported_at=exported_at,
    )
    record = DatasetRecord(
        record_kind=kind,
        record_id=simulation_id,
        design_id=design_id,
        simulation_id=simulation_id,
        simulation_config_id=sim_config_id,
        topology="probe_fed_rect_patch",
        spec=spec,
        geometry_mm=geometry,
        substrate=substrate,
        reference_design=reference,
        normalized=normalized,
        solver=solver,
        mesh=mesh,
        result=result,
        outcome=outcome,
        failure=failure,
        provenance=provenance,
    )
    return record, None


def _skip_reason_for_unlinked(path: Path) -> str:
    if path.name == "sample_test_s11_extracted.txt":
        return "synthetic fixture written by tests/test_validation_phases.py; not CST output"
    if "cst_preflight" in path.parts:
        return "CST preflight test project (dipole); no DesignIR and not a probe-fed patch run"
    return "no run record links this export; provenance unknown"


def export_dataset(source_root: str | Path, out_dir: str | Path, name: str | None = None) -> dict[str, Any]:
    """Write ``records.jsonl`` and ``export_summary.json`` to a new versioned folder."""
    source = Path(source_root).resolve()
    exported_at = datetime.now(UTC).isoformat()
    folder_name = name or f"cst_patch_v{SCHEMA_VERSION.split('.')[0]}_{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    target = ensure_safe_output_dir(Path(out_dir) / folder_name)
    if target.exists():
        raise FileExistsError(f"{target} already exists; dataset exports are never overwritten")

    records: list[DatasetRecord] = []
    skipped: list[dict[str, str]] = []
    linked_exports: set[str] = set()
    summaries = sorted(source.rglob("validation_summary.json"))
    for path in summaries:
        try:
            record, reason = convert_summary(path, exported_at)
        except (ValueError, KeyError, TypeError) as exc:
            record, reason = None, f"conversion error: {type(exc).__name__}: {exc}"
        summary = json.loads(path.read_text(encoding="utf-8"))
        art = (summary.get("stages", {}).get("extraction") or {}).get("artifacts") or {}
        if art.get("ascii_path"):
            linked_exports.add(str(Path(art["ascii_path"]).resolve()).lower())
        if record is None:
            skipped.append({"path": str(path), "reason": reason or "unknown"})
        else:
            records.append(record)
    for export in sorted(source.rglob("*_s11_extracted.txt")):
        if str(export.resolve()).lower() not in linked_exports:
            skipped.append({"path": str(export), "reason": _skip_reason_for_unlinked(export)})

    unique: dict[str, DatasetRecord] = {}
    duplicates = 0
    for record in records:
        if record.simulation_id in unique:
            duplicates += 1
        else:
            unique[record.simulation_id] = record
    ordered = sorted(unique.values(), key=lambda r: (r.design_id, r.mesh.mesh_cells or 0, r.simulation_id))

    target.mkdir(parents=True)
    with (target / "records.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for record in ordered:
            handle.write(record.model_dump_json() + "\n")

    per_design = defaultdict(list)
    for record in ordered:
        per_design[record.design_id].append(record.mesh.label)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "converter_version": CONVERTER_VERSION,
        "exported_at": exported_at,
        "source_root": str(source),
        "output_dir": str(target),
        "run_records_found": len(summaries),
        "records_written": len(ordered),
        "duplicates_dropped": duplicates,
        "records_by_kind": dict(Counter(r.record_kind.value for r in ordered)),
        "outcomes": dict(Counter(r.outcome.value for r in ordered if r.outcome)),
        "unique_designs": len(per_design),
        "unique_specs": len({r.spec.spec_id for r in ordered if r.spec}),
        "unique_simulation_configs": len({r.simulation_config_id for r in ordered}),
        "simulations_per_design": {k: sorted(v) for k, v in per_design.items()},
        "summary_metrics_mismatches": [r.provenance.source_summary_path for r in ordered
                                       if r.provenance.summary_metrics_match is False],
        "skipped": skipped,
        "notes": [
            "Mesh variants and repeated runs share a design_id; they are not independent designs.",
            "Split by spec_id and design_id, never by record, to avoid leakage.",
            "Only record_kind == 'simulation' carries performance values and outcomes.",
        ],
    }
    (target / "export_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
