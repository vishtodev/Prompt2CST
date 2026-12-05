"""Consistent, normalized, constraint-aware objective evaluation for antenna candidates.

Treats invalid geometry as infeasible, prevents missing metrics from causing
false convergence, and avoids S11-only improvements that severely degrade
bandwidth, gain, or efficiency.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import Field

from ..optimizer.schema import (
    ObjectiveMetric,
    compute_normalized_metric,
    impedance_error,
    normalized_impedance_error,
    s11_from_impedance,
)
from .state import DesignCandidateRecord, StrictRuntimeModel

INFEASIBLE_SCORE = 1e9


class ObjectiveEvaluation(StrictRuntimeModel):
    """Structured objective and constraint evaluation for one candidate."""

    candidate_id: str
    feasible: bool
    all_requirements_satisfied: bool
    score: float
    satisfied_requirements: list[str] = Field(default_factory=list)
    unsatisfied_requirements: list[str] = Field(default_factory=list)
    unavailable_requirements: list[str] = Field(default_factory=list)
    missing_metrics: list[str] = Field(default_factory=list)
    breakdown: dict[str, float] = Field(default_factory=dict)


def evaluate_candidate_objective(
    candidate: DesignCandidateRecord,
    requirements: dict[str, Any],
    *,
    resonance_tolerance_ghz: float | None = None,
    max_impedance_error_ohm: float = 25.0,
) -> ObjectiveEvaluation:
    """Compute normalized multi-metric objective score and constraint satisfaction.

    Lower score is better. Invalid geometry or missing core simulation metrics
    returns ``feasible=False`` or ``all_requirements_satisfied=False`` so an
    incomplete or invalid candidate never falsely converges or outranks a valid one.
    """
    params = candidate.parameters or {}
    has_invalid_dim = any(
        any(tok in k.lower() for tok in ("length", "width", "height", "radius", "thick"))
        and (not math.isfinite(v) or v <= 0.0)
        for k, v in params.items()
    )
    if candidate.geometry_valid is False or not params or has_invalid_dim:
        return ObjectiveEvaluation(
            candidate_id=candidate.candidate_id,
            feasible=False,
            all_requirements_satisfied=False,
            score=INFEASIBLE_SCORE,
            unsatisfied_requirements=["valid_geometry"],
            missing_metrics=["valid_geometry"],
            breakdown={"infeasible_penalty": INFEASIBLE_SCORE},
        )

    sim = candidate.simulation_metrics or {}
    if not sim:
        return ObjectiveEvaluation(
            candidate_id=candidate.candidate_id,
            feasible=False,
            all_requirements_satisfied=False,
            score=INFEASIBLE_SCORE,
            unsatisfied_requirements=["simulation_metrics"],
            missing_metrics=["f_res_ghz", "s11_db", "z_real", "z_imag"],
            breakdown={"no_simulation": INFEASIBLE_SCORE},
        )

    target_ghz = float(requirements.get("center_frequency_hz", 2.45e9)) / 1e9
    f_min_ghz = float(requirements.get("frequency_min_ghz", target_ghz * 0.95))
    f_max_ghz = float(requirements.get("frequency_max_ghz", target_ghz * 1.05))
    tol_ghz = (
        resonance_tolerance_ghz
        if resonance_tolerance_ghz is not None
        else max(0.015, (f_max_ghz - f_min_ghz) * 0.5)
    )
    target_s11_db = float(requirements.get("target_s11_db", -10.0))
    z0 = float(requirements.get("target_impedance_ohm", 50.0))

    satisfied: list[str] = ["valid_geometry"]
    unsatisfied: list[str] = []
    unavailable: list[str] = []
    missing_metrics: list[str] = []
    breakdown: dict[str, float] = {}

    # 1. Resonant frequency
    f_res_raw = sim.get("f_res_ghz")
    if f_res_raw is None and isinstance(sim.get("best_frequency_hz"), (int, float)):
        f_res_raw = float(sim["best_frequency_hz"]) / 1e9
    if f_res_raw is None or not math.isfinite(float(f_res_raw)):
        missing_metrics.append("f_res_ghz")
        unsatisfied.append("target_frequency")
        breakdown["frequency_missing_penalty"] = 100.0
        f_res_val = None
    else:
        f_res_val = float(f_res_raw)
        freq_err_ghz = abs(f_res_val - target_ghz)
        norm_freq_err = freq_err_ghz / max(1e-6, target_ghz)
        excess_freq = max(0.0, freq_err_ghz - tol_ghz) / max(1e-6, target_ghz)
        breakdown["resonance_norm_error"] = round(norm_freq_err, 6)
        breakdown["resonance_constraint_penalty"] = round(10.0 * excess_freq, 6)
        if freq_err_ghz <= tol_ghz:
            satisfied.append("target_frequency")
        else:
            unsatisfied.append("target_frequency")

    # 2. Impedance & S11
    z_re_raw = sim.get("z_real", sim.get("z_real_ohm"))
    z_im_raw = sim.get("z_imag", sim.get("z_imag_ohm"))
    s11_raw = sim.get("s11_db")
    if (
        s11_raw is None
        and z_re_raw is not None
        and z_im_raw is not None
        and math.isfinite(float(z_re_raw))
        and math.isfinite(float(z_im_raw))
    ):
        s11_raw = s11_from_impedance(float(z_re_raw), float(z_im_raw), z0)

    if s11_raw is None or not math.isfinite(float(s11_raw)):
        missing_metrics.append("s11_db")
        unsatisfied.append("s11")
        breakdown["s11_missing_penalty"] = 100.0
        s11_val = None
        s11_ok = False
    else:
        s11_val = float(s11_raw)
        s11_excess = compute_normalized_metric(
            ObjectiveMetric.S11_DB, {"s11_db": s11_val}, target=target_s11_db, z0=z0
        )
        # Small tie-breaker margin so -18 dB improves smoothly over -11 dB without overpowering constraints
        s11_margin_bonus = max(-0.15, min(0.0, (s11_val - target_s11_db) / 40.0))
        breakdown["s11_constraint_penalty"] = round(3.0 * s11_excess, 6)
        breakdown["s11_margin_term"] = round(s11_margin_bonus, 6)
        s11_ok = s11_val <= target_s11_db
        if s11_ok:
            satisfied.append("s11")
        else:
            unsatisfied.append("s11")

    if (
        z_re_raw is None
        or z_im_raw is None
        or not math.isfinite(float(z_re_raw))
        or not math.isfinite(float(z_im_raw))
    ):
        missing_metrics.extend(["z_real", "z_imag"])
        unsatisfied.append("impedance_matching")
        breakdown["impedance_missing_penalty"] = 10.0
    else:
        z_re = float(z_re_raw)
        z_im = float(z_im_raw)
        z_err = impedance_error(z_re, z_im, z0)
        z_norm = normalized_impedance_error(z_re, z_im, z0)
        z_excess = max(0.0, z_err - max_impedance_error_ohm) / max(1.0, z0)
        breakdown["impedance_norm_error"] = round(0.5 * z_norm, 6)
        breakdown["impedance_constraint_penalty"] = round(2.0 * z_excess, 6)
        if z_err <= max_impedance_error_ohm or s11_ok:
            satisfied.append("impedance_matching")
        else:
            unsatisfied.append("impedance_matching")

    # 3. Bandwidth (required if specified, softly tracked if available)
    req_bw = requirements.get("target_bandwidth_mhz")
    bw_raw = sim.get("bandwidth_mhz")
    if bw_raw is not None and math.isfinite(float(bw_raw)):
        bw_val = float(bw_raw)
        if req_bw is not None:
            bw_deficit = compute_normalized_metric(
                ObjectiveMetric.BANDWIDTH_MHZ, {"bandwidth_mhz": bw_val}, target=float(req_bw)
            )
            breakdown["bandwidth_constraint_penalty"] = round(3.0 * bw_deficit, 6)
            if bw_val >= float(req_bw):
                satisfied.append("bandwidth")
            else:
                unsatisfied.append("bandwidth")
        else:
            # Soft penalty if bandwidth collapses below a minimal 10 MHz reference
            soft_bw = max(0.0, 20.0 - bw_val) / 20.0
            breakdown["bandwidth_soft_term"] = round(0.25 * soft_bw, 6)
    else:
        if req_bw is not None:
            missing_metrics.append("bandwidth_mhz")
            unsatisfied.append("bandwidth")
            unavailable.append("bandwidth")
            breakdown["bandwidth_missing_penalty"] = 50.0
        else:
            unavailable.append("bandwidth")

    # 4. Gain & Efficiency (required if specified, softly guarded if available)
    for metric_key, req_key, label, soft_ref in (
        ("gain_dbi", "target_gain_dbi", "gain", 0.0),
        ("efficiency_pct", "target_efficiency_pct", "efficiency", 50.0),
    ):
        req_val = requirements.get(req_key)
        obs_raw = sim.get(metric_key)
        if obs_raw is not None and math.isfinite(float(obs_raw)):
            obs_val = float(obs_raw)
            if req_val is not None:
                metric_enum = (
                    ObjectiveMetric.GAIN_DBI
                    if metric_key == "gain_dbi"
                    else ObjectiveMetric.EFFICIENCY
                )
                deficit = compute_normalized_metric(
                    metric_enum, {metric_key: obs_val}, target=float(req_val)
                )
                breakdown[f"{label}_constraint_penalty"] = round(3.0 * deficit, 6)
                if obs_val >= float(req_val):
                    satisfied.append(label)
                else:
                    unsatisfied.append(label)
            else:
                # Guard against severe gain/efficiency collapse even when optional
                if metric_key == "gain_dbi":
                    collapse = max(0.0, soft_ref - obs_val) / 5.0
                else:
                    collapse = max(0.0, soft_ref - obs_val) / 50.0
                breakdown[f"{label}_soft_term"] = round(0.5 * collapse, 6)
        else:
            if req_val is not None:
                missing_metrics.append(metric_key)
                unsatisfied.append(label)
                unavailable.append(label)
                breakdown[f"{label}_missing_penalty"] = 50.0
            else:
                unavailable.append(label)

    # Shift score so non-missing valid evaluations are strictly non-negative & comparable
    raw_sum = sum(breakdown.values())
    total_score = round(max(0.0, raw_sum + 0.15), 6)

    # Core metrics (f_res, s11) must be present and no requirements unsatisfied
    core_missing = any(m in missing_metrics for m in ("f_res_ghz", "s11_db"))
    all_ok = (not core_missing) and (len(unsatisfied) == 0)

    return ObjectiveEvaluation(
        candidate_id=candidate.candidate_id,
        feasible=not core_missing,
        all_requirements_satisfied=all_ok,
        score=total_score,
        satisfied_requirements=satisfied,
        unsatisfied_requirements=unsatisfied,
        unavailable_requirements=unavailable,
        missing_metrics=missing_metrics,
        breakdown=breakdown,
    )
