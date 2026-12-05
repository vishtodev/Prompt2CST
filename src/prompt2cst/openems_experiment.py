"""Reproducible openEMS microstrip patch baseline-vs-modified optimization experiment.

Prepares inspectable openEMS FDTD inputs for a baseline microstrip patch and
modified geometry candidates, runs genuine full-wave simulation when openEMS is
installed, ranks candidates strictly using the real normalized multi-metric
objective (never fabricated metrics), and persists structured evidence reports.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .agent_runtime.objective import evaluate_candidate_objective
from .agent_runtime.state import DesignCandidateRecord, EvidenceKind
from .design import PatchInputs, calculate_rectangular_patch
from .openems_backend import backend_status, patch_dimensions
from .optimizer.runner import OpenEMSRunner, OpenEMSUnavailableError


def _patch_requirements(
    *,
    center_frequency_hz: float,
    target_s11_db: float,
    target_impedance_ohm: float,
) -> dict[str, Any]:
    center_ghz = center_frequency_hz / 1e9
    return {
        "center_frequency_hz": center_frequency_hz,
        "frequency_min_ghz": round(center_ghz * 0.90, 6),
        "frequency_max_ghz": round(center_ghz * 1.10, 6),
        "target_s11_db": target_s11_db,
        "target_impedance_ohm": target_impedance_ohm,
        "candidate_topologies": ["patch"],
    }


def _build_experiment_candidates(
    *,
    center_frequency_hz: float,
    target_impedance_ohm: float,
) -> list[tuple[str, dict[str, float], str]]:
    center_ghz = center_frequency_hz / 1e9
    design = calculate_rectangular_patch(
        PatchInputs(frequency_ghz=center_ghz, feed_impedance_ohm=target_impedance_ohm)
    )
    base = {
        "patch_length_mm": round(float(design.patch_length_mm), 4),
        "patch_width_mm": round(float(design.patch_width_mm), 4),
        "substrate_height_mm": round(float(design.inputs.substrate_height_mm), 4),
        "feed_offset_mm": round(float(design.inset_depth_mm), 4),
        "relative_permittivity": float(design.inputs.relative_permittivity),
        "loss_tangent": float(design.inputs.loss_tangent),
    }
    length = base["patch_length_mm"]
    feed = base["feed_offset_mm"]
    candidates = [
        ("baseline", dict(base), "Analytical transmission-line baseline sizing"),
        (
            "modified_length_shorter",
            {**base, "patch_length_mm": round(length * 0.96, 4)},
            "Shorten patch length by 4% to test upward resonance shift under FR4 fringing",
        ),
        (
            "modified_length_longer",
            {**base, "patch_length_mm": round(length * 1.04, 4)},
            "Lengthen patch length by 4% to test downward resonance shift",
        ),
        (
            "modified_feed_inward",
            {**base, "feed_offset_mm": round(min(length * 0.45, feed + 1.5), 4)},
            "Shift vertical probe feed 1.5 mm toward patch center to tune Re(Zin)",
        ),
    ]
    return candidates


def run_openems_patch_experiment(
    *,
    center_frequency_hz: float = 2.45e9,
    output_dir: str | Path = "outputs/openems_patch_experiment",
    target_s11_db: float = -10.0,
    target_impedance_ohm: float = 50.0,
    mesh_refinement_factor: float = 1.0,
    timeout_seconds: int = 1200,
    max_runs: int = 5,
    runner: Any | None = None,
) -> dict[str, Any]:
    """Run (or prepare cleanly when offline) a real openEMS patch optimization experiment."""
    if center_frequency_hz <= 0 or not math.isfinite(center_frequency_hz):
        raise ValueError("center_frequency_hz must be positive and finite")
    if max_runs < 1:
        raise ValueError("max_runs must be at least 1")

    root = Path(output_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    reqs = _patch_requirements(
        center_frequency_hz=center_frequency_hz,
        target_s11_db=target_s11_db,
        target_impedance_ohm=target_impedance_ohm,
    )
    f_min_ghz = float(reqs["frequency_min_ghz"])
    f_max_ghz = float(reqs["frequency_max_ghz"])

    active_runner = runner or OpenEMSRunner(
        topology="patch",
        output_dir=str(root / "projects"),
        center_freq_ghz=center_frequency_hz / 1e9,
        target_impedance_ohm=target_impedance_ohm,
        target_s11_db=target_s11_db,
        mesh_refinement_factor=mesh_refinement_factor,
        bandwidth_fraction=0.20,
        timeout_seconds=timeout_seconds,
    )

    # Always prepare inspectable openEMS project artifacts for baseline and initial modified variants
    initial_specs = _build_experiment_candidates(
        center_frequency_hz=center_frequency_hz,
        target_impedance_ohm=target_impedance_ohm,
    )
    prepared: list[dict[str, Any]] = []
    helper_runner = OpenEMSRunner(
        topology="patch",
        output_dir=str(root / "projects"),
        center_freq_ghz=center_frequency_hz / 1e9,
        target_impedance_ohm=target_impedance_ohm,
        target_s11_db=target_s11_db,
        mesh_refinement_factor=mesh_refinement_factor,
        bandwidth_fraction=0.20,
        timeout_seconds=timeout_seconds,
    )
    for name, params, rationale in initial_specs:
        project, cand_dir, written = helper_runner.prepare_project(params, f_min_ghz, f_max_ghz)
        prepared.append(
            {
                "name": name,
                "rationale": rationale,
                "parameters": patch_dimensions(project),
                "project_dir": str(cand_dir),
                "project_sha256": project.canonical_sha256,
                "plan_path": written["plan"],
                "script_path": written["script"],
            }
        )

    host_status = backend_status()
    solver_can_run = runner is not None or bool(host_status.get("available"))
    exact_command = (
        f"python -m prompt2cst openems-patch-experiment --freq {center_frequency_hz / 1e9:.4g} "
        f"--output-dir {output_dir} --max-runs {max_runs}"
    )

    if not solver_can_run:
        summary = {
            "source": "NONE",
            "status": "BACKEND_UNAVAILABLE",
            "executed_real_solver": False,
            "center_frequency_hz": center_frequency_hz,
            "target_s11_db": target_s11_db,
            "target_impedance_ohm": target_impedance_ohm,
            "backend_status": host_status,
            "prepared_candidates": prepared,
            "evaluated_candidates": [],
            "baseline": None,
            "best_candidate": None,
            "comparison": None,
            "exact_run_command": exact_command,
            "remaining_setup_requirements": [
                "Install openEMS and matching CSXCAD Python bindings for CPython 3.11.",
                "Verify solver discovery cleanly with `python -m prompt2cst doctor`.",
                f"Re-run `{exact_command}` to execute live FDTD sweeps.",
            ],
        }
        _write_experiment_artifacts(root, summary)
        return summary

    # Execute genuine openEMS FDTD evaluations (baseline -> adaptive modified -> bracketed candidates)
    evaluated: list[dict[str, Any]] = []
    runs_used = 0
    seen_param_keys: set[tuple[tuple[str, float], ...]] = set()

    def _run_one(name: str, params: dict[str, float], rationale: str) -> dict[str, Any]:
        nonlocal runs_used
        runs_used += 1
        seen_param_keys.add(tuple(sorted((k, round(float(v), 4)) for k, v in params.items())))
        metrics = dict(active_runner.run(params, f_min_ghz, f_max_ghz))
        cand_record = DesignCandidateRecord(
            candidate_id=name,
            iteration=runs_used,
            topology="patch",
            parameters=params,
            geometry_valid=True,
            evidence_kind=EvidenceKind.OPENEMS_FDTD,
            simulation_metrics=metrics,
        )
        ev = evaluate_candidate_objective(cand_record, reqs)
        f_res = metrics.get("f_res_ghz")
        target_ghz = center_frequency_hz / 1e9
        freq_err_mhz = abs(float(f_res) - target_ghz) * 1000.0 if f_res is not None else None
        return {
            "name": name,
            "rationale": rationale,
            "parameters": dict(params),
            "metrics": {
                "f_res_ghz": metrics.get("f_res_ghz"),
                "freq_error_mhz": round(freq_err_mhz, 3) if freq_err_mhz is not None else None,
                "s11_db": metrics.get("s11_db"),
                "z_real": metrics.get("z_real"),
                "z_imag": metrics.get("z_imag"),
                "vswr": metrics.get("vswr"),
                "bandwidth_mhz": metrics.get("bandwidth_mhz"),
                "source_label": metrics.get("source_label"),
            },
            "objective_score": ev.score,
            "feasible": ev.feasible,
            "all_requirements_satisfied": ev.all_requirements_satisfied,
            "satisfied_requirements": ev.satisfied_requirements,
            "unsatisfied_requirements": ev.unsatisfied_requirements,
        }

    try:
        base_name, base_params, base_rationale = initial_specs[0]
        baseline_rec = _run_one(base_name, base_params, base_rationale)
        evaluated.append(baseline_rec)

        # Observation-driven adaptive candidate computed strictly from measured baseline resonance/Zin
        base_f = baseline_rec["metrics"].get("f_res_ghz")
        base_z = baseline_rec["metrics"].get("z_real")
        if runs_used < max_runs and isinstance(base_f, (int, float)) and base_f > 0:
            target_ghz = center_frequency_hz / 1e9
            scale = max(0.75, min(1.30, float(base_f) / target_ghz))
            adaptive_params = dict(base_params)
            adaptive_params["patch_length_mm"] = round(base_params["patch_length_mm"] * scale, 4)
            if isinstance(base_z, (int, float)) and abs(float(base_z) - target_impedance_ohm) > 10.0:
                delta = 1.0 if float(base_z) > target_impedance_ohm else -1.0
                adaptive_params["feed_offset_mm"] = round(
                    max(0.5, min(adaptive_params["patch_length_mm"] * 0.45, base_params["feed_offset_mm"] + delta)),
                    4,
                )
            key = tuple(sorted((k, round(float(v), 4)) for k, v in adaptive_params.items()))
            if key not in seen_param_keys:
                evaluated.append(
                    _run_one(
                        "modified_adaptive_from_baseline",
                        adaptive_params,
                        f"Adaptive scaling L_new={adaptive_params['patch_length_mm']} mm from measured f_res={base_f} GHz",
                    )
                )

        # Evaluate remaining deterministic modified candidates within max_runs
        for name, params, rationale in initial_specs[1:]:
            if runs_used >= max_runs:
                break
            key = tuple(sorted((k, round(float(v), 4)) for k, v in params.items()))
            if key in seen_param_keys:
                continue
            evaluated.append(_run_one(name, params, rationale))
    except OpenEMSUnavailableError as exc:
        summary = {
            "source": "NONE",
            "status": "BACKEND_UNAVAILABLE",
            "executed_real_solver": False,
            "error": str(exc),
            "center_frequency_hz": center_frequency_hz,
            "prepared_candidates": prepared,
            "evaluated_candidates": evaluated,
            "exact_run_command": exact_command,
        }
        _write_experiment_artifacts(root, summary)
        return summary

    feasible = [c for c in evaluated if c["feasible"]]
    best = min(feasible, key=lambda c: c["objective_score"]) if feasible else evaluated[0]
    baseline = evaluated[0]
    comparison = {
        "baseline_name": baseline["name"],
        "best_name": best["name"],
        "improved": best["objective_score"] < baseline["objective_score"],
        "baseline_objective_score": baseline["objective_score"],
        "best_objective_score": best["objective_score"],
        "objective_improvement": round(baseline["objective_score"] - best["objective_score"], 6),
        "baseline_s11_db": baseline["metrics"]["s11_db"],
        "best_s11_db": best["metrics"]["s11_db"],
        "baseline_freq_error_mhz": baseline["metrics"]["freq_error_mhz"],
        "best_freq_error_mhz": best["metrics"]["freq_error_mhz"],
    }

    summary = {
        "source": "OPENEMS_FDTD",
        "status": "COMPLETED",
        "executed_real_solver": True,
        "center_frequency_hz": center_frequency_hz,
        "target_s11_db": target_s11_db,
        "target_impedance_ohm": target_impedance_ohm,
        "runs_executed": runs_used,
        "prepared_candidates": prepared,
        "evaluated_candidates": evaluated,
        "baseline": baseline,
        "best_candidate": best,
        "comparison": comparison,
        "exact_run_command": exact_command,
    }
    _write_experiment_artifacts(root, summary)
    return summary


def _write_experiment_artifacts(root: Path, summary: dict[str, Any]) -> None:
    (root / "experiment_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    lines = [
        "# Prompt2CST openEMS Patch Optimization Experiment",
        "",
        f"- **Status:** `{summary.get('status')}`",
        f"- **Source Provenance:** `{summary.get('source')}`",
        f"- **Real Solver Executed:** `{summary.get('executed_real_solver')}`",
        f"- **Center Frequency:** `{float(summary.get('center_frequency_hz', 0.0)) / 1e9:.4f} GHz`",
        f"- **Prepared Candidates:** `{len(summary.get('prepared_candidates', []))}`",
        f"- **Command:** `{summary.get('exact_run_command')}`",
        "",
    ]
    comp = summary.get("comparison")
    if isinstance(comp, dict):
        lines.extend(
            [
                "## Baseline vs. Best Candidate (Measured openEMS Results)",
                f"- **Baseline:** `{comp['baseline_name']}` | score=`{comp['baseline_objective_score']}` | "
                f"S11=`{comp['baseline_s11_db']} dB` | freq_err=`{comp['baseline_freq_error_mhz']} MHz`",
                f"- **Best:** `{comp['best_name']}` | score=`{comp['best_objective_score']}` | "
                f"S11=`{comp['best_s11_db']} dB` | freq_err=`{comp['best_freq_error_mhz']} MHz`",
                f"- **Improved:** `{comp['improved']}` (delta score=`{comp['objective_improvement']}`)",
                "",
            ]
        )
    reqs = summary.get("remaining_setup_requirements")
    if isinstance(reqs, list) and reqs:
        lines.extend(["## Remaining Setup Requirements", ""])
        lines.extend(f"- {item}" for item in reqs)
    (root / "experiment_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
