"""CST cross-solver validation workflow for the probe-fed patch (``cand_005``).

All CST access goes through Prompt2CST's own ``PlanService`` and ``CSTBridge``:

1. ``prepare_probe_patch_plan`` verifies the frozen openEMS plan's canonical
   SHA-256, adapts it to probe-fed DesignIR and stores an immutable preview
   plan that requires human approval.  It never connects to CST.
2. ``run_probe_patch_validation`` records the explicit approval (single use,
   bound to the plan's content hash), executes the plan in a *new* CST project,
   starts the solver named by the plan, exports S11 and writes metrics, raw
   artifact pointers and a Markdown report.

Every stage records its own outcome and the run stops at the first failure.
``status == "completed"`` and ``evidence_kind == "CST_SIMULATION"`` are set only
when the solver returned, fresh S11 exports were parsed, and the dB curve is
valid.  Metric derivation lives in :mod:`prompt2cst.rf_metrics`.
"""

from __future__ import annotations

import hashlib
import json
import platform
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .cst_bridge import LEARNING_EDITION_LIMITATIONS, default_output_dir, read_cst_solver_log
from .openems_backend import OpenEMSProject
from .probe_fed_patch import (
    TOPOLOGY,
    probe_fed_patch_inputs_from_openems_project,
    probe_fed_patch_to_design_ir,
)
from .rf_metrics import sampled_s11_metrics

LEARNING_EDITION_REGISTER_COMMAND = (
    r'"C:\Program Files\CST Studio Suite 2026\AMD64\CST DESIGN ENVIRONMENT_AMD64.exe" -regserverperuser'
)

CAND_005_CANONICAL_SHA256 = "5a2cabae127a66e184f8f4fd008eaca6a054f83b4d8cbcbfdbd7aed0c193be42"
PLAN_SOURCE_STAGE = "probe_fed_patch_builder"

# Frozen openEMS FDTD results for cand_005 (docs/validated_baseline_cand_005.md),
# all computed with the sampled definitions reproduced by rf_metrics.  Note the
# baseline report lists "VSWR = 1.5707" beside Zin@2.45 GHz, but that value is
# extract_openems_metrics' VSWR from |S11| at *resonance* (-13.0733 dB).
CAND_005_OPENEMS_REFERENCE: dict[str, Any] = {
    "source": "docs/validated_baseline_cand_005.md",
    "evidence_kind": "OPENEMS_FDTD",
    "f0_ghz": 2.45,
    "sample_spacing_mhz": 0.245,
    "resonance_ghz": 2.45294,
    "s11_min_db": -13.0733,
    "s11_at_f0_db": -12.9661,
    "bandwidth_10db_mhz": 38.71,
    "zin_at_f0_real_ohm": 34.0932,
    "zin_at_f0_imag_ohm": 10.4746,
    "zin_at_resonance_real_ohm": 33.4765,
    "zin_at_resonance_imag_ohm": 8.6033,
    "vswr_at_resonance": 1.5707,
}

# Frozen baseline locations that validation output must never overlap.
DEFAULT_PROTECTED_PATHS: tuple[Path, ...] = (default_output_dir() / "agent_patch_openems",)
# Files that mark an agent workspace or real solver evidence.
_PROTECTED_MARKERS = ("agent_checkpoint.json", "results.json", "solver.log")


class ValidationSetupError(RuntimeError):
    """Raised when inputs for the CST validation workflow are unsafe or invalid."""


# ---------------------------------------------------------------------------
# Plan preparation (no CST access)
# ---------------------------------------------------------------------------


def load_frozen_openems_plan(plan_path: str | Path, expected_sha256: str) -> OpenEMSProject:
    """Load an openEMS plan read-only and require an exact canonical hash match."""
    path = Path(plan_path)
    if not path.is_file():
        raise ValidationSetupError(f"openEMS plan not found: {path}")
    project = OpenEMSProject.model_validate(json.loads(path.read_text(encoding="utf-8")))
    actual = project.canonical_sha256
    if actual != expected_sha256:
        raise ValidationSetupError(
            f"openEMS plan hash mismatch for {path}: expected {expected_sha256}, got {actual}"
        )
    return project


def build_probe_patch_design(
    plan_path: str | Path,
    expected_sha256: str = CAND_005_CANONICAL_SHA256,
    *,
    project_name: str = "cst_validation_cand_005",
    sweep_start_ghz: float = 2.2,
    sweep_stop_ghz: float = 2.7,
    solver_type: str = "time_domain",
    mesh: Any = None,
):
    project = load_frozen_openems_plan(plan_path, expected_sha256)
    inputs = probe_fed_patch_inputs_from_openems_project(
        project, sweep_start_ghz=sweep_start_ghz, sweep_stop_ghz=sweep_stop_ghz
    )
    return probe_fed_patch_to_design_ir(
        inputs,
        project_name,
        source_reference=f"openems_plan_sha256:{expected_sha256}",
        solver_type=solver_type,
        mesh=mesh,
    )


def design_ir_sha256(design: Any) -> str:
    """SHA-256 of a DesignIR's canonical JSON (sorted keys, compact separators).

    Independent of plan ID, approval and timestamps, so identical designs share
    one key across runs and solvers (the basis for duplicate detection).
    """
    payload = json.dumps(design.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def ensure_safe_output_dir(
    output_dir: str | Path,
    protected_paths: list[str | Path] | tuple[str | Path, ...] = (),
) -> Path:
    """Reject output directories that overlap frozen baselines or solver evidence.

    Overlap means equal to, inside, or containing a protected location.  Any
    ancestor holding an agent checkpoint or openEMS solver output is also
    refused, so validation files cannot land inside another experiment.
    """
    out = Path(output_dir).resolve()
    for item in (*DEFAULT_PROTECTED_PATHS, *protected_paths):
        protected = Path(item).resolve()
        protected_dir = protected.parent if protected.suffix else protected
        if out == protected_dir or protected_dir in out.parents or out in protected_dir.parents:
            raise ValidationSetupError(
                f"Output directory {out} overlaps protected artifacts at {protected_dir}"
            )
    for ancestor in (out, *out.parents):
        for marker in _PROTECTED_MARKERS:
            if (ancestor / marker).exists():
                raise ValidationSetupError(
                    f"Output directory {out} lies inside {ancestor}, which holds {marker}"
                )
    return out


def prepare_probe_patch_plan(
    plan_service: Any,
    plan_path: str | Path,
    expected_sha256: str = CAND_005_CANONICAL_SHA256,
    *,
    project_name: str = "cst_validation_cand_005",
    sweep_start_ghz: float = 2.2,
    sweep_stop_ghz: float = 2.7,
    solver_type: str = "time_domain",
    mesh: Any = None,
) -> dict[str, Any]:
    """Store an immutable, approval-gated preview plan. Performs no CST access."""
    design = build_probe_patch_design(
        plan_path,
        expected_sha256,
        project_name=project_name,
        sweep_start_ghz=sweep_start_ghz,
        sweep_stop_ghz=sweep_stop_ghz,
        solver_type=solver_type,
        mesh=mesh,
    )
    preview = plan_service.preview_design_plan(design)
    preview["source_plan"] = str(Path(plan_path).resolve())
    preview["source_plan_sha256"] = expected_sha256
    return preview


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


COMPARED_METRICS: tuple[tuple[str, str], ...] = (
    ("resonance_ghz", "GHz"),
    ("s11_min_db", "dB"),
    ("s11_at_f0_db", "dB"),
    ("bandwidth_10db_mhz", "MHz"),
    ("zin_at_f0_real_ohm", "ohm"),
    ("zin_at_f0_imag_ohm", "ohm"),
    ("zin_at_resonance_real_ohm", "ohm"),
    ("zin_at_resonance_imag_ohm", "ohm"),
    ("vswr_at_resonance", "1"),
)


def compare_with_reference(cst: dict[str, Any], reference: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    unavailable = cst.get("unavailable", {})
    for key, unit in COMPARED_METRICS:
        ref = reference.get(key)
        val = cst.get(key)
        row: dict[str, Any] = {"metric": key, "unit": unit, "openems": ref, "cst": val}
        if isinstance(ref, (int, float)) and isinstance(val, (int, float)):
            row["delta"] = val - ref
            row["relative_delta_pct"] = None if ref == 0 else 100.0 * (val - ref) / abs(ref)
        else:
            row["delta"] = None
            row["relative_delta_pct"] = None
            row["note"] = unavailable.get(key, "unavailable") if val is None else "no reference"
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# CST preflight via CSTBridge
# ---------------------------------------------------------------------------


def run_cst_preflight(bridge: Any, *, solver_test: bool = False, tag: str | None = None) -> dict[str, Any]:
    """Check COM connectivity, project create/save and (optionally) a minimal solve.

    Stops at the first failing step and records its exact error.  The solver
    test uses the transient-solver dipole path already proven on CST 2026 and
    is the only step that exercises solver licence checkout.
    """
    tag = tag or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {
        "schema_version": "1.0",
        "kind": "cst_preflight",
        "created_at": datetime.now(UTC).isoformat(),
        "steps": {},
        "status": "failed",
        "licence_checkout": "unverified",
    }
    steps = report["steps"]
    try:
        status = dict(bridge.status(test_connection=True))
    except Exception as exc:
        steps["com_connection"] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        return report
    steps["com_connection"] = status
    edition = status.get("edition")
    report["cst_edition"] = edition
    if edition in {"learning_edition", "mixed"}:
        report["edition_limitations"] = list(LEARNING_EDITION_LIMITATIONS)
    if not status.get("registered"):
        if status.get("elevated_hides_per_user_registration"):
            report["status"] = "blocked_elevated_process"
        elif edition == "learning_edition":
            report["status"] = "com_not_registered"
            status["error"] = (
                f"No CST COM ProgID is visible to this process (tried {status.get('progid')}). The CST "
                "Studio Suite Learning Edition installer does not register CST's COM server. Register it "
                "per user with CST's own switch, from a non-elevated terminal: "
                f'"{LEARNING_EDITION_REGISTER_COMMAND}". Even when connected, the Learning Edition may '
                "refuse History List writes, macro exports or large meshes."
            )
        else:
            status["error"] = status.get("error") or f"COM ProgID {status.get('progid')} is not registered."
        return report
    if edition in {"learning_edition", "mixed"}:
        report.setdefault("warnings", []).append(
            "A CST Learning Edition installation was detected; its feature limits may cause "
            "history, macro-export or mesh-size failures."
        )
    if not status.get("connected"):
        return report

    try:
        brick = bridge.build_test_brick(f"preflight_{tag}")
        exists = Path(brick["project_path"]).exists()
        steps["project_create_save"] = {**brick, "status": "completed" if exists else "failed"}
        if not exists:
            steps["project_create_save"]["error"] = "SaveAs returned but the project file is missing."
            return report
    except Exception as exc:
        steps["project_create_save"] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        return report

    if not solver_test:
        report["status"] = "completed_without_solver_test"
        return report

    from .design import DipoleInputs, calculate_center_fed_dipole

    try:
        project = bridge.build_center_fed_dipole(
            calculate_center_fed_dipole(DipoleInputs()), f"preflight_dipole_{tag}"
        )
        solve = bridge.run_solver(project["project_path"], solver_type="time_domain")
        extraction = bridge.extract_results(project["project_path"], artifact_tag="preflight")
    except Exception as exc:
        steps["solver_test"] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        return report
    samples = len(extraction.get("raw_extracted", {}).get("ascii_s11_db", []))
    ok = solve.get("status") == "completed" and extraction.get("status") == "completed" and samples > 2
    steps["solver_test"] = {
        "status": "completed" if ok else "failed",
        "project_path": project.get("project_path"),
        "solver": solve,
        "extraction_status": extraction.get("status"),
        "extraction_error": extraction.get("error"),
        "s11_samples": samples,
    }
    if ok:
        report["licence_checkout"] = "solver licence checked out (transient solve completed)"
        report["status"] = "completed"
    return report


# ---------------------------------------------------------------------------
# Approved execution via PlanService + CSTBridge
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")


def _error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def run_probe_patch_validation(
    plan_service: Any,
    bridge: Any,
    *,
    plan_id: str,
    approval_hash: str,
    approved: bool,
    output_dir: str | Path,
    approved_by: str = "prompt2cst_cli",
    solve: bool = True,
    reference: dict[str, Any] | None = None,
    protected_paths: list[str | Path] | tuple[str | Path, ...] = (),
) -> dict[str, Any]:
    """Execute one approved probe-patch plan and record every stage's outcome."""
    reference = reference or CAND_005_OPENEMS_REFERENCE
    summary: dict[str, Any] = {
        "schema_version": "1.1",
        "kind": "cst_probe_patch_validation",
        "created_at": datetime.now(UTC).isoformat(),
        "plan_id": plan_id,
        "approval_hash": approval_hash,
        "output_dir": str(Path(output_dir).resolve()),
        "stages": {},
        "status": "failed",
        "evidence_kind": None,
        "warnings": [],
    }
    stages = summary["stages"]

    # The output location is checked before anything is written.
    try:
        out = ensure_safe_output_dir(output_dir, protected_paths)
    except ValidationSetupError as exc:
        summary["status"] = "unsafe_output_dir"
        stages["output_dir"] = {"status": "rejected", "error": str(exc)}
        return summary
    out.mkdir(parents=True, exist_ok=True)

    def finish() -> dict[str, Any]:
        _write_json(out / "validation_summary.json", summary)
        (out / "validation_report.md").write_text(render_report(summary, reference), encoding="utf-8")
        return summary

    if not approved:
        summary["status"] = "approval_required"
        stages["approval"] = {"status": "skipped", "reason": "Explicit --approve flag not given."}
        return finish()

    # Load the stored plan; tampering, bad identifiers and missing plans stop here.
    try:
        plan = plan_service.get_design_plan(plan_id, approval_hash)
        design = plan_service.get_design_ir(plan_id)
    except Exception as exc:
        summary["status"] = "plan_rejected"
        stages["plan"] = {"status": "rejected", "error": _error(exc)}
        return finish()
    if not plan["approval_hash_matches"]:
        summary["status"] = "approval_hash_mismatch"
        stages["approval"] = {"status": "rejected", "reason": "Approval hash does not match the stored plan."}
        return finish()
    stages_from = {item.source_stage for item in design.source_traceability}
    if design.project.requested_topology != TOPOLOGY or PLAN_SOURCE_STAGE not in stages_from:
        summary["status"] = "plan_rejected"
        stages["plan"] = {"status": "rejected", "error": "Plan is not a probe-fed patch validation plan."}
        return finish()
    if design.solver is None:
        summary["status"] = "plan_rejected"
        stages["plan"] = {"status": "rejected", "error": "Plan has no solver configuration."}
        return finish()
    stages["plan"] = {"status": "verified", "content_hash": plan["approval_hash"]}
    summary["provenance"] = {
        "prompt2cst_version": __version__,
        "python_version": platform.python_version(),
        "plan_content_sha256": plan["approval_hash"],
        "design_ir_sha256": design_ir_sha256(design),
        "source_references": sorted({t.source_reference for t in design.source_traceability}),
    }

    _write_json(out / "design_ir.json", design.model_dump(mode="json"))
    summary["simulation_config"] = {
        "solver": design.solver.model_dump(mode="json"),
        "boundaries": design.boundaries.model_dump(mode="json") if design.boundaries else None,
        "excitations": [e.model_dump(mode="json") for e in design.excitations],
        "parameters": {k: v.model_dump(mode="json") for k, v in design.parameters.items()},
        "materials": [m.model_dump(mode="json") for m in design.materials],
        "mesh": design.mesh.model_dump(mode="json") if design.mesh else None,
        "modelling_notes": list(design.warnings),
    }
    _write_json(out / "simulation_config.json", summary["simulation_config"])

    try:
        approval = plan_service.record_human_approval(plan_id, approval_hash, approved_by=approved_by)
        stages["approval"] = {"status": "completed", **approval}
    except Exception as exc:
        stages["approval"] = {"status": "failed", "error": _error(exc)}
        return finish()

    try:
        execution = plan_service.execute_approved_plan(plan_id, approval_hash, True)
    except Exception as exc:
        stages["project_creation"] = {"status": "failed", "error": _error(exc)}
        return finish()
    stages["project_creation"] = {**execution, "status": str(execution.get("status", "unknown")).lower()}
    if execution.get("status") != "completed" or not execution.get("project_path"):
        return finish()
    project_path = execution["project_path"]
    summary["project_path"] = project_path

    if not solve:
        summary["status"] = "project_created_not_solved"
        return finish()

    solver_type = design.solver.type
    try:
        solver = bridge.run_solver(project_path, solver_type=solver_type)
    except Exception as exc:
        stages["solver"] = {"status": "failed", "solver_type": solver_type, "error": _error(exc)}
        return finish()
    stages["solver"] = dict(solver)
    # CST's own solver log (new project per run) gives the mesh actually used.
    stages["solver"]["solver_log"] = read_cst_solver_log(project_path)
    if solver.get("status") != "completed":
        stages["solver"].update(
            status="failed",
            reported_status=solver.get("status"),
            error=solver.get("error") or "solver did not report completion",
        )
        return finish()
    if not solver.get("solver_api_live_verified", False):
        summary["warnings"].append(
            f"{solver.get('solver_api', solver_type)} has not been confirmed on live CST 2026 before this run."
        )

    try:
        extraction = bridge.extract_results(project_path, artifact_tag="cand_005")
    except Exception as exc:
        stages["extraction"] = {"status": "failed", "error": _error(exc)}
        return finish()
    raw = extraction.get("raw_extracted", {})
    stages["extraction"] = {
        "status": extraction.get("status"),
        "error": extraction.get("error"),
        "ascii_value_label": raw.get("ascii_value_label"),
        "stale_exports_ignored": raw.get("stale_exports_ignored", []),
        "artifacts": {k: raw[k] for k in ("ascii_path", "touchstone_path", "raw_results_path") if k in raw},
    }
    if extraction.get("status") != "completed":
        stages["extraction"]["status"] = "failed"
        return finish()
    if not raw.get("ascii_s11_db"):
        stages["extraction"].update(status="failed", error="No fresh S11 samples were exported.")
        return finish()
    if raw.get("ascii_value_is_db") is not True:
        stages["extraction"].update(
            status="failed",
            error=f"ASCII export is not labelled as dB (label: {raw.get('ascii_value_label')!r}).",
        )
        return finish()

    metrics = sampled_s11_metrics(
        raw["ascii_s11_db"], raw.get("touchstone_s11", []), float(reference["f0_ghz"])
    )
    summary["metrics"] = metrics
    if not metrics["data_valid"]:
        stages["metrics"] = {"status": "failed", "errors": metrics["data_errors"]}
        return finish()
    stages["metrics"] = {"status": "completed", "errors": metrics["data_errors"]}
    summary["comparison"] = compare_with_reference(metrics, reference)
    summary["evidence_kind"] = "CST_SIMULATION"
    summary["status"] = "completed"
    _write_json(out / "cst_metrics.json", {"evidence_kind": "CST_SIMULATION", **metrics})
    return finish()


def _fmt(value: Any, digits: int = 4) -> str:
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return "unavailable" if value is None else str(value)


def render_report(summary: dict[str, Any], reference: dict[str, Any]) -> str:
    lines = [
        "# CST validation: probe-fed patch vs openEMS cand_005",
        "",
        f"- Status: **{summary['status']}**",
        f"- Evidence kind: {summary.get('evidence_kind') or 'none (no valid CST solver result)'}",
        f"- Plan: `{summary['plan_id']}` (approval hash `{summary['approval_hash']}`)",
        f"- CST project: `{summary.get('project_path', 'not created')}`",
        f"- CST solver: {((summary.get('simulation_config') or {}).get('solver') or {}).get('type', 'not configured')}",
        "",
        "## Stages",
        "",
    ]
    for name, stage in summary["stages"].items():
        status = stage.get("status", "unknown") if isinstance(stage, dict) else stage
        err = stage.get("error") if isinstance(stage, dict) else None
        lines.append(f"- {name}: {status}" + (f" — {err}" if err else ""))
    if summary.get("warnings"):
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in summary["warnings"]]
    metrics = summary.get("metrics") or {}
    if summary.get("comparison"):
        spacing = metrics.get("sample_spacing_mhz", {})
        lines += [
            "",
            "## Comparison (actual CST solver output vs frozen openEMS FDTD)",
            "",
            "Both columns use the same sampled definitions (nearest sample, sampled band). "
            f"CST sample spacing: {_fmt(spacing.get('max'), 4)} MHz; openEMS: "
            f"{_fmt(reference.get('sample_spacing_mhz'), 4)} MHz.",
            "",
            "These are raw differences from one CST run. They are not an agreement verdict: "
            "no CST mesh-convergence study has been run and the models differ as listed "
            "under Known modelling differences.",
            "",
            "| Metric | openEMS | CST | Δ | Δ % |",
            "|---|---:|---:|---:|---:|",
        ]
        for row in summary["comparison"]:
            lines.append(
                f"| {row['metric']} ({row['unit']}) | {_fmt(row['openems'])} | {_fmt(row['cst'])} | "
                f"{_fmt(row['delta'])} | {_fmt(row['relative_delta_pct'], 2)} |"
            )
        unavailable = metrics.get("unavailable", {})
        if unavailable:
            lines += ["", "Unavailable from the CST export:", ""]
            lines += [f"- `{k}`: {v}" for k, v in sorted(unavailable.items())]
        consistency = metrics.get("consistency", {})
        lines += ["", f"ASCII/Touchstone consistency: {consistency.get('status', 'unknown')}."]
    else:
        lines += ["", "No valid CST metrics are available, so no cross-solver comparison was made."]
    notes = (summary.get("simulation_config") or {}).get("modelling_notes", [])
    if notes:
        lines += ["", "## Known modelling differences", ""] + [f"- {n}" for n in notes]
    lines += [
        "",
        f"Reference values: {reference.get('source', 'unspecified')} ({reference.get('evidence_kind', '')}).",
        "CST values were not tuned to match openEMS.",
        "",
    ]
    return "\n".join(lines)
