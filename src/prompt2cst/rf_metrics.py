"""Solver-agnostic one-port S11 metrics derived only from exported samples.

The primary (compared) metrics reproduce the sampled definitions used by the
openEMS backend (``extract_openems_metrics`` / ``sampled_s11_band``) so CST and
openEMS results are compared like for like:

* resonance: frequency of the minimum-S11 sample (no interpolation);
* S11 at f0: the sample nearest f0;
* -10 dB bandwidth: the contiguous run of samples with S11 <= threshold that
  contains the sample nearest f0, measured sample-to-sample;
* VSWR at resonance: from |Gamma| = 10**(S11_dB / 20) at the resonance sample;
* input impedance: ``Z0 * (1 + Gamma) / (1 - Gamma)`` from *complex* S11 at the
  matching sample.  It is never derived from magnitude-only dB data.

Interpolated values are reported separately and labelled as such.  Any value the
samples cannot support is listed in ``unavailable`` with a reason; nothing is
estimated or defaulted.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

DEFAULT_THRESHOLD_DB = -10.0
# Passive one-port: |S11| <= 1.  Allow tiny numerical overshoot only.
MAX_PASSIVE_S11_DB = 0.01
MAX_PASSIVE_GAMMA = 1.0 + 1e-6
DEFAULT_CONSISTENCY_TOLERANCE_DB = 0.05

DEFINITIONS: dict[str, str] = {
    "resonance_ghz": "frequency of the minimum-S11 sample (unavailable if at a sweep edge)",
    "s11_min_db": "S11 (dB) at the resonance sample",
    "s11_at_f0_db": "S11 (dB) at the sample nearest f0",
    "bandwidth_10db_mhz": "sampled span of the contiguous S11 <= threshold band containing the sample nearest f0",
    "vswr_at_resonance": "(1 + |G|) / (1 - |G|) with |G| = 10**(S11_dB/20) at the resonance sample",
    "zin_at_f0": "Z0 (1 + G) / (1 - G) from the complex S11 sample matching the sample nearest f0",
    "zin_at_resonance": "Z0 (1 + G) / (1 - G) from the complex S11 sample matching the resonance sample",
}


class S11DataError(ValueError):
    """Raised for missing, insufficient, malformed or non-physical S11 samples."""


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_s11_db_samples(points: Iterable[dict[str, Any]]) -> list[tuple[float, float]]:
    """Return ``(frequency_ghz, s11_db)`` pairs or raise ``S11DataError``."""
    pairs: list[tuple[float, float]] = []
    for index, point in enumerate(points):
        f, v = point.get("frequency_ghz"), point.get("value")
        if not (_finite(f) and _finite(v)):
            raise S11DataError(f"non-finite or missing S11 sample at index {index}")
        if f <= 0:
            raise S11DataError(f"non-positive frequency at index {index}")
        if v > MAX_PASSIVE_S11_DB:
            raise S11DataError(f"S11 of {v} dB at index {index} exceeds a passive one-port")
        pairs.append((float(f), float(v)))
    if len(pairs) < 3:
        raise S11DataError(f"insufficient S11 samples: {len(pairs)} (need at least 3)")
    for (f0, _), (f1, _) in zip(pairs, pairs[1:]):
        if f1 <= f0:
            raise S11DataError("S11 frequencies must be strictly increasing")
    return pairs


def validate_gamma_samples(points: Iterable[dict[str, Any]]) -> list[tuple[float, complex, float]]:
    """Return ``(frequency_ghz, gamma, z0)`` triples or raise ``S11DataError``."""
    triples: list[tuple[float, complex, float]] = []
    for index, point in enumerate(points):
        f = point.get("frequency_ghz")
        re, im, z0 = point.get("gamma_re"), point.get("gamma_im"), point.get("reference_impedance_ohm")
        if not all(_finite(x) for x in (f, re, im, z0)):
            raise S11DataError(f"non-finite or missing complex S11 sample at index {index}")
        if f <= 0 or z0 <= 0:
            raise S11DataError(f"non-positive frequency or reference impedance at index {index}")
        gamma = complex(float(re), float(im))
        if abs(gamma) > MAX_PASSIVE_GAMMA:
            raise S11DataError(f"|S11| = {abs(gamma):.6g} at index {index} exceeds a passive one-port")
        triples.append((float(f), gamma, float(z0)))
    for (f0, _, _), (f1, _, _) in zip(triples, triples[1:]):
        if f1 <= f0:
            raise S11DataError("complex S11 frequencies must be strictly increasing")
    return triples


def impedance_from_gamma(gamma: complex, z0: float) -> complex | None:
    """Input impedance from complex reflection; ``None`` where it is undefined."""
    if not (math.isfinite(gamma.real) and math.isfinite(gamma.imag)) or abs(gamma) >= 1.0:
        return None
    return z0 * (1 + gamma) / (1 - gamma)


def vswr_from_magnitude(magnitude: float) -> float | None:
    if not math.isfinite(magnitude) or magnitude < 0 or magnitude >= 1.0:
        return None
    return (1 + magnitude) / (1 - magnitude)


def _nearest(freqs: list[float], f: float) -> int:
    return min(range(len(freqs)), key=lambda i: abs(freqs[i] - f))


def _lin(x0: float, y0: float, x1: float, y1: float, x: float) -> float:
    return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def sampled_s11_metrics(
    s11_db_points: Iterable[dict[str, Any]],
    gamma_points: Iterable[dict[str, Any]] = (),
    f0_ghz: float = 2.45,
    *,
    threshold_db: float = DEFAULT_THRESHOLD_DB,
    consistency_tolerance_db: float = DEFAULT_CONSISTENCY_TOLERANCE_DB,
) -> dict[str, Any]:
    """Derive S11 metrics from exported samples; see module docstring."""
    if not (_finite(f0_ghz) and f0_ghz > 0 and _finite(threshold_db)):
        raise ValueError("f0_ghz must be positive and threshold_db finite")
    unavailable: dict[str, str] = {}
    m: dict[str, Any] = {
        "f0_ghz": f0_ghz,
        "threshold_db": threshold_db,
        "definitions": DEFINITIONS,
        "data_valid": False,
        "data_errors": [],
        "unavailable": unavailable,
    }

    def missing(keys: Iterable[str], reason: str) -> None:
        for key in keys:
            unavailable.setdefault(key, reason)

    all_keys = (
        "resonance_ghz", "s11_min_db", "s11_at_f0_db", "bandwidth_10db_mhz", "vswr_at_resonance",
        "vswr_at_f0", "zin_at_f0_real_ohm", "zin_at_f0_imag_ohm",
        "zin_at_resonance_real_ohm", "zin_at_resonance_imag_ohm",
    )
    try:
        pairs = validate_s11_db_samples(s11_db_points)
    except S11DataError as exc:
        m["data_errors"].append(str(exc))
        missing(all_keys, f"S11 samples invalid: {exc}")
        return m
    m["data_valid"] = True
    freqs = [f for f, _ in pairs]
    vals = [v for _, v in pairs]
    n = len(pairs)
    spacings = [b - a for a, b in zip(freqs, freqs[1:])]
    m["sample_count"] = n
    m["sweep_ghz"] = [freqs[0], freqs[-1]]
    m["sample_spacing_mhz"] = {"min": min(spacings) * 1e3, "max": max(spacings) * 1e3}
    match_tol = 0.25 * min(spacings)

    # Resonance (minimum sample).
    i_res = min(range(n), key=lambda i: vals[i])
    m["s11_sweep_min_db"] = vals[i_res]
    m["s11_sweep_min_ghz"] = freqs[i_res]
    res_at_edge = i_res in (0, n - 1)
    m["resonance_at_sweep_edge"] = res_at_edge
    if res_at_edge:
        missing(("resonance_ghz", "s11_min_db", "vswr_at_resonance",
                 "zin_at_resonance_real_ohm", "zin_at_resonance_imag_ohm"),
                "S11 minimum lies at a sweep edge; resonance not captured")
    else:
        m["resonance_ghz"] = freqs[i_res]
        m["s11_min_db"] = vals[i_res]
        m["vswr_at_resonance"] = vswr_from_magnitude(10 ** (vals[i_res] / 20))

    # Values at f0.
    f0_inside = freqs[0] <= f0_ghz <= freqs[-1]
    i_f0 = _nearest(freqs, f0_ghz) if f0_inside else None
    if i_f0 is None:
        missing(("s11_at_f0_db", "vswr_at_f0", "bandwidth_10db_mhz",
                 "zin_at_f0_real_ohm", "zin_at_f0_imag_ohm"), "f0 lies outside the exported sweep")
    else:
        m["s11_at_f0_db"] = vals[i_f0]
        m["s11_at_f0_sample_ghz"] = freqs[i_f0]
        m["vswr_at_f0"] = vswr_from_magnitude(10 ** (vals[i_f0] / 20))
        for a in range(n - 1):
            if freqs[a] <= f0_ghz <= freqs[a + 1]:
                m["s11_at_f0_db_interpolated"] = _lin(freqs[a], vals[a], freqs[a + 1], vals[a + 1], f0_ghz)
                break

        # Sampled -10 dB band containing the sample nearest f0 (openEMS definition).
        if vals[i_f0] > threshold_db:
            missing(("bandwidth_10db_mhz",), f"S11 at f0 is above {threshold_db:g} dB; f0 is not in a matched band")
        else:
            lo = hi = i_f0
            while lo > 0 and vals[lo - 1] <= threshold_db:
                lo -= 1
            while hi < n - 1 and vals[hi + 1] <= threshold_db:
                hi += 1
            band = {
                "sampled_lower_ghz": freqs[lo],
                "sampled_upper_ghz": freqs[hi],
                "lower_edge_outside_sweep": lo == 0,
                "upper_edge_outside_sweep": hi == n - 1,
            }
            m["band_10db"] = band
            if lo == 0 or hi == n - 1:
                missing(("bandwidth_10db_mhz",), "the -10 dB band extends beyond the exported sweep")
            else:
                m["bandwidth_10db_mhz"] = (freqs[hi] - freqs[lo]) * 1e3
                f_lo = _lin(vals[lo - 1], freqs[lo - 1], vals[lo], freqs[lo], threshold_db)
                f_hi = _lin(vals[hi], freqs[hi], vals[hi + 1], freqs[hi + 1], threshold_db)
                band["interpolated_lower_ghz"] = f_lo
                band["interpolated_upper_ghz"] = f_hi
                m["bandwidth_10db_mhz_interpolated"] = (f_hi - f_lo) * 1e3

    # Complex S11 -> impedance (never from magnitude-only data).
    gamma_list = list(gamma_points)
    zin_keys_f0 = ("zin_at_f0_real_ohm", "zin_at_f0_imag_ohm")
    zin_keys_res = ("zin_at_resonance_real_ohm", "zin_at_resonance_imag_ohm")
    if not gamma_list:
        missing(zin_keys_f0 + zin_keys_res, "no complex S11 export; impedance cannot be derived from magnitude-only S11")
        m["consistency"] = {"status": "unverified", "reason": "no complex S11 samples"}
        return m
    try:
        triples = validate_gamma_samples(gamma_list)
    except S11DataError as exc:
        m["data_errors"].append(f"complex S11: {exc}")
        missing(zin_keys_f0 + zin_keys_res, f"complex S11 samples invalid: {exc}")
        m["consistency"] = {"status": "unverified", "reason": str(exc)}
        return m
    g_freqs = [t[0] for t in triples]

    def match(f: float) -> tuple[float, complex, float] | None:
        j = _nearest(g_freqs, f)
        return triples[j] if abs(g_freqs[j] - f) <= match_tol else None

    deltas = []
    for f, v in pairs:
        t = match(f)
        if t is not None and abs(t[1]) > 0:
            deltas.append(abs(20 * math.log10(abs(t[1])) - v))
    if not deltas:
        consistency = {"status": "unverified", "matched_samples": 0,
                       "reason": "no complex samples share the dB curve's frequencies"}
    else:
        worst = max(deltas)
        consistency = {
            "status": "consistent" if worst <= consistency_tolerance_db else "inconsistent",
            "matched_samples": len(deltas),
            "max_abs_delta_db": worst,
            "tolerance_db": consistency_tolerance_db,
        }
    m["consistency"] = consistency
    if consistency["status"] != "consistent":
        missing(zin_keys_f0 + zin_keys_res,
                f"complex S11 not verified against the dB curve ({consistency['status']})")
        return m

    def put(prefix: str, f: float | None, keys: tuple[str, str]) -> None:
        if f is None:
            return
        t = match(f)
        if t is None:
            missing(keys, "no complex S11 sample at this frequency")
            return
        z = impedance_from_gamma(t[1], t[2])
        if z is None:
            missing(keys, "|S11| >= 1; impedance undefined")
            return
        m[keys[0]], m[keys[1]] = z.real, z.imag
        m[f"gamma_{prefix}"] = [t[1].real, t[1].imag]
        m["reference_impedance_ohm"] = t[2]

    put("at_f0", freqs[i_f0] if i_f0 is not None else None, zin_keys_f0)
    put("at_resonance", None if res_at_edge else freqs[i_res], zin_keys_res)
    return m
