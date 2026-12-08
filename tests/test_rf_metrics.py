"""Tests for solver-agnostic sampled S11 metrics (prompt2cst.rf_metrics)."""

from __future__ import annotations

import math
import unittest

from prompt2cst.openems_backend import extract_openems_metrics
from prompt2cst.rf_metrics import (
    impedance_from_gamma,
    sampled_s11_metrics,
    validate_gamma_samples,
    vswr_from_magnitude,
)


def _rlc_sweep(n: int = 501, f_lo: float = 2.38875, f_hi: float = 2.51125, fr: float = 2.4529,
               r: float = 34.0, q: float = 25.0, x0: float = 9.0, z0: float = 50.0):
    """Parallel-RLC-like input impedance; returns (freqs_ghz, z, gamma, s11_db)."""
    freqs = [f_lo + (f_hi - f_lo) * i / (n - 1) for i in range(n)]
    zs = [r / (1 + 1j * q * (f / fr - fr / f)) + 1j * x0 for f in freqs]
    gammas = [(z - z0) / (z + z0) for z in zs]
    s11 = [20 * math.log10(abs(g)) for g in gammas]
    return freqs, zs, gammas, s11


def _db_points(freqs, s11):
    return [{"frequency_ghz": f, "value": v} for f, v in zip(freqs, s11)]


def _gamma_points(freqs, gammas, z0=50.0):
    return [
        {"frequency_ghz": f, "gamma_re": g.real, "gamma_im": g.imag, "reference_impedance_ohm": z0}
        for f, g in zip(freqs, gammas)
    ]


def _v_curve(step=0.01, lo=2.2, hi=2.7, center=2.45, depth=-20.0, slope=200.0):
    n = int(round((hi - lo) / step))
    freqs = [round(lo + i * step, 9) for i in range(n + 1)]
    # Capped at -0.5 dB so the synthetic curve stays physically passive.
    return freqs, [min(-0.5, depth + slope * abs(f - center)) for f in freqs]


class TestComplexS11Impedance(unittest.TestCase):
    def test_zin_from_complex_s11_at_f0_and_resonance(self) -> None:
        freqs, zs, gammas, s11 = _rlc_sweep()
        m = sampled_s11_metrics(_db_points(freqs, s11), _gamma_points(freqs, gammas), 2.45)
        i_f0 = min(range(len(freqs)), key=lambda i: abs(freqs[i] - 2.45))
        i_res = min(range(len(freqs)), key=lambda i: s11[i])
        self.assertAlmostEqual(m["zin_at_f0_real_ohm"], zs[i_f0].real, places=9)
        self.assertAlmostEqual(m["zin_at_f0_imag_ohm"], zs[i_f0].imag, places=9)
        self.assertAlmostEqual(m["zin_at_resonance_real_ohm"], zs[i_res].real, places=9)
        self.assertAlmostEqual(m["zin_at_resonance_imag_ohm"], zs[i_res].imag, places=9)
        self.assertEqual(m["consistency"]["status"], "consistent")

    def test_vswr_from_gamma_magnitude(self) -> None:
        freqs, _, gammas, s11 = _rlc_sweep()
        m = sampled_s11_metrics(_db_points(freqs, s11), _gamma_points(freqs, gammas), 2.45)
        i_res = min(range(len(freqs)), key=lambda i: s11[i])
        g = abs(gammas[i_res])
        self.assertAlmostEqual(m["vswr_at_resonance"], (1 + g) / (1 - g), places=9)

    def test_formula_helpers(self) -> None:
        self.assertEqual(impedance_from_gamma(0j, 50.0), 50.0)
        self.assertAlmostEqual(impedance_from_gamma(complex(1 / 3, 0), 50.0).real, 100.0)
        self.assertIsNone(impedance_from_gamma(complex(1.0, 0.0), 50.0))
        self.assertIsNone(vswr_from_magnitude(1.0))
        self.assertAlmostEqual(vswr_from_magnitude(0.5), 3.0)


class TestMagnitudeOnly(unittest.TestCase):
    def test_magnitude_only_never_gives_impedance(self) -> None:
        freqs, _, _, s11 = _rlc_sweep()
        m = sampled_s11_metrics(_db_points(freqs, s11), [], 2.45)
        for key in ("zin_at_f0_real_ohm", "zin_at_f0_imag_ohm",
                    "zin_at_resonance_real_ohm", "zin_at_resonance_imag_ohm"):
            self.assertNotIn(key, m)
            self.assertIn("magnitude-only", m["unavailable"][key])
        self.assertIn("vswr_at_resonance", m)  # VSWR needs only |Gamma|
        self.assertEqual(m["consistency"]["status"], "unverified")


class TestOpenEMSDefinitionEquivalence(unittest.TestCase):
    """rf_metrics reproduces extract_openems_metrics' sampled definitions."""

    def test_same_definitions_as_openems_backend(self) -> None:
        freqs, zs, gammas, s11 = _rlc_sweep()
        i_res = min(range(len(freqs)), key=lambda i: s11[i])
        result = {
            "frequency_hz": [f * 1e9 for f in freqs],
            "s11_db": s11,
            "z_real_ohm": [z.real for z in zs],
            "z_imag_ohm": [z.imag for z in zs],
            "best_frequency_hz": freqs[i_res] * 1e9,
            "best_s11_db": s11[i_res],
        }
        ref = extract_openems_metrics(result, 2.45e9)
        m = sampled_s11_metrics(_db_points(freqs, s11), _gamma_points(freqs, gammas), 2.45)
        self.assertAlmostEqual(m["resonance_ghz"], ref["f_res_ghz"], places=6)
        self.assertAlmostEqual(m["s11_min_db"], ref["best_s11_db"], places=4)
        self.assertAlmostEqual(m["s11_at_f0_db"], ref["target_s11_db_at_center"], places=4)
        self.assertGreater(ref["bandwidth_mhz"], 0)
        self.assertAlmostEqual(m["bandwidth_10db_mhz"], ref["bandwidth_mhz"], places=3)
        self.assertAlmostEqual(m["vswr_at_resonance"], ref["vswr"], places=4)
        self.assertAlmostEqual(m["zin_at_f0_real_ohm"], ref["z_real"], places=4)
        self.assertAlmostEqual(m["zin_at_f0_imag_ohm"], ref["z_imag"], places=4)
        self.assertAlmostEqual(m["zin_at_resonance_real_ohm"], ref["z_real_at_resonance"], places=4)


class TestBandwidth(unittest.TestCase):
    def test_sampled_and_interpolated_crossings(self) -> None:
        freqs, s11 = _v_curve(depth=-21.0)  # -10 dB crossings at 2.395 / 2.505 GHz
        m = sampled_s11_metrics(_db_points(freqs, s11), [], 2.45)
        self.assertAlmostEqual(m["band_10db"]["sampled_lower_ghz"], 2.40, places=9)
        self.assertAlmostEqual(m["band_10db"]["sampled_upper_ghz"], 2.50, places=9)
        self.assertAlmostEqual(m["bandwidth_10db_mhz"], 100.0, places=6)
        self.assertAlmostEqual(m["band_10db"]["interpolated_lower_ghz"], 2.395, places=9)
        self.assertAlmostEqual(m["band_10db"]["interpolated_upper_ghz"], 2.505, places=9)
        self.assertAlmostEqual(m["bandwidth_10db_mhz_interpolated"], 110.0, places=6)

    def test_interpolated_crossing_between_samples(self) -> None:
        freqs, s11 = _v_curve(center=2.453)
        m = sampled_s11_metrics(_db_points(freqs, s11), [], 2.45)
        self.assertAlmostEqual(m["band_10db"]["interpolated_lower_ghz"], 2.403, places=9)
        self.assertAlmostEqual(m["band_10db"]["interpolated_upper_ghz"], 2.503, places=9)
        self.assertAlmostEqual(m["bandwidth_10db_mhz"], 90.0, places=6)  # 2.41 .. 2.50 sampled
        self.assertAlmostEqual(m["bandwidth_10db_mhz_interpolated"], 100.0, places=6)

    def test_no_minus_10_db_crossing(self) -> None:
        freqs, s11 = _v_curve(depth=-8.0)
        m = sampled_s11_metrics(_db_points(freqs, s11), [], 2.45)
        self.assertNotIn("bandwidth_10db_mhz", m)
        self.assertIn("not in a matched band", m["unavailable"]["bandwidth_10db_mhz"])
        self.assertIn("resonance_ghz", m)

    def test_band_extends_beyond_sweep(self) -> None:
        freqs, s11 = _v_curve(slope=20.0)  # -10 dB at 2.45 +/- 0.5 GHz, outside 2.2..2.7
        m = sampled_s11_metrics(_db_points(freqs, s11), [], 2.45)
        self.assertNotIn("bandwidth_10db_mhz", m)
        self.assertIn("beyond the exported sweep", m["unavailable"]["bandwidth_10db_mhz"])
        self.assertTrue(m["band_10db"]["lower_edge_outside_sweep"])

    def test_resonance_at_sweep_edge_is_not_reported(self) -> None:
        freqs = [2.40 + 0.01 * i for i in range(11)]
        s11 = [-5.0 - 1.0 * i for i in range(11)]
        m = sampled_s11_metrics(_db_points(freqs, s11), [], 2.45)
        self.assertTrue(m["resonance_at_sweep_edge"])
        for key in ("resonance_ghz", "s11_min_db", "vswr_at_resonance"):
            self.assertNotIn(key, m)
            self.assertIn("sweep edge", m["unavailable"][key])
        self.assertAlmostEqual(m["s11_sweep_min_db"], -15.0)

    def test_f0_outside_sweep(self) -> None:
        freqs, s11 = _v_curve(lo=2.5, hi=2.7, center=2.6)
        m = sampled_s11_metrics(_db_points(freqs, s11), [], 2.45)
        for key in ("s11_at_f0_db", "bandwidth_10db_mhz"):
            self.assertIn("outside", m["unavailable"][key])


class TestInvalidSamples(unittest.TestCase):
    def _assert_invalid(self, points, fragment: str) -> None:
        m = sampled_s11_metrics(points, [], 2.45)
        self.assertFalse(m["data_valid"])
        self.assertTrue(any(fragment in e for e in m["data_errors"]), m["data_errors"])
        for key in ("resonance_ghz", "s11_min_db", "s11_at_f0_db", "bandwidth_10db_mhz"):
            self.assertNotIn(key, m)

    def test_non_finite(self) -> None:
        self._assert_invalid(
            [{"frequency_ghz": 2.4, "value": -5.0}, {"frequency_ghz": 2.45, "value": float("nan")},
             {"frequency_ghz": 2.5, "value": -5.0}], "non-finite")

    def test_infinite_frequency(self) -> None:
        self._assert_invalid(
            [{"frequency_ghz": 2.4, "value": -5.0}, {"frequency_ghz": float("inf"), "value": -6.0},
             {"frequency_ghz": 2.5, "value": -5.0}], "non-finite")

    def test_missing_field(self) -> None:
        self._assert_invalid([{"frequency_ghz": 2.4}, {"frequency_ghz": 2.45, "value": -6.0},
                              {"frequency_ghz": 2.5, "value": -5.0}], "missing")

    def test_insufficient(self) -> None:
        self._assert_invalid([{"frequency_ghz": 2.4, "value": -5.0}, {"frequency_ghz": 2.5, "value": -6.0}],
                             "insufficient")

    def test_empty(self) -> None:
        self._assert_invalid([], "insufficient")

    def test_non_increasing(self) -> None:
        self._assert_invalid([{"frequency_ghz": 2.4, "value": -5.0}, {"frequency_ghz": 2.4, "value": -6.0},
                              {"frequency_ghz": 2.5, "value": -5.0}], "strictly increasing")

    def test_active_reflection_rejected(self) -> None:
        self._assert_invalid([{"frequency_ghz": 2.4, "value": -5.0}, {"frequency_ghz": 2.45, "value": 3.0},
                              {"frequency_ghz": 2.5, "value": -5.0}], "passive")

    def test_invalid_complex_samples_keep_magnitude_metrics(self) -> None:
        freqs, _, gammas, s11 = _rlc_sweep()
        bad = _gamma_points(freqs, gammas)
        bad[10]["gamma_im"] = float("nan")
        m = sampled_s11_metrics(_db_points(freqs, s11), bad, 2.45)
        self.assertTrue(m["data_valid"])
        self.assertIn("resonance_ghz", m)
        self.assertIn("complex S11 samples invalid", m["unavailable"]["zin_at_f0_real_ohm"])

    def test_gamma_above_one_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "passive"):
            validate_gamma_samples([{"frequency_ghz": 2.4, "gamma_re": 1.2, "gamma_im": 0.0,
                                     "reference_impedance_ohm": 50.0}])

    def test_inconsistent_ascii_and_touchstone_blocks_impedance(self) -> None:
        freqs, _, gammas, s11 = _rlc_sweep()
        shifted = [v + 1.0 for v in s11]  # dB curve no longer matches complex data
        m = sampled_s11_metrics(_db_points(freqs, shifted), _gamma_points(freqs, gammas), 2.45)
        self.assertEqual(m["consistency"]["status"], "inconsistent")
        self.assertIn("inconsistent", m["unavailable"]["zin_at_f0_real_ohm"])
        self.assertNotIn("zin_at_f0_real_ohm", m)


if __name__ == "__main__":
    unittest.main()
