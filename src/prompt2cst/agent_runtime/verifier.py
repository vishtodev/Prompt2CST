"""Independent verification for antenna candidates against task requirements.

Separates analytical estimates, surrogate predictions, mock physics, and genuine
full-wave EM simulation results so a candidate is never reported as verified
without real solver evidence and requirement satisfaction.
"""

from __future__ import annotations

import math
from typing import Any

from ..optimizer.schema import impedance_error, s11_from_impedance
from .state import (
    AntennaTaskState,
    DesignCandidateRecord,
    EvidenceKind,
    VerificationCheck,
    VerificationReport,
    VerificationStatus,
)


def _vswr_from_s11(s11_db: float) -> float:
    gamma = min(max(10.0 ** (s11_db / 20.0), 0.0), 0.999999)
    return (1.0 + gamma) / (1.0 - gamma)


def verify_candidate(
    state: AntennaTaskState,
    candidate: DesignCandidateRecord | None = None,
    *,
    min_feature_mm: float = 0.2,
    resonance_tolerance_ghz: float | None = None,
    max_impedance_error_ohm: float = 25.0,
) -> VerificationReport:
    """Independently verify a candidate against original requirements and constraints."""
    cand = candidate or state.current_candidate
    req = state.requirements or {}
    checks: list[VerificationCheck] = []
    limitations: list[str] = []

    if cand is None:
        return VerificationReport(
            status=VerificationStatus.REJECTED,
            passed=False,
            simulated_verified=False,
            checks=[],
            summary="No candidate geometry exists to verify.",
            limitations=["Candidate generation has not produced any geometry."],
        )

    evidence = cand.evidence_kind
    ev_label = evidence.value if evidence is not None else "none"
    is_real_sim = evidence in {EvidenceKind.OPENEMS_FDTD, EvidenceKind.CST_SIMULATION}
    is_mock_sim = evidence == EvidenceKind.MOCK_SIMULATION

    # 1. Physical dimensions
    dims = cand.parameters
    non_positive = [
        f"{k}={v}"
        for k, v in dims.items()
        if any(tok in k.lower() for tok in ("length", "width", "height", "radius", "thick"))
        and (not math.isfinite(v) or v <= 0.0)
    ]
    max_dim_limit = req.get("max_dimension_mm")
    oversized = []
    if isinstance(max_dim_limit, (int, float)) and max_dim_limit > 0:
        oversized = [
            f"{k}={v:.2f}>{max_dim_limit:.2f}"
            for k, v in dims.items()
            if k.endswith("_mm") and v > float(max_dim_limit)
        ]
    phys_ok = bool(dims) and not non_positive and not oversized and cand.geometry_valid is not False
    checks.append(
        VerificationCheck(
            name="physical_dimensions",
            passed=phys_ok,
            required="finite positive dimensions within envelope",
            observed=dict(dims),
            evidence_kind="geometry",
            detail=(
                "All physical dimensions are positive and within limits."
                if phys_ok
                else f"Invalid dimensions/bounds: {', '.join(non_positive + oversized or cand.geometry_errors or ['missing geometry'])}"
            ),
        )
    )

    # 2. Manufacturing constraints
    mfg_issues: list[str] = []
    for k, v in dims.items():
        if k.endswith("_mm") and not k.startswith("pifa_") and 0 < v < min_feature_mm:
            mfg_issues.append(f"{k}={v:.3f}mm < {min_feature_mm}mm")
    rad_len = dims.get("radiator_length_mm") or dims.get("patch_length_mm")
    feed_off = dims.get("feed_offset_mm")
    if rad_len is not None and feed_off is not None and (feed_off <= 0 or feed_off >= rad_len):
        mfg_issues.append(f"feed_offset_mm={feed_off:.3f} outside (0, {rad_len:.3f})")
    inset = dims.get("inset_depth_mm")
    if rad_len is not None and inset is not None and (inset < 0 or inset >= rad_len / 2.0):
        mfg_issues.append(f"inset_depth_mm={inset:.3f} outside [0, {rad_len / 2.0:.3f})")
    mfg_ok = not mfg_issues
    checks.append(
        VerificationCheck(
            name="manufacturing_constraints",
            passed=mfg_ok,
            required=f"min feature >= {min_feature_mm} mm and valid feed placement",
            observed="ok" if mfg_ok else mfg_issues,
            evidence_kind="geometry",
            detail="Basic geometric manufacturability checks passed." if mfg_ok else "; ".join(mfg_issues),
        )
    )

    sim = cand.simulation_metrics or {}
    if not sim:
        # No simulation executed: inspect surrogate/analytical if present, but never mark verified
        if cand.surrogate_prediction:
            limitations.append(
                "Only surrogate model prediction exists; full-wave EM simulation was not executed."
            )
        else:
            limitations.append(
                "No electromagnetic simulation was executed; only analytical/geometric checks ran."
            )
        checks.append(
            VerificationCheck(
                name="em_simulation",
                passed=False,
                required="full-wave EM simulation",
                observed="not executed",
                evidence_kind=ev_label,
                detail="No solver result available.",
            )
        )
        return VerificationReport(
            status=VerificationStatus.ESTIMATED_ONLY,
            passed=False,
            simulated_verified=False,
            evidence_kind=evidence,
            checks=checks,
            summary="Geometry checked, but design is ESTIMATED_ONLY because no EM solver was executed.",
            limitations=limitations,
        )

    # 3. Target frequency
    target_ghz = float(req.get("center_frequency_hz", 2.45e9)) / 1e9
    f_min_ghz = float(req.get("frequency_min_ghz", target_ghz * 0.95))
    f_max_ghz = float(req.get("frequency_max_ghz", target_ghz * 1.05))
    tol_ghz = resonance_tolerance_ghz if resonance_tolerance_ghz is not None else max(0.015, (f_max_ghz - f_min_ghz) * 0.5)
    f_res = sim.get("f_res_ghz")
    if f_res is None and isinstance(sim.get("best_frequency_hz"), (int, float)):
        f_res = float(sim["best_frequency_hz"]) / 1e9
    if f_res is not None and math.isfinite(float(f_res)):
        f_res_val = float(f_res)
        freq_err = abs(f_res_val - target_ghz)
        freq_ok = freq_err <= tol_ghz
        checks.append(
            VerificationCheck(
                name="target_frequency",
                passed=freq_ok,
                required=f"{target_ghz:.4f} GHz (+/- {tol_ghz * 1000:.1f} MHz)",
                observed=f"{f_res_val:.4f} GHz",
                evidence_kind=ev_label,
                detail=f"Resonance error: {freq_err * 1000:.2f} MHz",
            )
        )
    else:
        freq_ok = False
        checks.append(
            VerificationCheck(
                name="target_frequency",
                passed=False,
                required=f"{target_ghz:.4f} GHz",
                observed=None,
                evidence_kind=ev_label,
                detail="Resonant frequency missing from simulation result.",
            )
        )

    # 4. S11 threshold
    target_s11 = float(req.get("target_s11_db", -10.0))
    z0 = float(req.get("target_impedance_ohm", 50.0))
    s11_val = sim.get("s11_db")
    if s11_val is None and sim.get("z_real") is not None and sim.get("z_imag") is not None:
        s11_val = s11_from_impedance(float(sim["z_real"]), float(sim["z_imag"]), z0)
    if s11_val is not None and math.isfinite(float(s11_val)):
        s11_num = float(s11_val)
        s11_ok = s11_num <= target_s11
        checks.append(
            VerificationCheck(
                name="s11",
                passed=s11_ok,
                required=f"<= {target_s11:.2f} dB",
                observed=f"{s11_num:.2f} dB",
                evidence_kind=ev_label,
                detail=f"S11 is {s11_num:.2f} dB vs target {target_s11:.2f} dB.",
            )
        )
    else:
        s11_ok = False
        checks.append(
            VerificationCheck(
                name="s11",
                passed=False,
                required=f"<= {target_s11:.2f} dB",
                observed=None,
                evidence_kind=ev_label,
                detail="S11 missing from simulation result.",
            )
        )

    # 5. Impedance matching
    z_re = sim.get("z_real", sim.get("z_real_ohm"))
    z_im = sim.get("z_imag", sim.get("z_imag_ohm"))
    if z_re is not None and z_im is not None:
        z_err = impedance_error(float(z_re), float(z_im), z0)
        vswr = float(sim.get("vswr") or (_vswr_from_s11(float(s11_val)) if s11_val is not None else 99.0))
        imp_ok = z_err <= max_impedance_error_ohm or (s11_ok and vswr <= 2.0)
        checks.append(
            VerificationCheck(
                name="impedance_matching",
                passed=imp_ok,
                required=f"|Zin - {z0:.1f}| <= {max_impedance_error_ohm:.1f} ohm or VSWR <= 2.0",
                observed=f"{float(z_re):.2f}{float(z_im):+.2f}j ohm (|err|={z_err:.2f} ohm, VSWR={vswr:.2f})",
                evidence_kind=ev_label,
                detail="Impedance matching within threshold." if imp_ok else "Input impedance mismatch exceeds threshold.",
            )
        )
    else:
        imp_ok = False
        checks.append(
            VerificationCheck(
                name="impedance_matching",
                passed=False,
                required=f"{z0:.1f} ohm",
                observed=None,
                evidence_kind=ev_label,
                detail="Complex impedance missing from simulation output.",
            )
        )

    # 6. Bandwidth
    req_bw = req.get("target_bandwidth_mhz")
    bw = sim.get("bandwidth_mhz")
    if bw is not None and math.isfinite(float(bw)):
        bw_val = float(bw)
        bw_ok = True if req_bw is None else bw_val >= float(req_bw)
        checks.append(
            VerificationCheck(
                name="bandwidth",
                passed=bw_ok,
                required=f">= {req_bw} MHz" if req_bw is not None else "reported",
                observed=f"{bw_val:.2f} MHz",
                evidence_kind=ev_label,
                detail=f"-10 dB bandwidth is {bw_val:.2f} MHz.",
            )
        )
    else:
        bw_ok = None if req_bw is None else False
        checks.append(
            VerificationCheck(
                name="bandwidth",
                passed=bw_ok,
                required=f">= {req_bw} MHz" if req_bw is not None else "optional",
                observed=None,
                evidence_kind=ev_label,
                detail="Bandwidth not evaluated.",
            )
        )

    # 7. Gain & efficiency (optional unless requested)
    for metric_key, req_key, unit in (
        ("gain_dbi", "target_gain_dbi", "dBi"),
        ("efficiency_pct", "target_efficiency_pct", "%"),
    ):
        req_val = req.get(req_key)
        obs_val = sim.get(metric_key)
        if obs_val is not None and math.isfinite(float(obs_val)):
            obs_num = float(obs_val)
            m_ok = True if req_val is None else obs_num >= float(req_val)
            checks.append(
                VerificationCheck(
                    name=metric_key.split("_")[0],
                    passed=m_ok,
                    required=f">= {req_val} {unit}" if req_val is not None else "reported",
                    observed=f"{obs_num:.2f} {unit}",
                    evidence_kind=ev_label,
                    detail=f"{metric_key} = {obs_num:.2f} {unit}.",
                )
            )
        else:
            checks.append(
                VerificationCheck(
                    name=metric_key.split("_")[0],
                    passed=False if req_val is not None else None,
                    required=f">= {req_val} {unit}" if req_val is not None else "not requested (port-only)",
                    observed=None,
                    evidence_kind=ev_label,
                    detail=f"{metric_key} not available (far-field not simulated).",
                )
            )

    mandatory_passed = all(c.passed is True for c in checks if c.passed is not None)

    if is_mock_sim:
        limitations.append(
            "Results come from MOCK_SIMULATION closed-form synthetic physics, NOT a full-wave EM solver."
        )
        return VerificationReport(
            status=VerificationStatus.MOCK_SIMULATED_ONLY,
            passed=False,
            simulated_verified=False,
            evidence_kind=evidence,
            checks=checks,
            summary=(
                "Mock simulation checks passed synthetic criteria, but design is NOT EM-verified."
                if mandatory_passed
                else "Mock simulation failed one or more requirement checks."
            ),
            limitations=limitations,
        )

    if is_real_sim:
        if mandatory_passed:
            return VerificationReport(
                status=VerificationStatus.VERIFIED_SIMULATION,
                passed=True,
                simulated_verified=True,
                evidence_kind=evidence,
                checks=checks,
                summary=f"All mandatory checks passed under {ev_label} simulation.",
                limitations=[
                    "Simulated verification only; physical prototype measurement and manufacturing tolerances remain separate."
                ],
            )
        return VerificationReport(
            status=VerificationStatus.REJECTED,
            passed=False,
            simulated_verified=False,
            evidence_kind=evidence,
            checks=checks,
            summary=f"Candidate failed one or more verification checks under {ev_label}.",
            limitations=["Candidate did not satisfy all mandatory simulated requirements."],
        )

    limitations.append(f"Evidence kind '{ev_label}' is not a full-wave EM simulation.")
    return VerificationReport(
        status=VerificationStatus.ESTIMATED_ONLY,
        passed=False,
        simulated_verified=False,
        evidence_kind=evidence,
        checks=checks,
        summary="Only non-full-wave estimates are available.",
        limitations=limitations,
    )
