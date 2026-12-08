"""Offline tests for the CST mesh-convergence study.

Only the CST/COM boundary is faked.  PlanService, DesignIR, validation,
compilation, approval, metrics and the convergence analysis run for real.
Nothing here is a CST result.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from prompt2cst import cst_mesh_study
from prompt2cst.cli import main
from prompt2cst.cst_bridge import SOLVER_APIS, read_cst_solver_log
from prompt2cst.cst_compiler.mesh import compile_mesh
from prompt2cst.cst_mesh_study import (
    MESH_LEVELS,
    TOLERANCES,
    MeshLevel,
    analyze_mesh_study,
    plan_mesh_study,
    resonance_band,
    run_mesh_study,
)
from prompt2cst.cst_validation import CAND_005_CANONICAL_SHA256, ValidationSetupError, build_probe_patch_design
from prompt2cst.design_ir import MeshConfiguration
from prompt2cst.validation import validate_design

FIXTURE = Path(__file__).parent / "fixtures" / "cand_005_openems_plan.json"
REAL_LOG = Path(__file__).parent / "fixtures" / "cst2026_le_export" / "Model_log_cand_005.log"


def _curve(fr: float, depth_q: float = 22.0, n: int = 1001):
    freqs = [2.2 + 0.5 * i / (n - 1) for i in range(n)]
    zs = [36.0 / (1 + 1j * depth_q * (f / fr - fr / f)) + 8j for f in freqs]
    gammas = [(z - 50) / (z + 50) for z in zs]
    return freqs, gammas


class _FakeMeshBridge:
    """Stands in for the CST COM boundary; cells and resonance follow the compiled mesh."""

    def __init__(self, out: Path, *, cells_fn=None, fr_fn=None, fail_wave=None, steady=True) -> None:
        self.out = Path(out)
        self.cells_fn = cells_fn or (lambda wave: int(20 * wave ** 3))
        self.fr_fn = fr_fn or (lambda wave: 2.43 - 0.2 * math.exp(-wave / 3.0))
        self.fail_wave = fail_wave
        self.steady = steady
        self.wave = None
        self.calls: list[str] = []

    def execute_compiled_design(self, compiled, project_name, overwrite=False, on_completed=None, is_cancelled=None):
        self.calls.append("execute")
        mesh_ops = [op for op in compiled.operations if op.operation_id == "mesh"]
        assert len(mesh_ops) == 1, "every mesh-study plan must contain exactly one mesh operation"
        self.wave = float(re.search(r'"StepsPerWaveNear", "([\d.]+)"', mesh_ops[0].history).group(1))
        self.out.mkdir(parents=True, exist_ok=True)
        path = self.out / f"{project_name}.cst"
        path.write_bytes(b"fake")
        return {"status": "completed", "write_performed": True, "project_path": str(path),
                "completed_operations": [], "solver_run": False, "warnings": []}

    def run_solver(self, project_path, solver_type="time_domain"):
        self.calls.append("solve")
        if self.fail_wave is not None and self.wave >= self.fail_wave:
            raise RuntimeError("mesh cell limit of the Learning Edition exceeded")
        result_dir = Path(project_path).with_suffix("") / "Result"
        result_dir.mkdir(parents=True, exist_ok=True)
        tail = "Steady state energy criterion met, solver finished successfully." if self.steady else ""
        (result_dir / "Model.log").write_text(
            f"Number of mesh cells:             \t{self.cells_fn(self.wave)}\n"
            f"Simulated number of time steps:   \t5000\nTotal solver time:                \t30 \ts\n{tail}\n",
            encoding="utf-8")
        api, verified = SOLVER_APIS[solver_type]
        return {"status": "completed", "solver_type": solver_type, "solver_api": f"{api}.Start",
                "solver_api_live_verified": verified, "elapsed_seconds": 40.0}

    def extract_results(self, project_path, artifact_tag=""):
        self.calls.append("extract")
        freqs, gammas = _curve(self.fr_fn(self.wave))
        ascii_points = [{"frequency_ghz": f, "value": 20 * math.log10(abs(g))} for f, g in zip(freqs, gammas)]
        ascii_path = self.out / "s11.txt"
        ascii_path.write_text("Frequency / GHz   S1,1/abs,dB\n" + "".join(
            f"{p['frequency_ghz']:.9f} {p['value']:.9f}\n" for p in ascii_points), encoding="utf-8")
        touchstone = [{"frequency_ghz": f, "gamma_re": g.real, "gamma_im": g.imag, "reference_impedance_ohm": 50.0}
                      for f, g in zip(freqs, gammas)]
        return {"status": "completed", "raw_extracted": {
            "ascii_s11_db": ascii_points, "ascii_value_label": "S1,1/abs,dB", "ascii_value_is_db": True,
            "touchstone_s11": touchstone, "ascii_path": str(ascii_path), "stale_exports_ignored": []}}


class TestMeshCompilationAndValidation(unittest.TestCase):
    def test_mesh_settings_block(self) -> None:
        text = compile_mesh(MeshConfiguration(lines_per_wavelength=16, cells_per_max_box_edge=21))
        self.assertEqual(text.splitlines(), [
            "With MeshSettings", '    .SetMeshType "Hex"', '    .Set "StepsPerWaveNear", "16"',
            '    .Set "StepsPerWaveFar", "16"', '    .Set "StepsPerBoxNear", "21"', "End With"])
        self.assertNotIn("StepsPerBoxNear", compile_mesh(MeshConfiguration(lines_per_wavelength=16)))

    def test_mesh_requires_time_domain(self) -> None:
        mesh = MeshConfiguration(lines_per_wavelength=16)
        td = build_probe_patch_design(FIXTURE, mesh=mesh)
        self.assertFalse(validate_design(td).blocking)
        fd = build_probe_patch_design(FIXTURE, solver_type="frequency_domain", mesh=mesh)
        report = validate_design(fd)
        self.assertTrue(report.blocking)
        self.assertIn("mesh.solver_mismatch", [f.code for f in report.findings])

    def test_levels_stay_below_learning_edition_limit_by_design(self) -> None:
        self.assertGreaterEqual(len(MESH_LEVELS), 3)
        waves = [lvl.lines_per_wavelength for lvl in MESH_LEVELS]
        boxes = [lvl.cells_per_max_box_edge for lvl in MESH_LEVELS]
        self.assertEqual(waves, sorted(set(waves)))
        self.assertEqual(boxes, sorted(set(boxes)))
        # Worst case: cubic growth from the measured 19,584-cell default run at the coarsest assumed default.
        self.assertLess(19_584 * (waves[-1] / 15) ** 3, cst_mesh_study.LEARNING_EDITION_CELL_LIMIT)


class TestSolverLog(unittest.TestCase):
    def test_real_cst_log(self) -> None:
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "run.cst"
            (Path(tmp) / "run" / "Result").mkdir(parents=True)
            (Path(tmp) / "run" / "Result" / "Model.log").write_bytes(REAL_LOG.read_bytes())
            log = read_cst_solver_log(project)
        self.assertTrue(log["available"])
        self.assertEqual(log["mesh_cells"], 19584)
        self.assertEqual(log["total_solver_time_s"], 21.0)
        self.assertEqual(log["time_steps"], 5495)
        self.assertEqual(log["accuracy_limit_db"], -40.0)
        self.assertTrue(log["steady_state_reached"])

    def test_missing_log_is_unavailable_not_estimated(self) -> None:
        with TemporaryDirectory() as tmp:
            log = read_cst_solver_log(Path(tmp) / "none.cst")
        self.assertFalse(log["available"])
        self.assertNotIn("mesh_cells", log)


class _StudyCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.study = self.root / "study"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def plan(self, levels=MESH_LEVELS):
        return plan_mesh_study(FIXTURE, CAND_005_CANONICAL_SHA256, study_dir=self.study, levels=levels)

    def run_study(self, planned, approved=True, **fake_kwargs):
        bridges = []

        def factory(out):
            bridges.append(_FakeMeshBridge(out, **fake_kwargs))
            return bridges[-1]

        result = run_mesh_study(planned["study_dir"], planned["manifest_sha256"], approved=approved,
                                approved_by="test", bridge_factory=factory)
        return result, bridges


class TestPlanning(_StudyCase):
    def test_plans_differ_only_in_mesh_and_write_nothing_to_cst(self) -> None:
        planned = self.plan()
        manifest = planned["manifest"]
        self.assertEqual(len(manifest["levels"]), len(MESH_LEVELS))
        self.assertEqual(manifest["tolerances"], TOLERANCES)
        self.assertEqual(len({lvl["approval_hash"] for lvl in manifest["levels"]}), len(MESH_LEVELS))
        self.assertEqual(sorted(p.name for p in self.study.iterdir()), [".prompt2cst-state", "manifest.json"])
        self.assertEqual(planned["manifest_sha256"],
                         hashlib.sha256((self.study / "manifest.json").read_bytes()).hexdigest())
        self.assertFalse(list(self.study.rglob("*.cst")))

    def test_refuses_existing_folder_and_protected_locations(self) -> None:
        self.study.mkdir()
        with self.assertRaises(ValidationSetupError):
            self.plan()
        with self.assertRaises(ValidationSetupError):
            plan_mesh_study(FIXTURE, study_dir=FIXTURE.parent / "mesh")
        self.assertFalse((FIXTURE.parent / "mesh").exists())

    def test_requires_three_levels_and_verified_source(self) -> None:
        with self.assertRaises(ValidationSetupError):
            self.plan(levels=MESH_LEVELS[:2])
        with self.assertRaises(ValidationSetupError):
            plan_mesh_study(FIXTURE, "0" * 64, study_dir=self.root / "other")


class TestRunGating(_StudyCase):
    def test_manifest_hash_and_approval_gate(self) -> None:
        planned = self.plan()
        bad = dict(planned, manifest_sha256="0" * 64)
        result, bridges = self.run_study(bad)
        self.assertEqual(result["status"], "manifest_hash_mismatch")
        self.assertEqual(bridges, [])
        result, bridges = self.run_study(planned, approved=False)
        self.assertEqual(result["status"], "approval_required")
        self.assertEqual(bridges, [])

    def test_tampered_manifest_is_rejected(self) -> None:
        planned = self.plan()
        path = self.study / "manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["tolerances"]["resonance_mhz"] = 500.0
        path.write_text(json.dumps(data), encoding="utf-8")
        result, bridges = self.run_study(planned)
        self.assertEqual(result["status"], "manifest_hash_mismatch")
        self.assertEqual(bridges, [])

    def test_tampered_level_plan_stops_at_that_level(self) -> None:
        planned = self.plan()
        plan_id = planned["manifest"]["levels"][1]["plan_id"]
        plan_file = self.study / ".prompt2cst-state" / "plans" / f"{plan_id}.json"
        data = json.loads(plan_file.read_text(encoding="utf-8"))
        data["design_ir"]["parameters"]["patch_length_mm"]["value"] = 30.0
        plan_file.write_text(json.dumps(data), encoding="utf-8")
        result, bridges = self.run_study(planned)
        statuses = [lvl["status"] for lvl in result["levels"]]
        self.assertEqual(statuses[0], "completed")
        self.assertNotEqual(statuses[1], "completed")
        self.assertTrue(all(s == "not_attempted" for s in statuses[2:]))
        self.assertEqual(bridges[1].calls, [])

    def test_second_run_cannot_reuse_approvals_or_overwrite(self) -> None:
        planned = self.plan()
        self.run_study(planned)
        result, bridges = self.run_study(planned)
        self.assertEqual(result["levels"][0]["status"], "refused")
        self.assertEqual(bridges, [])


class TestStudyOutcomes(_StudyCase):
    def test_converging_study(self) -> None:
        result, bridges = self.run_study(self.plan())
        analysis = result["analysis"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(analysis["verdict"], "converged", analysis["reasons"])
        self.assertTrue(analysis["cells_strictly_increasing"])
        self.assertEqual([b.calls for b in bridges], [["execute", "solve", "extract"]] * len(MESH_LEVELS))
        for name in ("manifest.json", "study_summary.json", "mesh_convergence_report.md"):
            self.assertTrue((self.study / name).is_file(), name)
        for lvl in result["levels"]:
            self.assertTrue((Path(lvl["output_dir"]) / "validation_summary.json").is_file())
        report = (self.study / "mesh_convergence_report.md").read_text(encoding="utf-8")
        self.assertIn("Verdict: **converged**", report)
        self.assertIn("not an agreement verdict", report)

    def test_constant_cell_count_means_mesh_not_applied(self) -> None:
        result, _ = self.run_study(self.plan(), cells_fn=lambda wave: 19584)
        self.assertEqual(result["analysis"]["verdict"], "mesh_not_applied")

    def test_drifting_resonance_is_not_converged(self) -> None:
        result, _ = self.run_study(self.plan(), fr_fn=lambda wave: 2.30 + 0.004 * wave)
        self.assertEqual(result["analysis"]["verdict"], "not_converged")

    def test_cell_limit_failure_stops_and_is_recorded(self) -> None:
        result, bridges = self.run_study(self.plan(), fail_wave=16)
        statuses = [lvl["status"] for lvl in result["levels"]]
        self.assertEqual(statuses[:2], ["completed", "completed"])
        self.assertEqual(statuses[2], "failed")
        self.assertIn("cell limit", result["levels"][2]["error"])
        self.assertEqual(statuses[3:], ["not_attempted", "not_attempted"])
        self.assertEqual(result["analysis"]["verdict"], "insufficient_levels")
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(len(bridges), 3)

    def test_unsteady_solve_blocks_convergence(self) -> None:
        result, _ = self.run_study(self.plan(), steady=False)
        self.assertEqual(result["analysis"]["verdict"], "not_converged")


class TestAnalysisUnits(unittest.TestCase):
    def test_resonance_band(self) -> None:
        pts = [{"frequency_ghz": 2.40 + 0.01 * i, "value": v} for i, v in enumerate([-5, -11, -14, -12, -6])]
        band = resonance_band(pts)
        self.assertAlmostEqual(band["width_mhz"], 20.0)
        self.assertIsNone(resonance_band([{"frequency_ghz": 2.4, "value": -5}]))

    def test_missing_metric_blocks_convergence(self) -> None:
        base = {"status": "completed", "steady_state_reached": True, "resonance_ghz": 2.43,
                "s11_at_resonance_db": -13.0, "s11_at_f0_db": -9.0, "zin_at_resonance_real_ohm": 34.0,
                "zin_at_resonance_imag_ohm": 9.0, "band_around_resonance_mhz": 38.0}
        levels = [dict(base, name=f"L{i}", mesh_cells=1000 * i) for i in range(1, 4)]
        self.assertEqual(analyze_mesh_study(levels)["verdict"], "converged")
        levels[-1]["zin_at_resonance_real_ohm"] = None
        self.assertEqual(analyze_mesh_study(levels)["verdict"], "not_converged")
        levels[-1]["mesh_cells"] = None
        self.assertEqual(analyze_mesh_study(levels)["verdict"], "mesh_not_verified")

    def test_level_names_are_unique(self) -> None:
        self.assertEqual(len({lvl.name for lvl in MESH_LEVELS}), len(MESH_LEVELS))
        self.assertEqual(MeshLevel(9, 12.5, 16).name, "L9_wave12.5_box16")


class TestDiagnostics(_StudyCase):
    def test_parabolic_minimum_resolves_sub_sample_shift(self) -> None:
        from prompt2cst.cst_mesh_study import parabolic_minimum_ghz

        pts = [{"frequency_ghz": 2.40 + 0.001 * i, "value": (2.40 + 0.001 * i - 2.4203) ** 2 * 1e4 - 13}
               for i in range(41)]
        self.assertAlmostEqual(parabolic_minimum_ghz(pts), 2.4203, places=6)
        self.assertIsNone(parabolic_minimum_ghz(pts[:15]))  # minimum at the edge

    def test_steady_drift_is_flagged_without_changing_verdict(self) -> None:
        from prompt2cst.cst_mesh_study import trend_warnings

        base = {"status": "completed", "steady_state_reached": True, "resonance_ghz": 2.4395,
                "resonance_interpolated_ghz": 2.4396, "s11_at_f0_db": -11.7, "zin_at_resonance_real_ohm": 34.4,
                "band_around_resonance_mhz": 36.0}
        levels = [dict(base, name=f"L{i}", mesh_cells=1000 * i, s11_at_resonance_db=-13.5 + 0.17 * i,
                       zin_at_resonance_imag_ohm=9.3 + 0.55 * i) for i in range(1, 6)]
        analysis = analyze_mesh_study(levels)
        self.assertEqual(analysis["verdict"], "converged")  # pre-registered rule unchanged
        flagged = {t["metric"] for t in analysis["trend_warnings"]}
        self.assertEqual(flagged, {"s11_at_resonance_db", "zin_at_resonance_imag_ohm"})
        self.assertTrue(analysis["qualifications"])
        # A decaying sequence is not flagged.
        decaying = [dict(lvl, zin_at_resonance_imag_ohm=9.3 + 2.0 * (1 - 0.3 ** i),
                         s11_at_resonance_db=-13.0) for i, lvl in enumerate(levels, 1)]
        self.assertEqual(trend_warnings(decaying), [])

    def test_near_cell_limit_is_a_qualification(self) -> None:
        base = {"status": "completed", "steady_state_reached": True, "resonance_ghz": 2.43,
                "s11_at_resonance_db": -13.0, "s11_at_f0_db": -9.0, "zin_at_resonance_real_ohm": 34.0,
                "zin_at_resonance_imag_ohm": 9.0}
        levels = [dict(base, name=f"L{i}", mesh_cells=c) for i, c in enumerate((40_000, 70_000, 96_000), 1)]
        self.assertTrue(any("Learning Edition limit" in q for q in analyze_mesh_study(levels)["qualifications"]))

    def test_reanalyze_rewrites_report_without_cst(self) -> None:
        from prompt2cst.cst_mesh_study import reanalyze_study

        planned = self.plan()
        result, _ = self.run_study(planned)
        (self.study / "mesh_convergence_report.md").unlink()
        cst_before = sorted(str(p) for p in self.study.rglob("*.cst"))
        again = reanalyze_study(self.study)
        self.assertEqual(again["analysis"]["verdict"], result["analysis"]["verdict"])
        self.assertTrue(all("resonance_interpolated_ghz" in lvl for lvl in again["levels"]))
        self.assertTrue((self.study / "mesh_convergence_report.md").is_file())
        self.assertEqual(sorted(str(p) for p in self.study.rglob("*.cst")), cst_before)


class TestAtomicReplaceRetry(unittest.TestCase):
    """OneDrive/antivirus locks made the first real mesh-study plan fail with PermissionError."""

    def test_transient_lock_is_retried(self) -> None:
        from prompt2cst.workflow import replace_with_retry

        with TemporaryDirectory() as tmp:
            temp, target = Path(tmp) / "a.tmp", Path(tmp) / "a.json"
            temp.write_text("new", encoding="utf-8")
            real = Path.replace
            calls = {"n": 0}

            def flaky(self, dst):
                calls["n"] += 1
                if calls["n"] < 3:
                    raise PermissionError("[WinError 5] Access is denied")
                return real(self, dst)

            with patch.object(Path, "replace", flaky), patch("prompt2cst.workflow.time.sleep"):
                replace_with_retry(temp, target)
            self.assertEqual(target.read_text(encoding="utf-8"), "new")
            self.assertEqual(calls["n"], 3)

    def test_persistent_lock_raises_and_cleans_up(self) -> None:
        from prompt2cst.workflow import replace_with_retry

        with TemporaryDirectory() as tmp:
            temp, target = Path(tmp) / "a.tmp", Path(tmp) / "a.json"
            temp.write_text("new", encoding="utf-8")
            with patch.object(Path, "replace", side_effect=PermissionError("locked")), \
                    patch("prompt2cst.workflow.time.sleep"), self.assertRaises(PermissionError):
                replace_with_retry(temp, target, attempts=3)
            self.assertFalse(temp.exists())
            self.assertFalse(target.exists())

    def test_other_errors_are_not_retried(self) -> None:
        from prompt2cst.workflow import replace_with_retry

        with TemporaryDirectory() as tmp:
            calls = {"n": 0}

            def broken(self, dst):
                calls["n"] += 1
                raise FileNotFoundError("gone")

            with patch.object(Path, "replace", broken), self.assertRaises(FileNotFoundError):
                replace_with_retry(Path(tmp) / "x.tmp", Path(tmp) / "x.json")
            self.assertEqual(calls["n"], 1)


class TestCli(unittest.TestCase):
    def test_plan_then_unapproved_run(self) -> None:
        with TemporaryDirectory() as tmp:
            study = Path(tmp) / "s"
            with patch("builtins.print") as printed:
                code = main(["cst-mesh-study-plan", "--openems-plan", str(FIXTURE), "--study-dir", str(study)])
            self.assertEqual(code, 0)
            out = json.loads(printed.call_args.args[0])
            self.assertEqual(len(out["levels"]), len(MESH_LEVELS))
            with patch("prompt2cst.cst_mesh_study.CSTBridge") as bridge_cls, patch("builtins.print"):
                code = main(["cst-mesh-study-run", "--study-dir", str(study),
                             "--manifest-sha256", out["manifest_sha256"]])
            self.assertEqual(code, 1)
            bridge_cls.assert_not_called()
            self.assertFalse(list(study.rglob("*.cst")))


if __name__ == "__main__":
    unittest.main()
