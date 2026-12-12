"""Gap randomization (research proposal F2) and build tolerances (F5).

``GapPrior`` is the distribution from which synthetic pre-training tasks draw
``GapParameters``.  ``check_coverage`` tests a prior against full-wave
reference cases in two ways:

* **reachable**: a bounded least-squares fit finds a gap vector inside the
  prior's box that reproduces the reference resonance, R_in and X_in within
  tolerance;
* **typical**: the reference value of each metric lies inside the central
  95 % of the prior-predictive distribution (it is not an outlier the prior
  barely covers).

``ToleranceSpec`` / ``sample_build`` / ``analytic_yield`` perturb a nominal
design with material and manufacturing variation and estimate yield with the
analytic model.  All sampling is seeded and deterministic.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from typing import Any, Sequence

import numpy as np
from scipy import optimize

from .analytic_patch import MODEL_VERSION, GapParameters, patch_core, simulate_patch
from .schema import PatchGeometryMM, Substrate

GAP_PRIOR_VERSION = "gap_prior_v1"
COVERAGE_REPORT_VERSION = "1.0"


@dataclass(frozen=True)
class ParamRange:
    low: float
    high: float
    log: bool = False

    def validate(self, name: str) -> None:
        if not (math.isfinite(self.low) and math.isfinite(self.high) and self.low < self.high):
            raise ValueError(f"{name}: range must be finite with low < high")
        if self.log and self.low <= 0:
            raise ValueError(f"{name}: log-uniform range must be positive")

    def sample(self, rng: np.random.Generator) -> float:
        if self.log:
            return float(math.exp(rng.uniform(math.log(self.low), math.log(self.high))))
        return float(rng.uniform(self.low, self.high))


# Field order is the order of GapParameters minus the fixed dispersion reference.
GAP_FIELDS: tuple[str, ...] = (
    "eps_eff_scale", "fringing_scale", "q_rad_scale", "edge_resistance_scale",
    "feed_reactance_offset_ohm", "eps_r_log_slope",
)


@dataclass(frozen=True)
class GapPrior:
    """Independent per-parameter ranges.  Defaults are ``gap_prior_v1``.

    Calibration (docs/analytic-patch-model.md, docs/gap-randomization.md):
    measured first-order corrections were eps_eff 1.073-1.098, edge
    resistance 0.78-0.85 and feed reactance +0.3 to +6.3 ohm (1 CST design,
    4 openEMS designs).  Ranges cover these with margin and include the
    identity.  Fringing, Q_rad and dispersion are not measured; their ranges
    are wide engineering guesses.
    """

    eps_eff_scale: ParamRange = ParamRange(1.00, 1.16)
    fringing_scale: ParamRange = ParamRange(0.7, 1.5, log=True)
    q_rad_scale: ParamRange = ParamRange(0.7, 1.4, log=True)
    edge_resistance_scale: ParamRange = ParamRange(0.6, 1.1)
    feed_reactance_offset_ohm: ParamRange = ParamRange(-5.0, 15.0)
    eps_r_log_slope: ParamRange = ParamRange(-0.03, 0.0)
    eps_r_reference_ghz: float = 1.0
    version: str = GAP_PRIOR_VERSION

    def validate(self) -> None:
        for name in GAP_FIELDS:
            getattr(self, name).validate(name)
        if not (math.isfinite(self.eps_r_reference_ghz) and self.eps_r_reference_ghz > 0):
            raise ValueError("eps_r_reference_ghz must be finite and positive")
        GapParameters(**{n: getattr(self, n).low for n in GAP_FIELDS},
                      eps_r_reference_ghz=self.eps_r_reference_ghz).validate()

    def sample(self, rng: np.random.Generator) -> GapParameters:
        return self.from_vector([getattr(self, n).sample(rng) for n in GAP_FIELDS])

    def bounds(self) -> tuple[list[float], list[float]]:
        return ([getattr(self, n).low for n in GAP_FIELDS], [getattr(self, n).high for n in GAP_FIELDS])

    def centre(self) -> list[float]:
        out = []
        for n in GAP_FIELDS:
            r = getattr(self, n)
            out.append(math.sqrt(r.low * r.high) if r.log else (r.low + r.high) / 2)
        return out

    def contains(self, gap: GapParameters) -> bool:
        return all(getattr(self, n).low <= getattr(gap, n) <= getattr(self, n).high for n in GAP_FIELDS)

    def from_vector(self, values: Sequence[float]) -> GapParameters:
        return GapParameters(**dict(zip(GAP_FIELDS, (float(v) for v in values))),
                             eps_r_reference_ghz=self.eps_r_reference_ghz)

    def describe(self) -> dict[str, Any]:
        return {"version": self.version, "eps_r_reference_ghz": self.eps_r_reference_ghz,
                "ranges": {n: asdict(getattr(self, n)) for n in GAP_FIELDS}}


@dataclass(frozen=True)
class CoverageTolerance:
    resonance_rel: float = 0.003
    resistance_ohm: float = 2.0
    reactance_ohm: float = 2.0


def _matched(case: dict[str, Any], gap: GapParameters) -> dict[str, float]:
    return patch_core(case["geometry"], case["substrate"], gap=gap).matched_point()


def _residuals(point: dict[str, float], ref: dict[str, Any], tol: CoverageTolerance) -> list[float]:
    return [
        (point["resonance_ghz"] - ref["resonance_ghz"]) / ref["resonance_ghz"] / tol.resonance_rel,
        (point["zin_real_ohm"] - ref["zin_at_resonance_real_ohm"]) / tol.resistance_ohm,
        (point["zin_imag_ohm"] - ref["zin_at_resonance_imag_ohm"]) / tol.reactance_ohm,
    ]


def fit_gap(case: dict[str, Any], prior: GapPrior, tol: CoverageTolerance, starts: int,
            rng: np.random.Generator) -> dict[str, Any]:
    """Bounded least squares inside the prior box, from the centre and random starts."""
    lows, highs = prior.bounds()
    ref = case["reference"]
    best: Any = None
    initial = [prior.centre()] + [[getattr(prior, n).sample(rng) for n in GAP_FIELDS] for _ in range(starts)]
    for x0 in initial:
        try:
            fit = optimize.least_squares(
                lambda x: _residuals(_matched(case, prior.from_vector(x)), ref, tol),
                x0, bounds=(lows, highs), method="trf", x_scale="jac", max_nfev=200)
        except ValueError:
            continue
        if best is None or fit.cost < best.cost:
            best = fit
    if best is None:
        return {"reachable": False, "reason": "every fit start left the model's valid range"}
    residual = [float(r) for r in best.fun]
    gap = prior.from_vector(best.x)
    return {
        "reachable": max(abs(r) for r in residual) <= 1.0,
        "max_abs_normalized_residual": max(abs(r) for r in residual),
        "normalized_residuals": dict(zip(("resonance", "resistance", "reactance"), residual)),
        "fitted_gap": {n: getattr(gap, n) for n in GAP_FIELDS},
        "parameters_at_bound": [n for n, v, lo, hi in zip(GAP_FIELDS, best.x, lows, highs)
                                if min(v - lo, hi - v) <= 1e-6 * max(1.0, abs(hi - lo))],
    }


HELD_OUT_KEYS = ("s11_at_f0_db", "bandwidth_10db_mhz")


def _held_out(case: dict[str, Any], prior: GapPrior, fit: dict[str, Any]) -> dict[str, Any]:
    """Metrics the fit did not use, from the fitted model on the reference's own samples."""
    if "fitted_gap" not in fit:
        return {}
    gap = prior.from_vector([fit["fitted_gap"][n] for n in GAP_FIELDS])
    metrics = simulate_patch(case["geometry"], case["substrate"], case["frequencies_ghz"], gap=gap).metrics(
        case["f0_ghz"])
    out = {}
    for key in HELD_OUT_KEYS:
        ref = case["reference"].get(key)
        model = metrics.get(key)
        out[key] = {"reference": ref, "fitted_model": model,
                    "error": model - ref if ref is not None and model is not None else None}
    return out


def check_coverage(cases: list[dict[str, Any]], prior: GapPrior = GapPrior(), *, samples: int = 400,
                   seed: int = 0, fit_starts: int = 4,
                   tolerance: CoverageTolerance = CoverageTolerance()) -> dict[str, Any]:
    """Reachability and typicality of each reference case under ``prior``."""
    prior.validate()
    if samples < 20:
        raise ValueError("need at least 20 prior samples for percentiles")
    usable = [c for c in cases if all(c["reference"].get(k) is not None for k in
                                      ("resonance_ghz", "zin_at_resonance_real_ohm", "zin_at_resonance_imag_ohm"))]
    if not usable:
        raise ValueError("no reference case has resonance and complex input impedance")
    rng = np.random.default_rng(seed)
    gaps = [prior.sample(rng) for _ in range(samples)]
    rows = []
    for case in usable:
        ref = case["reference"]
        predictive: dict[str, list[float]] = {"resonance_ghz": [], "zin_real_ohm": [], "zin_imag_ohm": []}
        joint_hits = 0
        failed = 0
        for gap in gaps:
            try:
                point = _matched(case, gap)
            except ValueError:
                failed += 1
                continue
            for key in predictive:
                predictive[key].append(point[key])
            if max(abs(r) for r in _residuals(point, ref, tolerance)) <= 1.0:
                joint_hits += 1
        percentiles = {}
        for key, ref_key in (("resonance_ghz", "resonance_ghz"), ("zin_real_ohm", "zin_at_resonance_real_ohm"),
                             ("zin_imag_ohm", "zin_at_resonance_imag_ohm")):
            values = np.asarray(predictive[key])
            percentiles[key] = {
                "reference": ref[ref_key],
                "reference_percentile": float(100 * np.mean(values <= ref[ref_key])),
                "predictive_p2_5": float(np.percentile(values, 2.5)),
                "predictive_p50": float(np.percentile(values, 50)),
                "predictive_p97_5": float(np.percentile(values, 97.5)),
            }
        typical = all(2.5 <= p["reference_percentile"] <= 97.5 for p in percentiles.values())
        fit = fit_gap(case, prior, tolerance, fit_starts, rng)
        rows.append({
            "source": case["source"], "label": case["label"], "design_id": case["design_id"],
            "fit": fit,
            "held_out_metrics": _held_out(case, prior, fit),
            "typical": typical,
            "prior_predictive": percentiles,
            "joint_hit_fraction": joint_hits / max(1, samples - failed),
            "samples_outside_model_range": failed,
        })
    return {
        "report_version": COVERAGE_REPORT_VERSION,
        "model_version": MODEL_VERSION,
        "prior": prior.describe(),
        "samples": samples,
        "seed": seed,
        "tolerance": asdict(tolerance),
        "created_at": datetime.now(UTC).isoformat(),
        "summary": {
            "cases": len(rows),
            "independent_designs": len({r["design_id"] for r in rows}),
            "reachable": sum(r["fit"]["reachable"] for r in rows),
            "typical": sum(r["typical"] for r in rows),
        },
        "cases": rows,
        "notes": [
            "Metrics are the continuous S11 minimum of the model (no sweep sampling) against the "
            "reference's sampled values; sampling error is below 0.25 MHz.",
            "Reachable: a gap inside the prior box reproduces resonance, R_in and X_in within tolerance.",
            "Typical: each reference metric lies in the central 95 % of the prior-predictive distribution.",
            "Held-out metrics (S11 at f0, -10 dB bandwidth) were not fitted; they test whether "
            "the fitted model also reproduces the curve shape, on the reference's own samples.",
            "CST mesh levels of one design are not independent designs.",
        ],
    }


# --- Build tolerances (robust design mode, F5) -------------------------------------------------


@dataclass(frozen=True)
class ToleranceSpec:
    """Standard deviations of independent build variations, truncated at 3 sigma.

    Defaults are illustrative FR4/PCB values, **not vendor data**: eps_r 2 %,
    height 2 %, over-etch 0.02 mm per edge, probe position 0.05 mm, loss
    tangent 10 %.  Over-etch shrinks L and W by twice the etch and moves the
    radiating edge toward the probe.
    """

    eps_r_rel_sd: float = 0.02
    height_rel_sd: float = 0.02
    etch_mm_sd: float = 0.02
    feed_position_mm_sd: float = 0.05
    loss_tangent_rel_sd: float = 0.10
    truncation_sd: float = 3.0

    def validate(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if not (math.isfinite(value) and value >= 0):
                raise ValueError(f"{item.name} must be finite and non-negative")
        if self.truncation_sd <= 0:
            raise ValueError("truncation_sd must be positive")


def _truncated_normal(rng: np.random.Generator, sd: float, limit: float) -> float:
    if sd == 0:
        return 0.0
    while True:
        value = float(rng.normal(0.0, sd))
        if abs(value) <= limit * sd:
            return value


def sample_build(rng: np.random.Generator, geometry: PatchGeometryMM, substrate: Substrate,
                 tol: ToleranceSpec, max_attempts: int = 100) -> tuple[PatchGeometryMM, Substrate]:
    """One manufactured instance of the nominal design."""
    tol.validate()
    t = tol.truncation_sd
    for _ in range(max_attempts):
        height = substrate.height_mm * (1 + _truncated_normal(rng, tol.height_rel_sd, t))
        etch = _truncated_normal(rng, tol.etch_mm_sd, t)
        eps_r = substrate.relative_permittivity * (1 + _truncated_normal(rng, tol.eps_r_rel_sd, t))
        tan_d = substrate.loss_tangent * (1 + _truncated_normal(rng, tol.loss_tangent_rel_sd, t))
        length = geometry.patch_length_mm - 2 * etch
        width = geometry.patch_width_mm - 2 * etch
        offset = geometry.feed_offset_from_radiating_edge_mm - etch + _truncated_normal(
            rng, tol.feed_position_mm_sd, t)
        if not (height > 0 and eps_r > 1 and tan_d >= 0 and length > 0 and width > 0 and 0 < offset < length / 2
                and geometry.metal_thickness_mm < height):
            continue
        built = geometry.model_copy(update={
            "patch_length_mm": length, "patch_width_mm": width,
            "feed_offset_from_radiating_edge_mm": offset, "substrate_height_mm": height})
        return built, Substrate(relative_permittivity=eps_r, loss_tangent=tan_d, height_mm=height)
    raise ValueError("could not draw a valid build; tolerances are too wide for this design")


def wilson_interval(passes: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if n <= 0:
        raise ValueError("n must be positive")
    p = passes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    low = 0.0 if passes == 0 else max(0.0, centre - half)
    high = 1.0 if passes == n else min(1.0, centre + half)
    return low, high


def meets_band(geometry: PatchGeometryMM, substrate: Substrate, band_ghz: tuple[float, float],
               threshold_db: float, gap: GapParameters = GapParameters(), points: int = 21) -> bool:
    """True if S11 <= threshold at ``points`` evenly spaced frequencies across the band (edges included)."""
    lo, hi = band_ghz
    if not (0 < lo < hi) or points < 2:
        raise ValueError("band must satisfy 0 < low < high and points >= 2")
    core = patch_core(geometry, substrate, gap=gap)
    for i in range(points):
        f = lo + (hi - lo) * i / (points - 1)
        if 20 * math.log10(max(abs(core.gamma(f)), 1e-15)) > threshold_db:
            return False
    return True


def analytic_yield(geometry: PatchGeometryMM, substrate: Substrate, band_ghz: tuple[float, float], *,
                   threshold_db: float = -10.0, tolerance: ToleranceSpec = ToleranceSpec(),
                   gap: GapParameters = GapParameters(), samples: int = 500, seed: int = 0) -> dict[str, Any]:
    """Monte Carlo yield of the nominal design under build variation, on the analytic model."""
    if samples < 1:
        raise ValueError("samples must be positive")
    rng = np.random.default_rng(seed)
    passes = sum(meets_band(*sample_build(rng, geometry, substrate, tolerance), band_ghz, threshold_db, gap)
                 for _ in range(samples))
    low, high = wilson_interval(passes, samples)
    return {
        "yield": passes / samples, "passes": passes, "samples": samples, "wilson_95": [low, high],
        "nominal_passes": meets_band(geometry, substrate, band_ghz, threshold_db, gap),
        "band_ghz": list(band_ghz), "threshold_db": threshold_db, "seed": seed,
        "tolerance": asdict(tolerance), "gap": asdict(gap), "model_version": MODEL_VERSION,
    }


def write_coverage_report(report: dict[str, Any], out_dir: Any, name: str | None = None) -> Any:
    """Write ``coverage_report.json`` to a new folder below ``out_dir``; never overwrites."""
    import json
    from pathlib import Path

    from ..cst_validation import ensure_safe_output_dir

    folder = ensure_safe_output_dir(Path(out_dir) / (name or f"gap_coverage_{datetime.now(UTC):%Y%m%dT%H%M%SZ}"))
    if folder.exists():
        raise FileExistsError(f"{folder} already exists; coverage reports are never overwritten")
    folder.mkdir(parents=True)
    path = folder / "coverage_report.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return path
