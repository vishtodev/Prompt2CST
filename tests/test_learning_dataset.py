"""Tests for the v1 training-record schema, patch normalizer and CST-run converter.

Run folders are built synthetically in temporary directories; nothing here
reads gitignored outputs or contacts CST.
"""

from __future__ import annotations

import hashlib
import json
import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from prompt2cst.cli import main
from prompt2cst.cst_validation import CAND_005_CANONICAL_SHA256, ValidationSetupError, build_probe_patch_design
from prompt2cst.design import PatchInputs, calculate_rectangular_patch
from prompt2cst.design_ir import MeshConfiguration
from prompt2cst.learning.convert import export_dataset, label_outcome
from prompt2cst.learning.normalize import denormalize_patch, normalize_patch, reference_patch
from prompt2cst.learning.schema import (
    DatasetRecord,
    Outcome,
    PatchGeometryMM,
    RecordKind,
    SimulationResult,
    Spec,
    Substrate,
)
from prompt2cst.rf_metrics import sampled_s11_metrics

FIXTURE = Path(__file__).parent / "fixtures" / "cand_005_openems_plan.json"
FR4 = Substrate(relative_permittivity=4.3, loss_tangent=0.02, height_mm=1.6)
CAND_005_MM = PatchGeometryMM(
    patch_length_mm=28.1781, patch_width_mm=37.234, feed_offset_from_radiating_edge_mm=8.6687,
    ground_length_mm=40.1781, ground_width_mm=49.234, substrate_height_mm=1.6, metal_thickness_mm=0.035)


def _spec(band=(2.42, 2.48)) -> Spec:
    return Spec(spec_id="s", family="probe_fed_rect_patch", f0_ghz=2.45, target_band_ghz=band,
                s11_max_db=-10.0, substrate=FR4, source="test")


def _result(**kw) -> SimulationResult:
    base = dict(data_valid=True, sample_count=1001, sweep_ghz=(2.2, 2.7), resonance_ghz=2.45,
                resonance_at_sweep_edge=False, s11_min_db=-20.0, s11_at_f0_db=-19.0,
                band_containing_f0_ghz=(2.40, 2.50), bandwidth_containing_f0_mhz=100.0,
                zin_at_f0_ohm=(50.0, 0.0), zin_at_resonance_ohm=(50.0, 0.0), vswr_at_resonance=1.2,
                ascii_touchstone_consistency="consistent", steady_state_reached=True, solver_time_s=20.0)
    base.update(kw)
    return SimulationResult(**base)


class TestNormalizer(unittest.TestCase):
    def test_reference_matches_closed_form_function(self) -> None:
        ref = reference_patch(2.45, FR4)
        direct = calculate_rectangular_patch(PatchInputs(frequency_ghz=2.45, relative_permittivity=4.3,
                                                         substrate_height_mm=1.6, loss_tangent=0.02))
        self.assertEqual(ref.length_mm, direct.patch_length_mm)
        self.assertEqual(ref.width_mm, direct.patch_width_mm)
        self.assertEqual(ref.function, "prompt2cst.design.calculate_rectangular_patch")
        self.assertTrue(ref.assumptions)

    def test_cand_005_coordinates_and_round_trip(self) -> None:
        ref = reference_patch(2.45, FR4)
        u = normalize_patch(CAND_005_MM, ref)
        self.assertAlmostEqual(u.length_ratio, 28.1781 / ref.length_mm, places=12)
        self.assertAlmostEqual(u.feed_inset_ratio, 8.6687 / (28.1781 / 2), places=12)
        self.assertAlmostEqual(u.ground_margin_x_h, 3.75, places=9)
        back = denormalize_patch(u, ref)
        for key, value in CAND_005_MM.model_dump().items():
            self.assertAlmostEqual(getattr(back, key), value, places=9, msg=key)

    def test_feed_convention_edge_zero_centre_one(self) -> None:
        ref = reference_patch(2.45, FR4)
        near_edge = CAND_005_MM.model_copy(update={"feed_offset_from_radiating_edge_mm": 0.01})
        near_centre = CAND_005_MM.model_copy(update={"feed_offset_from_radiating_edge_mm": 28.1781 / 2 - 0.01})
        self.assertLess(normalize_patch(near_edge, ref).feed_inset_ratio, 0.001)
        self.assertGreater(normalize_patch(near_centre, ref).feed_inset_ratio, 0.999)

    def test_invalid_geometry_and_reference_mismatch_rejected(self) -> None:
        ref = reference_patch(2.45, FR4)
        with self.assertRaisesRegex(ValueError, "radiating edge"):
            normalize_patch(CAND_005_MM.model_copy(update={"feed_offset_from_radiating_edge_mm": 15.0}), ref)
        with self.assertRaisesRegex(ValueError, "ground plane"):
            normalize_patch(CAND_005_MM.model_copy(update={"ground_length_mm": 20.0}), ref)
        thick = Substrate(relative_permittivity=4.3, loss_tangent=0.02, height_mm=3.2)
        with self.assertRaisesRegex(ValueError, "substrate height"):
            normalize_patch(CAND_005_MM, reference_patch(2.45, thick))


class TestOutcomeLabels(unittest.TestCase):
    def test_precedence_rules(self) -> None:
        spec = _spec()
        self.assertEqual(label_outcome(_result(), spec), Outcome.SPEC_MET)
        self.assertEqual(label_outcome(_result(band_containing_f0_ghz=(2.43, 2.47)), spec), Outcome.BAND_NOT_COVERED)
        self.assertEqual(label_outcome(_result(s11_at_f0_db=-8.0, band_containing_f0_ghz=None), spec),
                         Outcome.OFF_TARGET)
        self.assertEqual(label_outcome(_result(s11_min_db=-7.0, s11_at_f0_db=-6.0), spec), Outcome.NO_MATCH)
        # edge resonance wins even when everything else looks good
        self.assertEqual(label_outcome(_result(resonance_at_sweep_edge=True), spec), Outcome.EDGE_RESONANCE)
        # without a target band, f0 inside a matched band is enough
        self.assertEqual(label_outcome(_result(band_containing_f0_ghz=(2.44, 2.46)), _spec(band=None)),
                         Outcome.SPEC_MET)

    def test_threshold_boundary_is_inclusive(self) -> None:
        self.assertEqual(label_outcome(_result(s11_at_f0_db=-10.0), _spec()), Outcome.SPEC_MET)


class TestSchema(unittest.TestCase):
    def _record_kwargs(self, **kw):
        ref = reference_patch(2.45, FR4)
        base = dict(record_kind=RecordKind.SIMULATION, record_id="r", design_id="d", simulation_id="r",
                    simulation_config_id="c", topology="probe_fed_rect_patch", spec=_spec(),
                    geometry_mm=CAND_005_MM, substrate=FR4, reference_design=ref,
                    normalized=normalize_patch(CAND_005_MM, ref),
                    solver={"solver_type": "time_domain", "frequency_min_ghz": 2.2, "frequency_max_ghz": 2.7,
                            "boundaries": {}},
                    mesh={"label": "cst_default"}, result=_result(), outcome=Outcome.SPEC_MET,
                    provenance={"source_summary_path": "x", "project_path": None, "plan_id": None,
                                "plan_content_sha256": None, "design_ir_sha256": None, "evidence_kind": None,
                                "run_created_at": None, "converter_version": "1.0", "exported_at": "t"})
        base.update(kw)
        return base

    def test_valid_record_and_strictness(self) -> None:
        DatasetRecord(**self._record_kwargs())
        with self.assertRaises(ValidationError):
            DatasetRecord(**self._record_kwargs(unexpected_field=1))

    def test_kinds_cannot_mix_results_and_failures(self) -> None:
        with self.assertRaises(ValidationError):
            DatasetRecord(**self._record_kwargs(result=None))
        with self.assertRaises(ValidationError):
            DatasetRecord(**self._record_kwargs(record_kind=RecordKind.WORKFLOW_FAILURE,
                                                failure={"stage": "solver", "status": "failed"}))
        DatasetRecord(**self._record_kwargs(record_kind=RecordKind.WORKFLOW_FAILURE, result=None, outcome=None,
                                            failure={"stage": "solver", "status": "failed"}))


def _curve(fr: float, n: int = 501):
    freqs = [2.2 + 0.5 * i / (n - 1) for i in range(n)]
    zs = [36.0 / (1 + 1j * 22.0 * (f / fr - fr / f)) + 8j for f in freqs]
    return freqs, [(z - 50) / (z + 50) for z in zs]


class _Runs:
    """Builds synthetic run folders shaped like cst_validation output."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, name: str, *, mesh=None, fr=2.45, status="completed", topology=None, cells=50000,
              failed_stage=None) -> Path:
        run = self.root / name
        run.mkdir(parents=True)
        design = build_probe_patch_design(FIXTURE, CAND_005_CANONICAL_SHA256, project_name=name, mesh=mesh)
        ir = design.model_dump(mode="json")
        if topology:
            ir["project"]["requested_topology"] = topology
        (run / "design_ir.json").write_text(json.dumps(ir), encoding="utf-8")
        freqs, gammas = _curve(fr)
        ascii_pts = [{"frequency_ghz": f, "value": 20 * math.log10(abs(g))} for f, g in zip(freqs, gammas)]
        ascii_path = run / f"{name}_s11_extracted.txt"
        ascii_path.write_text("Frequency / GHz   S1,1/abs,dB\n" + "".join(
            f"{p['frequency_ghz']:.9f} {p['value']:.9f}\n" for p in ascii_pts), encoding="utf-8")
        ts_path = run / f"{name}_s11_extracted.s1p"
        ts_path.write_text("# GHz S RI R 50\n" + "".join(f"{f:.9f} {g.real:.12f} {g.imag:.12f}\n"
                                                         for f, g in zip(freqs, gammas)), encoding="utf-8")
        from prompt2cst.cst_bridge import parse_touchstone_s1p, read_cst_ascii_curve

        metrics = sampled_s11_metrics(read_cst_ascii_curve(ascii_path)["points"], parse_touchstone_s1p(ts_path), 2.45)
        stages = {"plan": {"status": "verified"}, "approval": {"status": "completed"},
                  "project_creation": {"status": "completed"},
                  "solver": {"status": "completed", "solver_log": {"available": True, "mesh_cells": cells,
                                                                   "steady_state_reached": True,
                                                                   "total_solver_time_s": 21.0}},
                  "extraction": {"status": "completed", "artifacts": {"ascii_path": str(ascii_path),
                                                                      "touchstone_path": str(ts_path)}}}
        if failed_stage:
            stages[failed_stage] = {"status": "failed", "error": f"{failed_stage} broke"}
        summary = {"kind": "cst_probe_patch_validation", "status": status, "plan_id": f"plan_{name}",
                   "approval_hash": hashlib.sha256(name.encode()).hexdigest(), "created_at": "2026-12-08T00:00:00",
                   "project_path": str(run / f"{name}.cst"), "evidence_kind": "CST_SIMULATION",
                   "metrics": metrics, "stages": stages,
                   "provenance": {"design_ir_sha256": hashlib.sha256(json.dumps(ir).encode()).hexdigest(),
                                  "source_references": [f"openems_plan_sha256:{CAND_005_CANONICAL_SHA256}"]}}
        (run / "validation_summary.json").write_text(json.dumps(summary), encoding="utf-8")
        return run


class TestConversion(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.src = self.root / "outputs"
        self.runs = _Runs(self.src)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _export(self, name="v1"):
        summary = export_dataset(self.src, self.root / "datasets", name)
        lines = (Path(summary["output_dir"]) / "records.jsonl").read_text(encoding="utf-8").splitlines()
        return summary, [DatasetRecord.model_validate_json(line) for line in lines]

    def test_mesh_variants_share_design_id(self) -> None:
        self.runs.write("default")
        self.runs.write("L1", mesh=MeshConfiguration(lines_per_wavelength=10, cells_per_max_box_edge=13), cells=27132)
        self.runs.write("L2", mesh=MeshConfiguration(lines_per_wavelength=13, cells_per_max_box_edge=17), cells=45000)
        summary, records = self._export()
        self.assertEqual(summary["records_written"], 3)
        self.assertEqual(summary["unique_designs"], 1)
        self.assertEqual(summary["unique_simulation_configs"], 3)
        self.assertEqual(len({r.design_id for r in records}), 1)
        self.assertEqual(len({r.simulation_id for r in records}), 3)
        self.assertEqual(sorted(r.mesh.label for r in records), ["cst_default", "wave10_box13", "wave13_box17"])
        self.assertTrue(all(r.provenance.summary_metrics_match for r in records))

    def test_raw_and_normalized_values_and_spec(self) -> None:
        self.runs.write("default")
        _, (record,) = self._export()
        self.assertEqual(record.geometry_mm.feed_offset_from_radiating_edge_mm, 8.6687)
        self.assertEqual(record.substrate.relative_permittivity, 4.3)
        self.assertAlmostEqual(denormalize_patch(record.normalized, record.reference_design).patch_length_mm,
                               record.geometry_mm.patch_length_mm, places=9)
        self.assertEqual(record.spec.target_band_ghz, (2.42, 2.48))
        self.assertIn("evaluation_summary.json", record.spec.source)
        self.assertEqual(record.record_kind, RecordKind.SIMULATION)
        self.assertIsNotNone(record.outcome)
        self.assertEqual(record.schema_version, "1.0")
        self.assertTrue(record.provenance.raw_ascii_sha256)

    def test_failures_and_skips_are_kept_apart(self) -> None:
        self.runs.write("ok")
        self.runs.write("solver_failed", status="failed", failed_stage="solver")
        self.runs.write("not_run", status="approval_required")
        self.runs.write("dipole", topology="center-fed dipole")
        stray = self.src / "cst_preflight" / "preflight_dipole_s11_extracted.txt"
        stray.parent.mkdir(parents=True)
        stray.write_text("Frequency / GHz   S1,1/abs,dB\n2.0 -8\n", encoding="utf-8")
        summary, records = self._export()
        kinds = {r.provenance.plan_id: r.record_kind for r in records}
        self.assertEqual(kinds["plan_ok"], RecordKind.SIMULATION)
        self.assertEqual(kinds["plan_solver_failed"], RecordKind.WORKFLOW_FAILURE)
        failed = next(r for r in records if r.provenance.plan_id == "plan_solver_failed")
        self.assertIsNone(failed.result)
        self.assertIsNone(failed.outcome)
        self.assertEqual(failed.failure.stage, "solver")
        reasons = " | ".join(s["reason"] for s in summary["skipped"])
        self.assertIn("not attempted", reasons)
        self.assertIn("unsupported topology", reasons)
        self.assertIn("preflight", reasons)
        self.assertEqual(summary["records_by_kind"], {"simulation": 1, "workflow_failure": 1})

    def test_summary_mismatch_is_flagged(self) -> None:
        run = self.runs.write("ok")
        path = run / "validation_summary.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["metrics"]["resonance_ghz"] = 2.40
        path.write_text(json.dumps(data), encoding="utf-8")
        summary, (record,) = self._export()
        self.assertFalse(record.provenance.summary_metrics_match)
        self.assertEqual(len(summary["summary_metrics_mismatches"]), 1)

    def test_source_files_unchanged_and_exports_never_overwritten(self) -> None:
        self.runs.write("ok")
        before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.src.rglob("*") if p.is_file()}
        self._export("v1")
        after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.src.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        with self.assertRaises(FileExistsError):
            export_dataset(self.src, self.root / "datasets", "v1")

    def test_copied_run_is_deduplicated(self) -> None:
        import shutil

        run = self.runs.write("ok")
        shutil.copytree(run, self.src / "copy_of_ok")
        summary, records = self._export()
        self.assertEqual(summary["records_written"], 1)
        self.assertEqual(summary["duplicates_dropped"], 1)

    def test_protected_destination_refused(self) -> None:
        from prompt2cst.cst_bridge import default_output_dir

        protected = default_output_dir() / "agent_patch_openems" / "datasets"  # the frozen cand_005 workspace
        with self.assertRaises(ValidationSetupError):
            export_dataset(self.src, protected, "v1")
        self.assertFalse((protected / "v1").exists())

    def test_cli(self) -> None:
        self.runs.write("ok")
        from unittest.mock import patch

        with patch("builtins.print") as printed:
            code = main(["dataset-export", "--source", str(self.src), "--out-dir", str(self.root / "ds"),
                         "--name", "cli_v1"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(printed.call_args.args[0])["records_written"], 1)
        with patch("sys.stderr"):
            self.assertEqual(main(["dataset-export", "--source", str(self.src), "--out-dir",
                                   str(self.root / "ds"), "--name", "cli_v1"]), 1)


if __name__ == "__main__":
    unittest.main()
