"""Deterministic analytic model of the probe-fed rectangular microstrip patch.

This is the cheap simulator for physics pre-training (research proposal F1).
It evaluates one design over a frequency sweep in about a millisecond and
returns complex input impedance and S11, so its output can be scored with
the same sampled definitions (``prompt2cst.rf_metrics``) as CST and openEMS.

Model (``cavity_rlc_v1``), TM10 mode only, narrow-band:

* Effective permittivity and fringing extension: Hammerstad, as in
  ``prompt2cst.design.calculate_rectangular_patch``.
* Resonance: ``f_r = c / (2 (L + 2 dL) sqrt(eps_eff))``.
* Quality factors (Jackson and Alexopoulos): radiation ``Q_rad`` from the
  closed-form p/c1 expression; dielectric ``Q_d = 1 / tan_delta``; conductor
  ``Q_c = k0 eta0 h / (2 R_s)``.  Surface waves are neglected.
* Edge resistance (Balanis): ``R_edge,rad = 1 / (2 (G1 + G12))`` with the
  slot self- and mutual-conductance integrals, reduced by ``Q_t / Q_rad`` to
  include dielectric and conductor loss.
* Feed: ``R(x0) = R_edge cos^2(pi x0 / L)``, parallel RLC around ``f_r`` with
  ``Q_t``, plus a series feed reactance from the probe formula
  ``X = (eta0 k0 h / 2 pi) (ln(2 / (k a)) - gamma)`` with ``k = k0 sqrt(eps_r)``.
  The CST and openEMS models use a port with no physical pin, so ``a`` is an
  equivalent radius (default 0.5 mm), an assumption to be calibrated.

Not modelled: finite ground plane, metal thickness, higher-order modes,
surface waves, frequency dependence of R and Q inside the sweep.  These are
what ``GapParameters`` (research proposal F2) are meant to absorb.  With the
default ``GapParameters()`` every correction is the identity.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass, fields
from typing import Any, Sequence

from scipy import integrate, optimize, special

from ..rf_metrics import DEFAULT_THRESHOLD_DB, sampled_s11_metrics
from .schema import PatchGeometryMM, Substrate

MODEL_VERSION = "cavity_rlc_v1"
SPEED_OF_LIGHT_M_S = 299_792_458.0
MU0 = 4e-7 * math.pi
ETA0 = MU0 * SPEED_OF_LIGHT_M_S
EULER_GAMMA = 0.5772156649015329
COPPER_CONDUCTIVITY_S_M = 5.8e7
DEFAULT_EQUIVALENT_FEED_RADIUS_MM = 0.5
_RESONANCE_ITERATIONS = 20

ASSUMPTIONS: tuple[str, ...] = (
    "TM10 cavity mode only; narrow-band parallel RLC around the resonance.",
    "Hammerstad effective permittivity and fringing extension.",
    "Jackson-Alexopoulos radiation Q; dielectric Q = 1/tan_delta; conductor Q from surface resistance.",
    "Balanis slot self- and mutual-conductance edge resistance, scaled by Q_total/Q_rad for losses.",
    "Feed resistance R_edge cos^2(pi x0 / L) with x0 measured from the radiating edge.",
    "Series feed reactance from the coaxial-probe formula with an equivalent radius; the reference "
    "CST/openEMS models use a pinless discrete/lumped port.",
    "Infinite ground plane and zero metal thickness; surface waves and higher-order modes neglected.",
)


@dataclass(frozen=True)
class GapParameters:
    """Multiplicative/additive corrections for the model-reality gap.

    Defaults are the identity.  Step 2 of the research proposal samples these
    to randomize the gap; here they only need to be well defined.
    """

    eps_eff_scale: float = 1.0
    fringing_scale: float = 1.0
    q_rad_scale: float = 1.0
    edge_resistance_scale: float = 1.0
    feed_reactance_offset_ohm: float = 0.0
    eps_r_log_slope: float = 0.0
    eps_r_reference_ghz: float = 1.0

    def validate(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if not math.isfinite(value):
                raise ValueError(f"gap parameter {item.name} must be finite")
        for name in ("eps_eff_scale", "fringing_scale", "q_rad_scale", "edge_resistance_scale",
                     "eps_r_reference_ghz"):
            if getattr(self, name) <= 0:
                raise ValueError(f"gap parameter {name} must be positive")


@dataclass(frozen=True)
class AnalyticPatchResult:
    model_version: str
    resonance_ghz: float
    effective_permittivity: float
    relative_permittivity_at_resonance: float
    fringing_extension_mm: float
    q_rad: float
    q_dielectric: float
    q_conductor: float
    q_total: float
    edge_resistance_ohm: float
    feed_resistance_ohm: float
    frequencies_ghz: tuple[float, ...]
    zin_ohm: tuple[complex, ...]
    gamma: tuple[complex, ...]
    s11_db: tuple[float, ...]
    port_impedance_ohm: float

    def s11_points(self) -> list[dict[str, float]]:
        return [{"frequency_ghz": f, "value": v} for f, v in zip(self.frequencies_ghz, self.s11_db)]

    def gamma_points(self) -> list[dict[str, float]]:
        return [
            {"frequency_ghz": f, "gamma_re": g.real, "gamma_im": g.imag,
             "reference_impedance_ohm": self.port_impedance_ohm}
            for f, g in zip(self.frequencies_ghz, self.gamma)
        ]

    def metrics(self, f0_ghz: float, threshold_db: float = DEFAULT_THRESHOLD_DB) -> dict[str, Any]:
        """Sampled metrics with exactly the definitions used for CST and openEMS."""
        return sampled_s11_metrics(self.s11_points(), self.gamma_points(), f0_ghz, threshold_db=threshold_db)


def _hammerstad(eps_r: float, width_m: float, height_m: float) -> tuple[float, float]:
    u = width_m / height_m
    eps_eff = (eps_r + 1) / 2 + (eps_r - 1) / 2 * (1 + 12 / u) ** -0.5
    delta_l = 0.412 * height_m * ((eps_eff + 0.3) * (u + 0.264) / ((eps_eff - 0.258) * (u + 0.8)))
    return eps_eff, delta_l


def _radiation_q(eps_r: float, length_m: float, width_m: float, height_m: float, k0: float) -> float:
    n2 = eps_r
    c1 = 1 - 1 / n2 + 2 / (5 * n2 ** 2)
    a2, a4, b2 = -0.16605, 0.00761, -0.09142
    kw, kl = k0 * width_m, k0 * length_m
    p = 1 + a2 / 20 * kw ** 2 + a4 * 3 / 560 * kw ** 4 + b2 / 10 * kl ** 2
    lambda0 = 2 * math.pi / k0
    return 3 / 16 * eps_r / (p * c1) * (length_m / width_m) * (lambda0 / height_m)


def _slot_conductances(width_m: float, length_m: float, k0: float) -> tuple[float, float]:
    half = k0 * width_m / 2

    def kernel(theta: float) -> float:
        x = half * math.cos(theta)
        sinc = math.sin(x) / x if abs(x) > 1e-12 else 1.0
        return (half * sinc) ** 2 * math.sin(theta) ** 3  # sin^2(x)/cos^2(theta) * sin^3(theta)

    i1, _ = integrate.quad(kernel, 0.0, math.pi, limit=200)
    i12, _ = integrate.quad(lambda t: kernel(t) * float(special.j0(k0 * length_m * math.sin(t))),
                            0.0, math.pi, limit=200)
    scale = 1 / (120 * math.pi ** 2)
    return i1 * scale, i12 * scale


def _eps_r_at(substrate: Substrate, frequency_ghz: float, gap: GapParameters) -> float:
    eps = substrate.relative_permittivity * (
        1 + gap.eps_r_log_slope * math.log(frequency_ghz / gap.eps_r_reference_ghz))
    if not eps > 1.0:
        raise ValueError("dispersive relative permittivity fell to 1 or below")
    return eps


@dataclass(frozen=True)
class PatchCore:
    """Frequency-independent part of the model for one design and one gap."""

    substrate: Substrate
    gap: GapParameters
    height_m: float
    feed_radius_m: float
    port_impedance_ohm: float
    resonance_ghz: float
    effective_permittivity: float
    relative_permittivity_at_resonance: float
    fringing_extension_mm: float
    q_rad: float
    q_dielectric: float
    q_conductor: float
    q_total: float
    edge_resistance_ohm: float
    feed_resistance_ohm: float

    def zin(self, frequency_ghz: float) -> complex:
        f = frequency_ghz * 1e9
        f_r = self.resonance_ghz * 1e9
        k0f = 2 * math.pi * f / SPEED_OF_LIGHT_M_S
        k = k0f * math.sqrt(_eps_r_at(self.substrate, frequency_ghz, self.gap))
        x_feed = ETA0 * k0f * self.height_m / (2 * math.pi) * (
            math.log(2 / (k * self.feed_radius_m)) - EULER_GAMMA)
        return (self.feed_resistance_ohm / complex(1, self.q_total * (f / f_r - f_r / f))
                + 1j * (x_feed + self.gap.feed_reactance_offset_ohm))

    def gamma(self, frequency_ghz: float) -> complex:
        z = self.zin(frequency_ghz)
        return (z - self.port_impedance_ohm) / (z + self.port_impedance_ohm)

    def matched_point(self, search_fraction: float = 0.1) -> dict[str, float]:
        """Continuous S11 minimum near the resonance (no sweep sampling).

        Used for fitting and coverage checks, where a sampled minimum would make
        the objective piecewise constant.
        """
        lo = self.resonance_ghz * (1 - search_fraction)
        hi = self.resonance_ghz * (1 + search_fraction)
        best = optimize.minimize_scalar(lambda f: abs(self.gamma(f)), bounds=(lo, hi), method="bounded",
                                        options={"xatol": 1e-7})
        f = float(best.x)
        z = self.zin(f)
        return {"resonance_ghz": f, "zin_real_ohm": z.real, "zin_imag_ohm": z.imag,
                "s11_min_db": 20 * math.log10(max(abs(self.gamma(f)), 1e-15))}


def patch_core(
    geometry: PatchGeometryMM,
    substrate: Substrate,
    *,
    gap: GapParameters = GapParameters(),
    port_impedance_ohm: float = 50.0,
    equivalent_feed_radius_mm: float = DEFAULT_EQUIVALENT_FEED_RADIUS_MM,
    conductivity_s_m: float = COPPER_CONDUCTIVITY_S_M,
) -> PatchCore:
    """Validate inputs and compute resonance, Q factors and feed resistance."""
    gap.validate()
    for name, value in (("port_impedance_ohm", port_impedance_ohm),
                        ("equivalent_feed_radius_mm", equivalent_feed_radius_mm),
                        ("conductivity_s_m", conductivity_s_m)):
        if not (math.isfinite(value) and value > 0):
            raise ValueError(f"{name} must be finite and positive")
    if abs(geometry.substrate_height_mm - substrate.height_mm) > 1e-9:
        raise ValueError("geometry and substrate heights differ")
    if not geometry.feed_offset_from_radiating_edge_mm < geometry.patch_length_mm / 2:
        raise ValueError("feed must lie between the radiating edge and the patch centre")

    length = geometry.patch_length_mm / 1000
    width = geometry.patch_width_mm / 1000
    height = substrate.height_mm / 1000
    x0 = geometry.feed_offset_from_radiating_edge_mm / 1000

    # Resonance, iterated so a dispersive eps_r is evaluated at the resonance itself.
    f_r_ghz = SPEED_OF_LIGHT_M_S / (2 * length * math.sqrt(substrate.relative_permittivity)) / 1e9
    for _ in range(_RESONANCE_ITERATIONS):
        eps_r = _eps_r_at(substrate, f_r_ghz, gap)
        eps_eff, delta_l = _hammerstad(eps_r, width, height)
        eps_eff *= gap.eps_eff_scale
        if not eps_eff > 1.0:
            raise ValueError("scaled effective permittivity fell to 1 or below")
        delta_l *= gap.fringing_scale
        new = SPEED_OF_LIGHT_M_S / (2 * (length + 2 * delta_l) * math.sqrt(eps_eff)) / 1e9
        converged = abs(new - f_r_ghz) < 1e-12
        f_r_ghz = new
        if converged:
            break

    f_r = f_r_ghz * 1e9
    k0 = 2 * math.pi * f_r / SPEED_OF_LIGHT_M_S
    q_rad = _radiation_q(eps_r, length, width, height, k0) * gap.q_rad_scale
    if not q_rad > 0:
        raise ValueError("radiation Q is not positive for this geometry (outside the model's range)")
    q_d = math.inf if substrate.loss_tangent == 0 else 1 / substrate.loss_tangent
    surface_resistance = math.sqrt(2 * math.pi * f_r * MU0 / (2 * conductivity_s_m))
    q_c = k0 * ETA0 * height / (2 * surface_resistance)
    q_t = 1 / (1 / q_rad + 1 / q_d + 1 / q_c)

    g1, g12 = _slot_conductances(width, length, k0)
    if not g1 + g12 > 0:
        raise ValueError("slot conductance is not positive (outside the model's range)")
    r_edge = 1 / (2 * (g1 + g12)) * (q_t / q_rad) * gap.edge_resistance_scale
    r_feed = r_edge * math.cos(math.pi * x0 / length) ** 2
    return PatchCore(
        substrate=substrate, gap=gap, height_m=height, feed_radius_m=equivalent_feed_radius_mm / 1000,
        port_impedance_ohm=port_impedance_ohm, resonance_ghz=f_r_ghz, effective_permittivity=eps_eff,
        relative_permittivity_at_resonance=eps_r, fringing_extension_mm=delta_l * 1000,
        q_rad=q_rad, q_dielectric=q_d, q_conductor=q_c, q_total=q_t,
        edge_resistance_ohm=r_edge, feed_resistance_ohm=r_feed,
    )


def simulate_patch(
    geometry: PatchGeometryMM,
    substrate: Substrate,
    frequencies_ghz: Sequence[float],
    *,
    gap: GapParameters = GapParameters(),
    port_impedance_ohm: float = 50.0,
    equivalent_feed_radius_mm: float = DEFAULT_EQUIVALENT_FEED_RADIUS_MM,
    conductivity_s_m: float = COPPER_CONDUCTIVITY_S_M,
) -> AnalyticPatchResult:
    """Evaluate the analytic model over ``frequencies_ghz`` (strictly increasing)."""
    freqs = tuple(float(f) for f in frequencies_ghz)
    if len(freqs) < 3 or any(not (math.isfinite(f) and f > 0) for f in freqs):
        raise ValueError("need at least three finite, positive frequencies")
    if any(b <= a for a, b in zip(freqs, freqs[1:])):
        raise ValueError("frequencies must be strictly increasing")
    core = patch_core(geometry, substrate, gap=gap, port_impedance_ohm=port_impedance_ohm,
                      equivalent_feed_radius_mm=equivalent_feed_radius_mm, conductivity_s_m=conductivity_s_m)
    zin = [core.zin(f) for f in freqs]
    gammas = [(z - port_impedance_ohm) / (z + port_impedance_ohm) for z in zin]
    s11 = [20 * math.log10(max(abs(g), 1e-15)) for g in gammas]
    if any(not (cmath.isfinite(z) and math.isfinite(v)) for z, v in zip(zin, s11)):
        raise ValueError("analytic model produced a non-finite value")

    return AnalyticPatchResult(
        model_version=MODEL_VERSION,
        resonance_ghz=core.resonance_ghz,
        effective_permittivity=core.effective_permittivity,
        relative_permittivity_at_resonance=core.relative_permittivity_at_resonance,
        fringing_extension_mm=core.fringing_extension_mm,
        q_rad=core.q_rad,
        q_dielectric=core.q_dielectric,
        q_conductor=core.q_conductor,
        q_total=core.q_total,
        edge_resistance_ohm=core.edge_resistance_ohm,
        feed_resistance_ohm=core.feed_resistance_ohm,
        frequencies_ghz=freqs,
        zin_ohm=tuple(zin),
        gamma=tuple(gammas),
        s11_db=tuple(s11),
        port_impedance_ohm=port_impedance_ohm,
    )


def linear_sweep(start_ghz: float, stop_ghz: float, samples: int) -> tuple[float, ...]:
    if not (math.isfinite(start_ghz) and math.isfinite(stop_ghz) and 0 < start_ghz < stop_ghz):
        raise ValueError("sweep must satisfy 0 < start < stop")
    if samples < 3:
        raise ValueError("sweep needs at least three samples")
    step = (stop_ghz - start_ghz) / (samples - 1)
    return tuple(start_ghz + i * step for i in range(samples))
