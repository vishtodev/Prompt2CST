"""Tests for the analytic probe-fed patch model and the gap measurement.

Everything is synthetic or uses the committed cand_005 openEMS plan fixture;
nothing reads gitignored outputs or contacts CST.
"""

from __future__ import annotations

import io
import json
import math
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from prompt2cst.cli import main
from prompt2cst.design import PatchInputs, calculate_rectangular_patch
from prompt2cst.learning.analytic_patch import (
    GapParameters,
    _slot_conductances,
    linear_sweep,
    simulate_patch,
)
from prompt2cst.learning.gap import (
    cases_from_cst_records,
    cases_from_openems,
    compare_case,
    measure_gap,
    model_sweep,
    write_gap_report,
)
from prompt2cst.learning.schema import PatchGeometryMM, Substrate

FIXTURE = Path(__file__).parent / "fixtures" / "cand_005_openems_plan.json"
FR4 = Substrate(relative_permittivity=4.3, loss_tangent=0.02, height_mm=1.6)
CAND_005_MM = PatchGeometryMM(
    patch_length_mm=28.1781, patch_width_mm=37.234, feed_offset_from_radiating_edge_mm=8.6687,
    ground_length_mm=40.1781, ground_width_mm=49.234, substrate_height_mm=1.6, metal_thickness_mm=0.035)
SWEEP = linear_sweep(2.2, 2.9, 701)


def _with_feed(offset_mm: float) -> PatchGeometryMM:
    return CAND_005_MM.model_copy(update={"feed_offset_from_radiating_edge_mm": offset_mm})


class AnalyticPatchModelTests(unittest.TestCase):
    def test_resonance_matches_closed_form_design(self) -> None:
        # Same Hammerstad formulas as calculate_rectangular_patch, so its design resonates at f0.
        design = calculate_rectangular_patch(PatchInputs(frequency_ghz=2.45))
        geometry = CAND_005_MM.model_copy(update={
            "patch_length_mm": design.patch_length_mm, "patch_width_mm": design.patch_width_mm})
        result = simulate_patch(geometry, FR4, SWEEP)
        self.assertAlmostEqual(result.resonance_ghz, 2.45, delta=1e-9)
        self.assertAlmostEqual(result.effective_permittivity, design.effective_permittivity, delta=1e-12)

    def test_default_gap_is_identity(self) -> None:
        a = simulate_patch(CAND_005_MM, FR4, SWEEP)
        b = simulate_patch(CAND_005_MM, FR4, SWEEP, gap=GapParameters(
            eps_eff_scale=1.0, fringing_scale=1.0, q_rad_scale=1.0, edge_resistance_scale=1.0,
            feed_reactance_offset_ohm=0.0, eps_r_log_slope=0.0))
        self.assertEqual(a, b)

    def test_deterministic(self) -> None:
        self.assertEqual(simulate_patch(CAND_005_MM, FR4, SWEEP), simulate_patch(CAND_005_MM, FR4, SWEEP))

    def test_eps_eff_scale_shifts_resonance_exactly(self) -> None:
        base = simulate_patch(CAND_005_MM, FR4, SWEEP)
        scaled = simulate_patch(CAND_005_MM, FR4, SWEEP, gap=GapParameters(eps_eff_scale=1.1))
        self.assertAlmostEqual(scaled.resonance_ghz, base.resonance_ghz / math.sqrt(1.1), delta=1e-12)

    def test_positive_dispersion_lowers_resonance(self) -> None:
        base = simulate_patch(CAND_005_MM, FR4, SWEEP)
        disp = simulate_patch(CAND_005_MM, FR4, SWEEP, gap=GapParameters(eps_r_log_slope=0.02))
        self.assertLess(disp.resonance_ghz, base.resonance_ghz)
        self.assertGreater(disp.relative_permittivity_at_resonance, 4.3)

    def test_feed_resistance_follows_cosine_squared(self) -> None:
        values = []
        for offset in (2.0, 5.0, 8.6687, 11.0):
            r = simulate_patch(_with_feed(offset), FR4, SWEEP)
            self.assertAlmostEqual(
                r.feed_resistance_ohm,
                r.edge_resistance_ohm * math.cos(math.pi * offset / CAND_005_MM.patch_length_mm) ** 2,
                delta=1e-9)
            values.append(r.feed_resistance_ohm)
        self.assertEqual(values, sorted(values, reverse=True))

    def test_quality_factors(self) -> None:
        lossy = simulate_patch(CAND_005_MM, FR4, SWEEP)
        self.assertAlmostEqual(lossy.q_dielectric, 50.0)
        self.assertAlmostEqual(1 / lossy.q_total,
                               1 / lossy.q_rad + 1 / lossy.q_dielectric + 1 / lossy.q_conductor, delta=1e-12)
        lossless = simulate_patch(CAND_005_MM, FR4.model_copy(update={"loss_tangent": 0.0}), SWEEP)
        self.assertTrue(math.isinf(lossless.q_dielectric))
        self.assertGreater(lossless.q_total, lossy.q_total)
        self.assertGreater(lossless.edge_resistance_ohm, lossy.edge_resistance_ohm)

    def test_narrow_slot_conductance_limit(self) -> None:
        # Balanis: G1 ~ (W / lambda0)^2 / 90 for W << lambda0.
        k0 = 2 * math.pi
        g1, _ = _slot_conductances(0.05, 0.4, k0)
        self.assertAlmostEqual(g1, 0.05 ** 2 / 90, delta=0.02 * 0.05 ** 2 / 90)

    def test_output_is_passive_and_scored_like_cst(self) -> None:
        result = simulate_patch(CAND_005_MM, FR4, SWEEP)
        self.assertTrue(all(v <= 0 for v in result.s11_db))
        self.assertTrue(all(abs(g) < 1 for g in result.gamma))
        m = result.metrics(2.45)
        self.assertTrue(m["data_valid"])
        self.assertEqual(m["consistency"]["status"], "consistent")
        self.assertAlmostEqual(m["resonance_ghz"], result.resonance_ghz, delta=0.02)
        self.assertGreater(m["zin_at_resonance_real_ohm"], 0)

    def test_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            simulate_patch(CAND_005_MM, FR4, (2.5, 2.4, 2.6))
        with self.assertRaises(ValueError):
            simulate_patch(CAND_005_MM, FR4, (2.4, 2.5))
        with self.assertRaises(ValueError):
            simulate_patch(CAND_005_MM, FR4.model_copy(update={"height_mm": 1.5}), SWEEP)
        with self.assertRaises(ValueError):
            simulate_patch(CAND_005_MM, FR4, SWEEP, gap=GapParameters(q_rad_scale=0.0))
        with self.assertRaises(ValueError):
            simulate_patch(CAND_005_MM, FR4, SWEEP, gap=GapParameters(eps_eff_scale=math.nan))
        with self.assertRaises(ValueError):
            simulate_patch(CAND_005_MM, FR4, SWEEP, equivalent_feed_radius_mm=0.0)
        with self.assertRaises(ValueError):
            simulate_patch(CAND_005_MM, FR4, SWEEP, gap=GapParameters(eps_eff_scale=0.2))


def _openems_folder(root: Path, name: str, gap: GapParameters) -> Path:
    """A candidate folder whose 'reference' results come from the model with a known gap."""
    folder = root / name
    folder.mkdir(parents=True)
    shutil.copy(FIXTURE, folder / "openems_plan.json")
    freqs = linear_sweep(2.2, 2.7, 1001)
    ref = simulate_patch(CAND_005_MM, FR4, freqs, gap=gap)
    (folder / "results.json").write_text(json.dumps({
        "source": "OPENEMS_FDTD", "project_sha256": name,
        "frequency_hz": [f * 1e9 for f in freqs], "s11_db": list(ref.s11_db),
        "z_real_ohm": [z.real for z in ref.zin_ohm], "z_imag_ohm": [z.imag for z in ref.zin_ohm],
    }), encoding="utf-8")
    return folder


def _cst_record(kind: str = "simulation") -> dict:
    record = {
        "record_kind": kind, "design_id": "d1", "mesh": {"label": "L5", "mesh_cells": 96624},
        "geometry_mm": CAND_005_MM.model_dump(), "substrate": FR4.model_dump(),
        "spec": {"f0_ghz": 2.45},
        "result": {"sweep_ghz": [2.2, 2.7], "sample_count": 1001, "resonance_ghz": 2.4395,
                   "s11_min_db": -12.83, "zin_at_resonance_ohm": [34.35, 11.53],
                   "bandwidth_containing_f0_mhz": 35.5},
    }
    if kind != "simulation":
        record["result"] = None
    return record


class GapMeasurementTests(unittest.TestCase):
    def test_openems_plan_geometry_matches_cand_005(self) -> None:
        with TemporaryDirectory() as tmp:
            _openems_folder(Path(tmp), "cand_x", GapParameters())
            (case,) = cases_from_openems(tmp)
        for key, value in CAND_005_MM.model_dump().items():
            self.assertAlmostEqual(getattr(case["geometry"], key), value, places=6, msg=key)
        self.assertEqual(case["substrate"], FR4)

    def test_zero_gap_when_reference_is_the_model(self) -> None:
        with TemporaryDirectory() as tmp:
            _openems_folder(Path(tmp), "cand_x", GapParameters())
            row = compare_case(cases_from_openems(tmp)[0])
        self.assertLess(abs(row["errors"]["resonance_mhz"]), 1.0)
        self.assertLess(abs(row["errors"]["zin_real_at_resonance_ohm"]), 0.5)
        self.assertAlmostEqual(row["implied_corrections_first_order"]["eps_eff_scale"], 1.0, delta=0.002)

    def test_recovers_known_eps_eff_gap(self) -> None:
        with TemporaryDirectory() as tmp:
            _openems_folder(Path(tmp), "cand_x", GapParameters(eps_eff_scale=1.08))
            row = compare_case(cases_from_openems(tmp)[0])
        self.assertAlmostEqual(row["implied_corrections_first_order"]["eps_eff_scale"], 1.08, delta=0.01)
        self.assertGreater(row["errors"]["resonance_pct"], 3.0)

    def test_model_sweep_covers_reference_and_margin(self) -> None:
        sweep = model_sweep(linear_sweep(2.389, 2.511, 501), 2.45)
        self.assertLessEqual(sweep[0], 0.8 * 2.389 + 1e-12)
        self.assertGreaterEqual(sweep[-1], 1.2 * 2.511 - 1e-12)
        self.assertLessEqual(sweep[1] - sweep[0], 0.001 + 1e-12)

    def test_cst_records_skip_non_simulation_kinds(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.jsonl"
            path.write_text("\n".join(json.dumps(r) for r in (
                _cst_record(), _cst_record("workflow_failure"))) + "\n", encoding="utf-8")
            cases = cases_from_cst_records(path)
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["reference"]["zin_at_resonance_imag_ohm"], 11.53)
        self.assertEqual(len(cases[0]["frequencies_ghz"]), 1001)

    def test_report_summary_and_no_overwrite(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            records = root / "records.jsonl"
            records.write_text(json.dumps(_cst_record()) + "\n", encoding="utf-8")
            _openems_folder(root / "cands", "a", GapParameters(eps_eff_scale=1.05))
            _openems_folder(root / "cands", "b", GapParameters(eps_eff_scale=1.07))
            report = measure_gap(records, root / "cands")
            self.assertEqual(report["summary"]["cst"]["independent_designs"], 1)
            self.assertEqual(report["summary"]["openems"]["cases"], 2)
            low, high = report["summary"]["openems"]["eps_eff_scale_range"]
            self.assertLess(low, high)
            path = write_gap_report(report, root / "out", "r1")
            self.assertTrue(path.is_file())
            with self.assertRaises(FileExistsError):
                write_gap_report(report, root / "out", "r1")

    def test_measure_gap_requires_cases(self) -> None:
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                measure_gap(None, tmp)

    def test_cli_writes_report(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _openems_folder(root / "cands", "a", GapParameters())
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = main(["analytic-gap", "--openems-candidates", str(root / "cands"),
                             "--out-dir", str(root / "out"), "--name", "r"])
            self.assertEqual(code, 0)
            self.assertTrue((root / "out" / "r" / "gap_report.json").is_file())
            self.assertIn("summary", json.loads(buffer.getvalue()))
            self.assertEqual(main(["analytic-gap"]), 1)


if __name__ == "__main__":
    unittest.main()
