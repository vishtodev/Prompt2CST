"""CST mesh-convergence study for the frozen cand_005 probe-fed patch.

Every mesh level is a separate, approval-gated PlanService plan executed by
``cst_validation.run_probe_patch_validation`` in its own CST project and output
folder.  Only the CST hexahedral mesh density changes between levels; the
plan step proves this by hashing each level's DesignIR with the mesh and
project name removed.

Workflow
--------
1. ``plan_mesh_study`` (no CST access) creates one plan per level inside a new,
   uniquely named study folder and writes ``manifest.json``.  The convergence
   tolerances are fixed in that manifest before any simulation runs.
2. ``run_mesh_study`` requires explicit approval bound to the manifest's
   SHA-256.  Each level then still passes PlanService's own hash and
   single-use approval checks.  The first failing level stops the study and
   later levels are recorded as not attempted.
3. ``analyze_mesh_study`` compares consecutive completed levels against the
   tolerances.  "converged" requires at least three completed levels, cell
   counts read from CST's own logs that increase strictly, and the finest
   adjacent pair within every tolerance.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from .cst_bridge import CSTBridge, default_output_dir, read_cst_ascii_curve
from .cst_validation import (
    CAND_005_CANONICAL_SHA256,
    CAND_005_OPENEMS_REFERENCE,
    ValidationSetupError,
    ensure_safe_output_dir,
    prepare_probe_patch_plan,
    run_probe_patch_validation,
)
from .design_ir import MeshConfiguration
from .plan_service import PlanService

STUDY_PREFIX = "cst_mesh_convergence_cand_005"
ORIGINAL_RUN_DIR_NAME = "cst_validation_cand_005"
LEARNING_EDITION_CELL_LIMIT = 100_000


@dataclass(frozen=True)
class MeshLevel:
    level: int
    lines_per_wavelength: float  # CST "cells per wavelength", near and far
    cells_per_max_box_edge: float  # CST "cells per max model box edge", near

    @property
    def name(self) -> str:
        return f"L{self.level}_wave{self.lines_per_wavelength:g}_box{self.cells_per_max_box_edge:g}"


# Both knobs scale by the same ratio per level (about 1.15-1.3 in linear
# resolution).  The default-mesh cand_005 run used 19,584 cells, so even
# cubic growth keeps level 5 (~1.5x linear) well below the Learning Edition
# 100,000-cell limit.  The cell counts actually used are read from CST.
MESH_LEVELS: tuple[MeshLevel, ...] = (
    MeshLevel(1, 10, 13),
    MeshLevel(2, 13, 17),
    MeshLevel(3, 16, 21),
    MeshLevel(4, 19, 25),
    MeshLevel(5, 22, 29),
)

# Fixed before any run and written into the manifest.  The resonance tolerance
# is about 0.2 % of 2.45 GHz and under 20 % of the observed 26.9 MHz
# CST/openEMS offset, so a converged study can say whether the mesh explains
# that offset.  Sample spacing is 0.5 MHz.
TOLERANCES: dict[str, float] = {
    "resonance_mhz": 5.0,
    "s11_at_resonance_db": 0.5,
    "s11_at_f0_db": 1.0,
    "zin_at_resonance_real_ohm": 2.0,
    "zin_at_resonance_imag_ohm": 2.0,
    "band_around_resonance_mhz": 3.0,
}

# Metrics that must be available and within tolerance for "converged".
REQUIRED_FOR_CONVERGENCE = (
    "resonance_mhz",
    "s11_at_resonance_db",
    "s11_at_f0_db",
    "zin_at_resonance_real_ohm",
    "zin_at_resonance_imag_ohm",
)


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _fixed_design_sha256(design_ir: dict[str, Any]) -> str:
    """Hash of a DesignIR with the mesh and project name removed."""
    fixed = json.loads(json.dumps(design_ir))
    fixed.pop("mesh", None)
    fixed.get("project", {}).pop("name", None)
    payload = json.dumps(fixed, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def plan_mesh_study(
    openems_plan: str | Path,
    expected_sha256: str = CAND_005_CANONICAL_SHA256,
    *,
    study_dir: str | Path | None = None,
    levels: tuple[MeshLevel, ...] = MESH_LEVELS,
    protected_paths: tuple[str | Path, ...] = (),
) -> dict[str, Any]:
    """Create one approval-gated plan per mesh level. Performs no CST access."""
    if len(levels) < 3:
        raise ValidationSetupError("A mesh study needs at least three levels.")
    study = Path(study_dir) if study_dir else default_output_dir() / f"{STUDY_PREFIX}_{_utc_stamp()}"
    original_run = default_output_dir() / ORIGINAL_RUN_DIR_NAME
    study = ensure_safe_output_dir(study, [openems_plan, original_run, *protected_paths])
    if study.exists():
        raise ValidationSetupError(f"Study folder {study} already exists; mesh studies never reuse a folder.")
    study.mkdir(parents=True)
    service = PlanService(root=study / ".prompt2cst-state")

    entries = []
    fixed_hashes = set()
    for lvl in levels:
        preview = prepare_probe_patch_plan(
            service,
            openems_plan,
            expected_sha256,
            project_name=f"cst_mesh_cand_005_L{lvl.level}",
            solver_type="time_domain",
            mesh=MeshConfiguration(
                lines_per_wavelength=lvl.lines_per_wavelength,
                cells_per_max_box_edge=lvl.cells_per_max_box_edge,
            ),
        )
        if not preview["approval_allowed"]:
            raise ValidationSetupError(f"Mesh level {lvl.level} failed validation: {preview['validation']}")
        design = service.get_design_ir(preview["plan_id"]).model_dump(mode="json")
        fixed_hashes.add(_fixed_design_sha256(design))
        entries.append({
            **asdict(lvl),
            "name": lvl.name,
            "plan_id": preview["plan_id"],
            "approval_hash": preview["approval_hash"],
            "project_name": design["project"]["name"],
            "output_subdir": lvl.name,
        })
    if len(fixed_hashes) != 1:
        raise ValidationSetupError("Mesh levels differ in more than the mesh settings.")

    manifest = {
        "schema_version": "1.0",
        "kind": "cst_mesh_convergence_plan",
        "created_at": datetime.now(UTC).isoformat(),
        "source_plan": str(Path(openems_plan).resolve()),
        "source_plan_sha256": expected_sha256,
        "solver": "time_domain",
        "controlled_variable": "CST hexahedral mesh density (StepsPerWaveNear/Far, StepsPerBoxNear)",
        "fixed_design_sha256": fixed_hashes.pop(),
        "cell_limit": LEARNING_EDITION_CELL_LIMIT,
        "tolerances": TOLERANCES,
        "required_for_convergence": list(REQUIRED_FOR_CONVERGENCE),
        "levels": entries,
    }
    path = study / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return {
        "study_dir": str(study),
        "manifest": manifest,
        "manifest_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def resonance_band(points: list[dict[str, float]], threshold_db: float = -10.0) -> dict[str, Any] | None:
    """Sampled contiguous band at or below ``threshold_db`` around the S11 minimum."""
    if not points:
        return None
    i = min(range(len(points)), key=lambda k: points[k]["value"])
    if points[i]["value"] > threshold_db:
        return None
    lo = hi = i
    while lo > 0 and points[lo - 1]["value"] <= threshold_db:
        lo -= 1
    while hi < len(points) - 1 and points[hi + 1]["value"] <= threshold_db:
        hi += 1
    return {
        "low_ghz": points[lo]["frequency_ghz"],
        "high_ghz": points[hi]["frequency_ghz"],
        "width_mhz": (points[hi]["frequency_ghz"] - points[lo]["frequency_ghz"]) * 1000.0,
        "touches_sweep_edge": lo == 0 or hi == len(points) - 1,
    }


def parabolic_minimum_ghz(points: list[dict[str, float]]) -> float | None:
    """Vertex of the parabola through the S11 minimum and its two neighbours.

    A diagnostic that resolves resonance shifts smaller than the sample spacing;
    the sampled minimum stays the primary metric.
    """
    if len(points) < 3:
        return None
    i = min(range(len(points)), key=lambda k: points[k]["value"])
    if i == 0 or i == len(points) - 1:
        return None
    y0, y1, y2 = points[i - 1]["value"], points[i]["value"], points[i + 1]["value"]
    curvature = y0 - 2 * y1 + y2
    if curvature <= 0:
        return None
    step = points[i + 1]["frequency_ghz"] - points[i]["frequency_ghz"]
    return points[i]["frequency_ghz"] + 0.5 * (y0 - y2) / curvature * step


TREND_METRICS = (
    "resonance_interpolated_ghz",
    "s11_at_resonance_db",
    "zin_at_resonance_real_ohm",
    "zin_at_resonance_imag_ohm",
)


def trend_warnings(completed: list[dict[str, Any]], min_pairs: int = 3) -> list[dict[str, Any]]:
    """Flag metrics that keep drifting in one direction without decaying.

    Reported next to the verdict, never folded into it: the verdict uses only
    the tolerances fixed before the runs.  A metric is flagged when its last
    ``min_pairs`` consecutive changes all have the same sign and the last change
    is at least half the largest of them.
    """
    warnings = []
    for key in TREND_METRICS:
        values = [lvl.get(key) for lvl in completed]
        if len(values) < min_pairs + 1 or not all(isinstance(v, (int, float)) for v in values):
            continue
        deltas = [b - a for a, b in zip(values, values[1:])][-min_pairs:]
        if all(d > 0 for d in deltas) or all(d < 0 for d in deltas):
            if abs(deltas[-1]) >= 0.5 * max(abs(d) for d in deltas):
                warnings.append({
                    "metric": key,
                    "recent_deltas": deltas,
                    "cumulative_change": values[-1] - values[0],
                    "message": f"{key} still changes in the same direction at every refinement "
                               "with no sign of decay; asymptotic convergence is not demonstrated.",
                })
    return warnings


def _level_record(entry: dict[str, Any], summary: dict[str, Any], level_dir: Path) -> dict[str, Any]:
    stages = summary.get("stages", {})
    solver = stages.get("solver", {})
    log = solver.get("solver_log") or {}
    metrics = summary.get("metrics") or {}
    record: dict[str, Any] = {
        "level": entry["level"],
        "name": entry["name"],
        "lines_per_wavelength": entry["lines_per_wavelength"],
        "cells_per_max_box_edge": entry["cells_per_max_box_edge"],
        "plan_id": entry["plan_id"],
        "status": summary.get("status"),
        "failed_stage": next(
            (k for k, v in stages.items() if isinstance(v, dict) and v.get("status") in {"failed", "rejected"}),
            None,
        ),
        "error": next(
            (v.get("error") for v in stages.values() if isinstance(v, dict) and v.get("error")),
            None,
        ),
        "project_path": summary.get("project_path"),
        "output_dir": str(level_dir),
        "mesh_cells": log.get("mesh_cells"),
        "solver_log_available": log.get("available", False),
        "steady_state_reached": log.get("steady_state_reached"),
        "total_solver_time_s": log.get("total_solver_time_s"),
        "solver_elapsed_s": solver.get("elapsed_seconds"),
        "time_steps": log.get("time_steps"),
    }
    if summary.get("status") == "completed":
        record.update({
            "resonance_ghz": metrics.get("resonance_ghz"),
            "s11_at_resonance_db": metrics.get("s11_min_db"),
            "s11_at_f0_db": metrics.get("s11_at_f0_db"),
            "zin_at_resonance_real_ohm": metrics.get("zin_at_resonance_real_ohm"),
            "zin_at_resonance_imag_ohm": metrics.get("zin_at_resonance_imag_ohm"),
            "zin_at_f0_real_ohm": metrics.get("zin_at_f0_real_ohm"),
            "zin_at_f0_imag_ohm": metrics.get("zin_at_f0_imag_ohm"),
            "bandwidth_10db_mhz": metrics.get("bandwidth_10db_mhz"),
            "unavailable": metrics.get("unavailable", {}),
        })
        ascii_path = (stages.get("extraction", {}).get("artifacts") or {}).get("ascii_path")
        band = None
        if ascii_path and Path(ascii_path).is_file():
            points = read_cst_ascii_curve(ascii_path)["points"]
            band = resonance_band(points)  # type: ignore[arg-type]
            record["resonance_interpolated_ghz"] = parabolic_minimum_ghz(points)  # type: ignore[arg-type]
            record["ascii_path"] = ascii_path
        record["band_around_resonance"] = band
        record["band_around_resonance_mhz"] = band["width_mhz"] if band else None
    return record


def _delta(a: Any, b: Any, scale: float = 1.0) -> float | None:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return (b - a) * scale
    return None


def analyze_mesh_study(levels: list[dict[str, Any]], tolerances: dict[str, float] = TOLERANCES) -> dict[str, Any]:
    completed = [lvl for lvl in levels if lvl.get("status") == "completed"]
    pairs = []
    for a, b in zip(completed, completed[1:]):
        deltas = {
            "resonance_mhz": _delta(a.get("resonance_ghz"), b.get("resonance_ghz"), 1000.0),
            "s11_at_resonance_db": _delta(a.get("s11_at_resonance_db"), b.get("s11_at_resonance_db")),
            "s11_at_f0_db": _delta(a.get("s11_at_f0_db"), b.get("s11_at_f0_db")),
            "zin_at_resonance_real_ohm": _delta(a.get("zin_at_resonance_real_ohm"), b.get("zin_at_resonance_real_ohm")),
            "zin_at_resonance_imag_ohm": _delta(a.get("zin_at_resonance_imag_ohm"), b.get("zin_at_resonance_imag_ohm")),
            "band_around_resonance_mhz": _delta(a.get("band_around_resonance_mhz"), b.get("band_around_resonance_mhz")),
        }
        checks = {
            key: ("unavailable" if value is None else ("pass" if abs(value) <= tolerances[key] else "fail"))
            for key, value in deltas.items()
        }
        pairs.append({"from": a["name"], "to": b["name"], "deltas": deltas, "checks": checks})

    cells = [lvl.get("mesh_cells") for lvl in completed]
    cells_known = bool(cells) and all(isinstance(c, int) for c in cells)
    cells_increasing = cells_known and all(x < y for x, y in zip(cells, cells[1:]))
    reasons: list[str] = []
    if len(completed) < 3:
        verdict = "insufficient_levels"
        reasons.append(f"Only {len(completed)} of {len(levels)} levels completed; at least 3 are needed.")
    elif not cells_known:
        verdict = "mesh_not_verified"
        reasons.append("The CST mesh-cell count is missing for at least one completed level.")
    elif not cells_increasing:
        verdict = "mesh_not_applied"
        reasons.append(f"CST mesh-cell counts do not increase across levels: {cells}.")
    else:
        finest = pairs[-1]
        failing = [k for k in REQUIRED_FOR_CONVERGENCE if finest["checks"][k] != "pass"]
        if failing:
            verdict = "not_converged"
            reasons.append(f"Finest pair {finest['from']} -> {finest['to']} outside tolerance or unavailable: {failing}.")
        else:
            verdict = "converged"
            reasons.append(f"Finest pair {finest['from']} -> {finest['to']} is within every required tolerance.")
    unsteady = [lvl["name"] for lvl in completed if lvl.get("steady_state_reached") is False]
    if unsteady:
        reasons.append(f"Steady-state energy criterion not met at: {unsteady}.")
        if verdict == "converged":
            verdict = "not_converged"
    over_limit = [lvl["name"] for lvl in completed if (lvl.get("mesh_cells") or 0) > LEARNING_EDITION_CELL_LIMIT]
    res = [lvl.get("resonance_ghz") for lvl in completed]
    monotonic = None
    if len(res) >= 3 and all(isinstance(r, (int, float)) for r in res):
        diffs = [y - x for x, y in zip(res, res[1:])]
        monotonic = all(d >= 0 for d in diffs) or all(d <= 0 for d in diffs)
    trends = trend_warnings(completed)
    qualifications = [t["message"] for t in trends]
    finest_cells = cells[-1] if cells_known and cells else None
    if finest_cells and finest_cells > 0.8 * LEARNING_EDITION_CELL_LIMIT:
        qualifications.append(
            f"The finest level used {finest_cells:,} cells ({100 * finest_cells / LEARNING_EDITION_CELL_LIMIT:.0f} % "
            f"of the Learning Edition limit of {LEARNING_EDITION_CELL_LIMIT:,}), so no finer level can confirm the trend."
        )
    return {
        "verdict": verdict,
        "reasons": reasons,
        "qualifications": qualifications,
        "trend_warnings": trends,
        "completed_levels": len(completed),
        "attempted_levels": sum(1 for lvl in levels if lvl.get("status") != "not_attempted"),
        "mesh_cells": cells,
        "cells_strictly_increasing": cells_increasing,
        "resonance_monotonic": monotonic,
        "levels_over_cell_limit": over_limit,
        "pairs": pairs,
        "tolerances": tolerances,
    }


def run_mesh_study(
    study_dir: str | Path,
    manifest_sha256: str,
    *,
    approved: bool,
    approved_by: str = "prompt2cst_cli",
    bridge_factory: Callable[[Path], Any] = lambda out: CSTBridge(output_dir=out),
    reference: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run every planned level through the approval-gated validation workflow."""
    study = Path(study_dir).resolve()
    manifest_path = study / "manifest.json"
    if not manifest_path.is_file():
        return {"status": "manifest_missing", "study_dir": str(study)}
    if hashlib.sha256(manifest_path.read_bytes()).hexdigest() != manifest_sha256:
        return {"status": "manifest_hash_mismatch", "study_dir": str(study)}
    if not approved:
        return {"status": "approval_required", "study_dir": str(study)}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    reference = reference or CAND_005_OPENEMS_REFERENCE
    original_run = default_output_dir() / ORIGINAL_RUN_DIR_NAME

    records: list[dict[str, Any]] = []
    stop = False
    for entry in manifest["levels"]:
        level_dir = study / entry["output_subdir"]
        if stop:
            records.append({**{k: entry[k] for k in ("level", "name", "lines_per_wavelength",
                                                       "cells_per_max_box_edge", "plan_id")},
                            "status": "not_attempted"})
            continue
        if level_dir.exists():
            records.append({**{k: entry[k] for k in ("level", "name", "plan_id")}, "status": "refused",
                            "error": f"{level_dir} already exists; results are never overwritten."})
            stop = True
            continue
        bridge = bridge_factory(level_dir)
        service = PlanService(root=study / ".prompt2cst-state", bridge_factory=lambda b=bridge: b)
        summary = run_probe_patch_validation(
            service,
            bridge,
            plan_id=entry["plan_id"],
            approval_hash=entry["approval_hash"],
            approved=True,
            output_dir=level_dir,
            approved_by=approved_by,
            reference=reference,
            protected_paths=(original_run,),
        )
        record = _level_record(entry, summary, level_dir)
        records.append(record)
        if record["status"] != "completed":
            stop = True

    analysis = analyze_mesh_study(records, manifest.get("tolerances", TOLERANCES))
    result = {
        "schema_version": "1.0",
        "kind": "cst_mesh_convergence_study",
        "completed_at": datetime.now(UTC).isoformat(),
        "study_dir": str(study),
        "manifest_sha256": manifest_sha256,
        "approved_by": approved_by,
        "levels": records,
        "analysis": analysis,
        "openems_reference": {k: reference.get(k) for k in (
            "resonance_ghz", "s11_min_db", "s11_at_f0_db", "bandwidth_10db_mhz",
            "zin_at_resonance_real_ohm", "zin_at_resonance_imag_ohm", "source")},
        "status": "completed" if analysis["completed_levels"] == len(records) else "incomplete",
    }
    (study / "study_summary.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    plots = write_plots(result, study)
    result["plots"] = plots
    (study / "mesh_convergence_report.md").write_text(render_mesh_report(result), encoding="utf-8")
    (study / "study_summary.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return result


def reanalyze_study(study_dir: str | Path) -> dict[str, Any]:
    """Recompute diagnostics and the report from a finished study's saved files. No CST access.

    Re-reads each completed level's own raw ASCII export (for the interpolated
    resonance), re-runs the analysis with the manifest's tolerances, and rewrites
    ``study_summary.json``, the report and the plots.  Level results themselves
    are not changed.
    """
    study = Path(study_dir).resolve()
    result = json.loads((study / "study_summary.json").read_text(encoding="utf-8"))
    manifest = json.loads((study / "manifest.json").read_text(encoding="utf-8"))
    for lvl in result["levels"]:
        path = lvl.get("ascii_path")
        if lvl.get("status") == "completed" and path and Path(path).is_file():
            lvl["resonance_interpolated_ghz"] = parabolic_minimum_ghz(read_cst_ascii_curve(path)["points"])  # type: ignore[arg-type]
    result["analysis"] = analyze_mesh_study(result["levels"], manifest.get("tolerances", TOLERANCES))
    result["reanalyzed_at"] = datetime.now(UTC).isoformat()
    result["plots"] = write_plots(result, study)
    (study / "study_summary.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    (study / "mesh_convergence_report.md").write_text(render_mesh_report(result), encoding="utf-8")
    return result


def write_plots(result: dict[str, Any], study: Path) -> list[str]:
    """PNG plots of the completed levels; returns file names (empty if matplotlib is unavailable)."""
    done = [lvl for lvl in result["levels"] if lvl.get("status") == "completed" and lvl.get("mesh_cells")]
    if not done:
        return []
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:  # plotting is optional
        return []
    names = []
    cells = [lvl["mesh_cells"] for lvl in done]
    ref = result["openems_reference"]

    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    ax.plot(cells, [lvl["resonance_ghz"] * 1000 for lvl in done], "o-", label="CST resonance (nearest sample)")
    interp = [lvl.get("resonance_interpolated_ghz") for lvl in done]
    if all(isinstance(v, (int, float)) for v in interp):
        ax.plot(cells, [v * 1000 for v in interp], "x--", label="CST resonance (parabolic vertex)")
    if ref.get("resonance_ghz"):
        ax.axhline(ref["resonance_ghz"] * 1000, linestyle="--", color="grey", label="openEMS cand_005 (reference)")
    ax.set_xlabel("CST mesh cells (from Model.log)")
    ax.set_ylabel("Resonant frequency (MHz)")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(study / "resonance_vs_cells.png", dpi=130)
    plt.close(fig)
    names.append("resonance_vs_cells.png")

    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    ax.plot(cells, [lvl["s11_at_resonance_db"] for lvl in done], "o-", label="S11 at resonance")
    ax.plot(cells, [lvl["s11_at_f0_db"] for lvl in done], "s-", label="S11 at 2.45 GHz")
    ax.axhline(-10, linestyle=":", color="grey")
    ax.set_xlabel("CST mesh cells (from Model.log)")
    ax.set_ylabel("S11 (dB)")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(study / "s11_vs_cells.png", dpi=130)
    plt.close(fig)
    names.append("s11_vs_cells.png")

    curves = [lvl for lvl in done if lvl.get("ascii_path") and Path(lvl["ascii_path"]).is_file()]
    if curves:
        fig, ax = plt.subplots(figsize=(6.4, 4.0))
        for lvl in curves:
            pts = read_cst_ascii_curve(lvl["ascii_path"])["points"]
            ax.plot([p["frequency_ghz"] for p in pts], [p["value"] for p in pts],  # type: ignore[index]
                    label=f"{lvl['name']} ({lvl['mesh_cells']:,} cells)")
        ax.axhline(-10, linestyle=":", color="grey")
        ax.axvline(2.45, linestyle="--", color="grey")
        ax.set_xlabel("Frequency (GHz)")
        ax.set_ylabel("S11 (dB)")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(study / "s11_curves.png", dpi=130)
        plt.close(fig)
        names.append("s11_curves.png")
    return names


def _f(value: Any, digits: int = 4) -> str:
    if isinstance(value, bool) or value is None:
        return "n/a" if value is None else str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def render_mesh_report(result: dict[str, Any]) -> str:
    analysis = result["analysis"]
    tol = analysis["tolerances"]
    lines = [
        "# CST mesh-convergence study: frozen cand_005 probe-fed patch",
        "",
        f"- Verdict: **{analysis['verdict']}**",
        f"- Levels completed: {analysis['completed_levels']} of {len(result['levels'])}",
        f"- Study folder: `{result['study_dir']}`",
        f"- Manifest SHA-256 (approval binding): `{result['manifest_sha256']}`",
        "",
        *[f"- {r}" for r in analysis["reasons"]],
        *(["", "Qualifications (diagnostic, not part of the pre-registered verdict):", ""]
          + [f"- {q}" for q in analysis.get("qualifications", [])] if analysis.get("qualifications") else []),
        "",
        "## Tolerances (fixed in the manifest before any run)",
        "",
        "| Quantity (consecutive levels) | Tolerance |",
        "|---|---:|",
        f"| Resonant frequency | {tol['resonance_mhz']} MHz |",
        f"| S11 at resonance | {tol['s11_at_resonance_db']} dB |",
        f"| S11 at 2.45 GHz | {tol['s11_at_f0_db']} dB |",
        f"| Re / Im Zin at resonance | {tol['zin_at_resonance_real_ohm']} / {tol['zin_at_resonance_imag_ohm']} ohm |",
        f"| Sampled -10 dB band around resonance (diagnostic) | {tol['band_around_resonance_mhz']} MHz |",
        "",
        "## Levels",
        "",
        "| Level | Cells/λ | Cells/box edge | Mesh cells | Status | Solver time (s) | Steady state | f_res (GHz) | f_res interp. (GHz) | S11@res (dB) | S11@2.45 (dB) | Zin@res (ohm) | BW@2.45 (MHz) | Band @res (MHz) |",
        "|---|---:|---:|---:|---|---:|---|---:|---:|---:|---:|---|---:|---:|",
    ]
    for lvl in result["levels"]:
        zin = (f"{_f(lvl.get('zin_at_resonance_real_ohm'), 2)} {'+' if (lvl.get('zin_at_resonance_imag_ohm') or 0) >= 0 else '-'} "
               f"j{_f(abs(lvl['zin_at_resonance_imag_ohm']), 2)}") if isinstance(lvl.get("zin_at_resonance_imag_ohm"), float) else "n/a"
        status = lvl.get("status")
        if lvl.get("failed_stage"):
            status = f"{status} ({lvl['failed_stage']})"
        lines.append(
            f"| {lvl['name']} | {_f(lvl.get('lines_per_wavelength'))} | {_f(lvl.get('cells_per_max_box_edge'))} | "
            f"{_f(lvl.get('mesh_cells'))} | {status} | {_f(lvl.get('total_solver_time_s'), 0)} | "
            f"{_f(lvl.get('steady_state_reached'))} | {_f(lvl.get('resonance_ghz'), 5)} | "
            f"{_f(lvl.get('resonance_interpolated_ghz'), 5)} | "
            f"{_f(lvl.get('s11_at_resonance_db'), 3)} | {_f(lvl.get('s11_at_f0_db'), 3)} | {zin} | "
            f"{_f(lvl.get('bandwidth_10db_mhz'), 2)} | {_f(lvl.get('band_around_resonance_mhz'), 2)} |"
        )
    errors = [lvl for lvl in result["levels"] if lvl.get("error")]
    if errors:
        lines += ["", "Errors:", ""] + [f"- {lvl['name']}: {lvl['error']}" for lvl in errors]
    if analysis["pairs"]:
        lines += ["", "## Consecutive-level differences", "",
                  "| Pair | Δf_res (MHz) | ΔS11@res (dB) | ΔS11@2.45 (dB) | ΔRe Zin (ohm) | ΔIm Zin (ohm) | ΔBand (MHz) |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        keys = ("resonance_mhz", "s11_at_resonance_db", "s11_at_f0_db", "zin_at_resonance_real_ohm",
                "zin_at_resonance_imag_ohm", "band_around_resonance_mhz")
        for pair in analysis["pairs"]:
            cells = [f"{_f(pair['deltas'][k], 3)} ({pair['checks'][k]})" for k in keys]
            lines.append(f"| {pair['from']} → {pair['to']} | " + " | ".join(cells) + " |")
    if result.get("plots"):
        lines += ["", "## Plots", ""] + [f"![{p}]({p})" for p in result["plots"]]
    ref = result["openems_reference"]
    done = [lvl for lvl in result["levels"] if lvl.get("status") == "completed"]
    if done:
        fin = done[-1]
        lines += [
            "",
            "## Finest completed level vs the openEMS reference (raw differences)",
            "",
            f"- Resonance: CST {_f(fin.get('resonance_ghz'), 5)} GHz vs openEMS {_f(ref.get('resonance_ghz'), 5)} GHz "
            f"(Δ {_f(_delta(ref.get('resonance_ghz'), fin.get('resonance_ghz'), 1000.0), 1)} MHz).",
            f"- S11 at resonance: CST {_f(fin.get('s11_at_resonance_db'), 3)} dB vs openEMS {_f(ref.get('s11_min_db'), 3)} dB.",
            "",
            "These are not an agreement verdict. Even a converged CST mesh leaves the modelling differences "
            "unassessed: metal thickness (0.035 mm bricks vs zero-thickness sheets), CST expanded-open "
            "boundaries vs openEMS PML, and the ideal discrete port.",
        ]
    lines += [
        "",
        "Cell counts are read from each level's own CST `Result/Model.log`. Values were not tuned.",
        "",
    ]
    return "\n".join(lines)
