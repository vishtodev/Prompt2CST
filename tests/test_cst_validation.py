"""Offline tests for the CST probe-patch validation workflow.

Only the external CST/COM boundary is replaced by fakes.  PlanService,
DesignIR, validation, compilation, approval, metric derivation and reporting
run for real.  Nothing here is a CST result.
"""

from __future__ import annotations

import json
import math
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import get_args
from unittest.mock import MagicMock, patch

from prompt2cst import cst_bridge
from prompt2cst.adapters import dipole_to_design_ir
from prompt2cst.cli import main
from prompt2cst.cst_bridge import SOLVER_APIS, CSTBridge
from prompt2cst.cst_compiler.compiler import compile_design
from prompt2cst.cst_validation import (
    CAND_005_CANONICAL_SHA256,
    CAND_005_OPENEMS_REFERENCE,
    ValidationSetupError,
    build_probe_patch_design,
    ensure_safe_output_dir,
    prepare_probe_patch_plan,
    run_cst_preflight,
    run_probe_patch_validation,
)
from prompt2cst.design import DipoleInputs, calculate_center_fed_dipole
from prompt2cst.design_ir import SolverConfiguration
from prompt2cst.plan_service import PlanService
from prompt2cst.workflow import WorkflowState

FIXTURE = Path(__file__).parent / "fixtures" / "cand_005_openems_plan.json"


def _sweep(n: int = 1001, lo: float = 2.2, hi: float = 2.7, fr: float = 2.46, r: float = 36.0,
           q: float = 22.0, x0: float = 8.0):
    freqs = [lo + (hi - lo) * i / (n - 1) for i in range(n)]
    zs = [r / (1 + 1j * q * (f / fr - fr / f)) + 1j * x0 for f in freqs]
    gammas = [(z - 50) / (z + 50) for z in zs]
    ascii_pts = [{"frequency_ghz": f, "value": 20 * math.log10(abs(g))} for f, g in zip(freqs, gammas)]
    ts = [{"frequency_ghz": f, "gamma_re": g.real, "gamma_im": g.imag, "reference_impedance_ohm": 50.0}
          for f, g in zip(freqs, gammas)]
    return ascii_pts, ts, zs, freqs


class _FakeCSTBridge:
    """Stands in for the CST COM boundary only."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[tuple[str, dict]] = []
        self.solver_error: Exception | None = None
        self.solver_result: dict | None = None
        self.extraction: dict | None = None
        self.execute_error: Exception | None = None

    def execute_compiled_design(self, compiled, project_name, overwrite=False, on_completed=None, is_cancelled=None):
        self.calls.append(("execute", {"project_name": project_name, "ops": len(compiled.operations)}))
        if self.execute_error:
            raise self.execute_error
        path = self.root / f"{project_name}.cst"
        if path.exists() and not overwrite:
            raise FileExistsError(path)
        path.write_bytes(b"fake")
        return {"status": "completed", "write_performed": True, "project_path": str(path),
                "completed_operations": [], "solver_run": False, "warnings": []}

    def run_solver(self, project_path, solver_type="time_domain"):
        self.calls.append(("solve", {"solver_type": solver_type}))
        if self.solver_error:
            raise self.solver_error
        if self.solver_result is not None:
            return self.solver_result
        api, verified = SOLVER_APIS[solver_type]
        return {"status": "completed", "solver_type": solver_type, "solver_api": f"{api}.Start",
                "solver_api_live_verified": verified, "project_path": str(project_path)}

    def extract_results(self, project_path, artifact_tag=""):
        self.calls.append(("extract", {"artifact_tag": artifact_tag}))
        if self.extraction is not None:
            return self.extraction
        ascii_pts, ts, _, _ = _sweep()
        return {"status": "completed", "extracted": {}, "unavailable": [], "raw_extracted": {
            "ascii_s11_db": ascii_pts, "ascii_value_label": "S1,1/abs,dB", "ascii_value_is_db": True,
            "touchstone_s11": ts, "ascii_path": "s11.txt", "touchstone_path": "s11.s1p",
            "raw_results_path": "raw.json", "stale_exports_ignored": []}}


class _WorkflowCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.out = self.tmp / "cst_validation_cand_005"
        self.out.mkdir()
        self.fake = _FakeCSTBridge(self.out)
        self.service = PlanService(root=self.out / ".prompt2cst-state", bridge_factory=lambda: self.fake)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def plan(self) -> dict:
        return prepare_probe_patch_plan(self.service, FIXTURE, CAND_005_CANONICAL_SHA256)

    def run_plan(self, preview: dict, **overrides) -> dict:
        kwargs = dict(plan_id=preview["plan_id"], approval_hash=preview["approval_hash"],
                      approved=True, output_dir=self.out)
        kwargs.update(overrides)
        return run_probe_patch_validation(self.service, self.fake, **kwargs)

    def cst_calls(self) -> list[str]:
        return [c[0] for c in self.fake.calls]


class TestPlanCreation(_WorkflowCase):
    def test_plan_is_read_only_and_approval_gated(self) -> None:
        preview = self.plan()
        self.assertTrue(preview["approval_allowed"])
        self.assertFalse(preview["write_performed"])
        self.assertEqual(self.cst_calls(), [])
        self.assertEqual(self.service.get_design_ir(preview["plan_id"]).solver.type, "time_domain")

    def test_plan_rejects_openems_hash_mismatch(self) -> None:
        with self.assertRaises(ValidationSetupError):
            prepare_probe_patch_plan(self.service, FIXTURE, "0" * 64)

    def test_plan_rejects_missing_source(self) -> None:
        with self.assertRaises(ValidationSetupError):
            prepare_probe_patch_plan(self.service, self.tmp / "missing.json")

    def test_plan_creation_does_not_modify_source(self) -> None:
        before = FIXTURE.read_bytes()
        self.plan()
        self.assertEqual(FIXTURE.read_bytes(), before)


class TestApprovalSafety(_WorkflowCase):
    def test_unapproved_run_touches_nothing(self) -> None:
        summary = self.run_plan(self.plan(), approved=False)
        self.assertEqual(summary["status"], "approval_required")
        self.assertIsNone(summary["evidence_kind"])
        self.assertEqual(self.cst_calls(), [])

    def test_approval_hash_mismatch(self) -> None:
        summary = self.run_plan(self.plan(), approval_hash="f" * 64)
        self.assertEqual(summary["status"], "approval_hash_mismatch")
        self.assertEqual(self.cst_calls(), [])

    def test_approval_is_single_use(self) -> None:
        preview = self.plan()
        self.assertEqual(self.run_plan(preview)["status"], "completed")
        second = self.run_plan(preview)
        self.assertEqual(second["status"], "failed")
        self.assertEqual(second["stages"]["approval"]["status"], "failed")
        self.assertEqual(self.cst_calls().count("execute"), 1)

    def test_tampered_plan_is_rejected(self) -> None:
        preview = self.plan()
        path = self.out / ".prompt2cst-state" / "plans" / f"{preview['plan_id']}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["design_ir"]["parameters"]["feed_offset_mm"]["value"] = 5.0
        path.write_text(json.dumps(data), encoding="utf-8")
        summary = self.run_plan(preview)
        self.assertEqual(summary["status"], "plan_rejected")
        self.assertIn("hash", summary["stages"]["plan"]["error"])
        self.assertEqual(self.cst_calls(), [])

    def test_invalid_and_unknown_plan_ids(self) -> None:
        for plan_id in ("../escape", "a" * 32):
            with self.subTest(plan_id):
                summary = self.run_plan({"plan_id": plan_id, "approval_hash": "x"})
                self.assertEqual(summary["status"], "plan_rejected")
        self.assertEqual(self.cst_calls(), [])

    def test_stale_invalidated_plan_cannot_run(self) -> None:
        preview = self.plan()
        self.service.invalidate_plan(preview["plan_id"], "superseded")
        summary = self.run_plan(preview)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["stages"]["approval"]["status"], "failed")
        self.assertEqual(self.cst_calls(), [])

    def test_non_probe_patch_plan_is_rejected(self) -> None:
        ir = dipole_to_design_ir(calculate_center_fed_dipole(DipoleInputs()), "dipole")
        preview = self.service.preview_design_plan(ir)
        summary = self.run_plan(preview)
        self.assertEqual(summary["status"], "plan_rejected")
        self.assertIn("probe-fed", summary["stages"]["plan"]["error"])
        self.assertEqual(self.cst_calls(), [])


class TestSuccessfulRun(_WorkflowCase):
    def test_completed_run_uses_time_domain_and_sampled_definitions(self) -> None:
        summary = self.run_plan(self.plan())
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["evidence_kind"], "CST_SIMULATION")
        self.assertEqual(self.cst_calls(), ["execute", "solve", "extract"])
        self.assertEqual(self.fake.calls[1][1]["solver_type"], "time_domain")
        self.assertFalse(any("FDSolver.Start" in w for w in summary["warnings"]))
        report = (self.out / "validation_report.md").read_text(encoding="utf-8")
        self.assertIn("not an agreement verdict", report)
        self.assertIn("CST solver: time_domain", report)
        rows = {r["metric"]: r for r in summary["comparison"]}
        _, _, zs, freqs = _sweep()
        i_f0 = min(range(len(freqs)), key=lambda i: abs(freqs[i] - 2.45))
        self.assertAlmostEqual(rows["zin_at_f0_real_ohm"]["cst"], zs[i_f0].real, places=9)
        self.assertEqual(rows["vswr_at_resonance"]["openems"], 1.5707)
        self.assertEqual(rows["zin_at_resonance_real_ohm"]["openems"], 33.4765)
        for name in ("validation_summary.json", "validation_report.md", "cst_metrics.json",
                     "design_ir.json", "simulation_config.json"):
            self.assertTrue((self.out / name).is_file(), name)
        report = (self.out / "validation_report.md").read_text(encoding="utf-8")
        self.assertIn("CST_SIMULATION", report)
        self.assertIn("same sampled definitions", report)
        self.assertIn("were not tuned", report)
        self.assertEqual(CAND_005_OPENEMS_REFERENCE["f0_ghz"], 2.45)

    def test_magnitude_only_export_completes_without_impedance(self) -> None:
        ascii_pts, _, _, _ = _sweep()
        self.fake.extraction = {"status": "completed", "raw_extracted": {
            "ascii_s11_db": ascii_pts, "ascii_value_is_db": True, "ascii_value_label": "S1,1/abs,dB",
            "touchstone_s11": []}}
        summary = self.run_plan(self.plan())
        self.assertEqual(summary["status"], "completed")
        rows = {r["metric"]: r for r in summary["comparison"]}
        self.assertIsNone(rows["zin_at_f0_real_ohm"]["cst"])
        self.assertIn("magnitude-only", rows["zin_at_f0_real_ohm"]["note"])
        self.assertIsNotNone(rows["vswr_at_resonance"]["cst"])


class TestProvenance(_WorkflowCase):
    def test_summary_records_provenance_and_stable_design_key(self) -> None:
        from prompt2cst import __version__
        from prompt2cst.cst_validation import design_ir_sha256

        first = self.plan()
        second = self.plan()
        self.assertNotEqual(first["plan_id"], second["plan_id"])
        summary = self.run_plan(first)
        prov = summary["provenance"]
        self.assertEqual(prov["prompt2cst_version"], __version__)
        self.assertEqual(prov["plan_content_sha256"], first["approval_hash"])
        self.assertEqual(prov["design_ir_sha256"],
                         design_ir_sha256(self.service.get_design_ir(second["plan_id"])))
        written = json.loads((self.out / "validation_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(written["provenance"], prov)

    def test_design_key_changes_with_geometry(self) -> None:
        from prompt2cst.cst_validation import build_probe_patch_design, design_ir_sha256

        base = build_probe_patch_design(FIXTURE, CAND_005_CANONICAL_SHA256)
        wider = build_probe_patch_design(FIXTURE, CAND_005_CANONICAL_SHA256, sweep_stop_ghz=2.8)
        self.assertEqual(design_ir_sha256(base), design_ir_sha256(
            build_probe_patch_design(FIXTURE, CAND_005_CANONICAL_SHA256)))
        self.assertNotEqual(design_ir_sha256(base), design_ir_sha256(wider))


class TestFrequencyDomainOptIn(_WorkflowCase):
    def test_frequency_domain_plan_runs_with_unverified_warning(self) -> None:
        preview = prepare_probe_patch_plan(self.service, FIXTURE, CAND_005_CANONICAL_SHA256,
                                           solver_type="frequency_domain")
        summary = self.run_plan(preview)
        self.assertEqual(self.fake.calls[1][1]["solver_type"], "frequency_domain")
        self.assertTrue(any("FDSolver.Start" in w for w in summary["warnings"]))

    def test_solver_choice_changes_the_approval_hash(self) -> None:
        td = self.plan()
        fd = prepare_probe_patch_plan(self.service, FIXTURE, CAND_005_CANONICAL_SHA256,
                                      solver_type="frequency_domain")
        self.assertNotEqual(td["approval_hash"], fd["approval_hash"])
        # An approval for one solver cannot execute the other plan.
        summary = self.run_plan(fd, approval_hash=td["approval_hash"])
        self.assertEqual(summary["status"], "approval_hash_mismatch")
        self.assertEqual(self.cst_calls(), [])


class TestPartialFailures(_WorkflowCase):
    def _assert_failed_without_metrics(self, summary: dict, stage: str) -> None:
        self.assertEqual(summary["status"], "failed")
        self.assertIsNone(summary["evidence_kind"])
        self.assertEqual(summary["stages"][stage]["status"], "failed")
        self.assertNotIn("comparison", summary)
        self.assertFalse((self.out / "cst_metrics.json").exists())
        report = (self.out / "validation_report.md").read_text(encoding="utf-8")
        self.assertIn("No valid CST metrics", report)

    def test_solver_api_failure(self) -> None:
        self.fake.solver_error = RuntimeError("FDSolver: licence checkout failed")
        summary = self.run_plan(self.plan())
        self._assert_failed_without_metrics(summary, "solver")
        self.assertIn("licence checkout failed", summary["stages"]["solver"]["error"])
        self.assertNotIn("extract", self.cst_calls())

    def test_solver_not_completed(self) -> None:
        self.fake.solver_result = {"status": "mock", "solver_type": "frequency_domain"}
        self._assert_failed_without_metrics(self.run_plan(self.plan()), "solver")

    def test_extraction_error(self) -> None:
        self.fake.extraction = {"status": "error", "error": "SelectTreeItem failed", "raw_extracted": {}}
        summary = self.run_plan(self.plan())
        self._assert_failed_without_metrics(summary, "extraction")
        self.assertIn("SelectTreeItem", summary["stages"]["extraction"]["error"])

    def test_missing_or_stale_exports(self) -> None:
        self.fake.extraction = {"status": "completed", "raw_extracted": {
            "ascii_s11_db": [], "touchstone_s11": [], "stale_exports_ignored": ["old.txt"]}}
        summary = self.run_plan(self.plan())
        self._assert_failed_without_metrics(summary, "extraction")
        self.assertEqual(summary["stages"]["extraction"]["stale_exports_ignored"], ["old.txt"])

    def test_non_db_ascii_export(self) -> None:
        ascii_pts, _, _, _ = _sweep()
        self.fake.extraction = {"status": "completed", "raw_extracted": {
            "ascii_s11_db": ascii_pts, "ascii_value_is_db": False, "ascii_value_label": "S1,1/abs"}}
        summary = self.run_plan(self.plan())
        self._assert_failed_without_metrics(summary, "extraction")
        self.assertIn("not labelled as dB", summary["stages"]["extraction"]["error"])

    def test_invalid_samples(self) -> None:
        ascii_pts, _, _, _ = _sweep()
        ascii_pts[5]["value"] = float("nan")
        self.fake.extraction = {"status": "completed", "raw_extracted": {
            "ascii_s11_db": ascii_pts, "ascii_value_is_db": True, "ascii_value_label": "S1,1/abs,dB"}}
        summary = self.run_plan(self.plan())
        self._assert_failed_without_metrics(summary, "metrics")

    def test_project_creation_failure_is_recorded_not_stuck(self) -> None:
        self.fake.execute_error = FileExistsError("cst_validation_cand_005.cst already exists")
        preview = self.plan()
        summary = self.run_plan(preview)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["stages"]["project_creation"]["status"], "failed")
        self.assertNotIn("solve", self.cst_calls())
        executions = list((self.out / ".prompt2cst-state" / "executions").glob("*.json"))
        self.assertEqual(len(executions), 1)
        record = json.loads(executions[0].read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "FAILED")
        self.assertEqual(record["failed_operation"]["cause_type"], "FileExistsError")
        self.assertEqual(record["failed_operation"]["operation_id"], "project_initialization")
        workflow = self.service.workflows.load(self.service._load_plan(preview["plan_id"]).workflow_id)
        self.assertEqual(workflow.state, WorkflowState.FAILED)

    def test_failure_after_partial_write_is_not_labelled_initialization(self) -> None:
        fake = self.fake

        def partial(compiled, project_name, overwrite=False, on_completed=None, is_cancelled=None):
            for op in compiled.operations[:2]:
                on_completed({"index": op.index, "operation_id": op.operation_id, "label": op.label})
            raise OSError("history persistence lost")

        fake.execute_compiled_design = partial
        preview = self.plan()
        summary = self.run_plan(preview)
        self.assertEqual(summary["status"], "failed")
        (path,) = (self.out / ".prompt2cst-state" / "executions").glob("*.json")
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "FAILED")
        self.assertEqual(len(record["completed_operations"]), 2)
        self.assertEqual(record["failed_operation"]["operation_id"], "after_completed_operations")
        self.assertEqual(record["failed_operation"]["index"], 2)

    def test_operation_failure_returned_by_plan_service(self) -> None:
        from prompt2cst.cst_bridge import CSTExecutionError

        self.fake.execute_error = CSTExecutionError(
            operation_index=7, operation_id="probe_feed", label="Prompt2CST: Port Probe_Feed",
            completed_operations=[], cause=RuntimeError("port rejected"))
        summary = self.run_plan(self.plan())
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["stages"]["project_creation"]["status"], "failed")
        self.assertEqual(summary["stages"]["project_creation"]["failed_operation"]["operation_id"], "probe_feed")


class TestOutputPathProtection(_WorkflowCase):
    def _frozen(self) -> Path:
        cand = self.tmp / "agent_patch_openems" / "candidates" / "cand_005"
        cand.mkdir(parents=True)
        (cand / "openems_plan.json").write_text("{}", encoding="utf-8")
        (cand / "results.json").write_text("{}", encoding="utf-8")
        (self.tmp / "agent_patch_openems" / "agent_checkpoint.json").write_text("{}", encoding="utf-8")
        return cand

    def test_overlap_with_protected_paths_rejected(self) -> None:
        cand = self._frozen()
        for target in (cand, cand / "cst", cand.parent, self.tmp / "agent_patch_openems" / "cst"):
            with self.subTest(str(target)):
                with self.assertRaises(ValidationSetupError):
                    ensure_safe_output_dir(target, [cand / "openems_plan.json"])
        self.assertEqual(ensure_safe_output_dir(self.out, [cand / "openems_plan.json"]), self.out.resolve())

    def test_marker_ancestors_rejected_without_explicit_list(self) -> None:
        self._frozen()
        with self.assertRaisesRegex(ValidationSetupError, "agent_checkpoint.json"):
            ensure_safe_output_dir(self.tmp / "agent_patch_openems" / "new_dir")

    def test_run_refuses_unsafe_output_and_writes_nothing(self) -> None:
        cand = self._frozen()
        before = {p.name: p.read_bytes() for p in cand.iterdir()}
        summary = self.run_plan(self.plan(), output_dir=cand / "cst")
        self.assertEqual(summary["status"], "unsafe_output_dir")
        self.assertFalse((cand / "cst").exists())
        self.assertEqual({p.name: p.read_bytes() for p in cand.iterdir()}, before)
        self.assertEqual(self.cst_calls(), [])

    def test_default_protected_baseline_is_the_cand_005_workspace(self) -> None:
        from prompt2cst.cst_validation import DEFAULT_PROTECTED_PATHS

        self.assertTrue(any(p.name == "agent_patch_openems" for p in DEFAULT_PROTECTED_PATHS))
        with self.assertRaises(ValidationSetupError):
            ensure_safe_output_dir(DEFAULT_PROTECTED_PATHS[0] / "cst_validation")


class TestSolverSelection(unittest.TestCase):
    def _run(self, solver_type: str, *, fd_error: Exception | None = None):
        app = MagicMock()
        project = app.Active3D.return_value
        if fd_error:
            project.FDSolver.return_value.Start.side_effect = fd_error
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.cst"
            path.write_bytes(b"x")
            ctx = MagicMock()
            ctx.__enter__.return_value = app
            with patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv)), \
                    patch.object(CSTBridge, "_application", return_value=ctx):
                result = CSTBridge(output_dir=tmp).run_solver(path, solver_type=solver_type)
        return project, result

    def test_frequency_domain_uses_fdsolver_and_is_unverified(self) -> None:
        project, result = self._run("frequency_domain")
        project.FDSolver.return_value.Start.assert_called_once_with()
        project.Solver.assert_not_called()
        self.assertEqual(result["solver_api"], "FDSolver.Start")
        self.assertFalse(result["solver_api_live_verified"])

    def test_time_domain_behaviour_preserved(self) -> None:
        project, result = self._run("time_domain")
        project.Solver.return_value.Start.assert_called_once_with()
        project.Save.assert_called_once_with()
        project.FDSolver.assert_not_called()
        self.assertTrue(result["solver_api_live_verified"])

    def test_frequency_domain_failure_has_no_time_domain_fallback(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "FD failed"):
            self._run("frequency_domain", fd_error=RuntimeError("FD failed"))

    def test_fd_failure_does_not_call_transient_solver(self) -> None:
        app = MagicMock()
        project = app.Active3D.return_value
        project.FDSolver.return_value.Start.side_effect = RuntimeError("FD failed")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.cst"
            path.write_bytes(b"x")
            ctx = MagicMock()
            ctx.__enter__.return_value = app
            with patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv)), \
                    patch.object(CSTBridge, "_application", return_value=ctx):
                with self.assertRaises(RuntimeError):
                    CSTBridge(output_dir=tmp).run_solver(path, solver_type="frequency_domain")
        project.Solver.assert_not_called()
        project.Save.assert_not_called()

    def test_unknown_solver_type_rejected(self) -> None:
        with self.assertRaises(ValueError):
            CSTBridge().run_solver("missing.cst", solver_type="eigenmode")

    def test_every_designir_solver_type_has_an_api_and_matching_compiler_selection(self) -> None:
        literal = SolverConfiguration.model_fields["type"].annotation
        self.assertEqual(set(get_args(literal)), set(SOLVER_APIS))
        expected = {"time_domain": "HF Time Domain", "frequency_domain": "HF Frequency Domain"}
        design = build_probe_patch_design(FIXTURE)
        for solver_type, cst_name in expected.items():
            design.solver = SolverConfiguration(type=solver_type, frequency_min=2.2, frequency_max=2.7)
            history = compile_design(design).normalized_history
            self.assertIn(f'ChangeSolverType "{cst_name}"', history)
            self.assertNotIn("Solver.Start", history)


class TestCli(unittest.TestCase):
    def test_cli_plan_writes_only_plan_state(self) -> None:
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "cst_validation_cand_005"
            with patch("prompt2cst.cli.CSTBridge") as bridge_cls, patch("builtins.print"):
                code = main(["cst-probe-patch-plan", "--openems-plan", str(FIXTURE), "--output-dir", str(out)])
            self.assertEqual(code, 0)
            bridge_cls.assert_not_called()
            self.assertEqual(sorted(p.name for p in out.iterdir()), [".prompt2cst-state"])
            self.assertFalse(list(out.rglob("*.cst")))

    def test_cli_plan_rejects_protected_output(self) -> None:
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "x"
            with patch("sys.stderr"), patch("builtins.print"):
                code = main(["cst-probe-patch-plan", "--openems-plan", str(FIXTURE),
                             "--output-dir", str(FIXTURE.parent / "cst")])
            self.assertEqual(code, 1)
            self.assertFalse((FIXTURE.parent / "cst").exists())
            self.assertFalse(out.exists())

    def test_cli_preflight_rejects_protected_output(self) -> None:
        with TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "openems_run"
            evidence.mkdir()
            (evidence / "results.json").write_text("{}", encoding="utf-8")
            with patch("prompt2cst.cli.CSTBridge") as bridge_cls, patch("sys.stderr"), patch("builtins.print"):
                code = main(["cst-preflight", "--output-dir", str(evidence / "preflight")])
            self.assertEqual(code, 1)
            bridge_cls.assert_not_called()
            self.assertFalse((evidence / "preflight").exists())

    def test_cli_plan_solver_option(self) -> None:
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "cst_validation_cand_005"
            with patch("prompt2cst.cli.CSTBridge"), patch("builtins.print"):
                code = main(["cst-probe-patch-plan", "--openems-plan", str(FIXTURE), "--output-dir", str(out),
                             "--solver", "frequency_domain"])
            self.assertEqual(code, 0)
            (plan_file,) = (out / ".prompt2cst-state" / "plans").glob("*.json")
            stored = json.loads(plan_file.read_text(encoding="utf-8"))
            self.assertEqual(stored["design_ir"]["solver"]["type"], "frequency_domain")
            with patch("sys.stderr"), self.assertRaises(SystemExit):
                main(["cst-probe-patch-plan", "--openems-plan", str(FIXTURE), "--output-dir", str(out),
                      "--solver", "eigenmode"])

    def test_cli_run_without_approve_does_not_execute(self) -> None:
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "v"
            with patch("prompt2cst.cli.CSTBridge") as bridge_cls, patch("builtins.print"):
                code = main(["cst-probe-patch-run", "--plan-id", "abc", "--approval-hash", "x",
                             "--output-dir", str(out)])
            self.assertEqual(code, 1)
            bridge_cls.return_value.run_solver.assert_not_called()
            bridge_cls.return_value.execute_compiled_design.assert_not_called()
            self.assertEqual(json.loads((out / "validation_summary.json").read_text())["status"],
                             "approval_required")


class TestPreflight(unittest.TestCase):
    def test_unregistered_com_stops_with_exact_error(self) -> None:
        bridge = MagicMock()
        bridge.status.return_value = {"registered": False, "connected": False, "progid": "CSTStudio.Application.2026"}
        report = run_cst_preflight(bridge, solver_test=True)
        self.assertEqual(report["status"], "failed")
        self.assertIn("not registered", report["steps"]["com_connection"]["error"])
        bridge.build_test_brick.assert_not_called()
        self.assertEqual(report["licence_checkout"], "unverified")

    def test_status_exception_is_recorded(self) -> None:
        bridge = MagicMock()
        bridge.status.side_effect = OSError("winreg unavailable")
        report = run_cst_preflight(bridge)
        self.assertEqual(report["status"], "failed")
        self.assertIn("winreg unavailable", report["steps"]["com_connection"]["error"])

    def test_connected_create_save_without_solver(self) -> None:
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "preflight.cst"
            project.write_bytes(b"x")
            bridge = MagicMock()
            bridge.status.return_value = {"registered": True, "connected": True}
            bridge.build_test_brick.return_value = {"status": "created", "project_path": str(project)}
            report = run_cst_preflight(bridge, tag="t")
            self.assertEqual(report["status"], "completed_without_solver_test")
            self.assertEqual(report["steps"]["project_create_save"]["status"], "completed")
            bridge.run_solver.assert_not_called()

    def test_solver_test_uses_proven_transient_path(self) -> None:
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "p.cst"
            project.write_bytes(b"x")
            bridge = MagicMock()
            bridge.status.return_value = {"registered": True, "connected": True}
            bridge.build_test_brick.return_value = {"project_path": str(project)}
            bridge.build_center_fed_dipole.return_value = {"project_path": str(project)}
            bridge.run_solver.return_value = {"status": "completed"}
            ascii_pts, _, _, _ = _sweep(n=11)
            bridge.extract_results.return_value = {"status": "completed", "raw_extracted": {"ascii_s11_db": ascii_pts}}
            report = run_cst_preflight(bridge, solver_test=True, tag="t")
            self.assertEqual(report["status"], "completed")
            bridge.run_solver.assert_called_once_with(str(project), solver_type="time_domain")
            self.assertIn("solver licence", report["licence_checkout"])



    def test_learning_edition_unregistered_explains_per_user_registration(self) -> None:
        bridge = MagicMock()
        bridge.status.return_value = {
            "registered": False, "connected": False, "progid": "CSTStudio.Application.2026",
            "edition": "learning_edition",
            "installed_products": [{"display_name": "CST Studio Suite 2026 Learning Edition"}],
        }
        report = run_cst_preflight(bridge, solver_test=True)
        self.assertEqual(report["status"], "com_not_registered")
        self.assertEqual(report["cst_edition"], "learning_edition")
        error = report["steps"]["com_connection"]["error"]
        self.assertIn("-regserverperuser", error)
        self.assertIn("non-elevated", error)
        self.assertNotIn("does not provide COM automation", error)
        self.assertTrue(any("history" in item for item in report["edition_limitations"]))
        bridge.build_test_brick.assert_not_called()
        bridge.run_solver.assert_not_called()
        self.assertEqual(report["licence_checkout"], "unverified")

    def test_full_edition_unregistered_keeps_generic_error(self) -> None:
        bridge = MagicMock()
        bridge.status.return_value = {"registered": False, "connected": False,
                                      "progid": "CSTStudio.Application.2026", "edition": "full_edition"}
        report = run_cst_preflight(bridge)
        self.assertEqual(report["status"], "failed")
        self.assertIn("not registered", report["steps"]["com_connection"]["error"])
        self.assertNotIn("edition_limitations", report)

    def test_learning_edition_with_registration_warns_and_continues(self) -> None:
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "p.cst"
            project.write_bytes(b"x")
            bridge = MagicMock()
            bridge.status.return_value = {"registered": True, "connected": True, "edition": "mixed"}
            bridge.build_test_brick.return_value = {"project_path": str(project)}
            report = run_cst_preflight(bridge, tag="t")
        self.assertEqual(report["status"], "completed_without_solver_test")
        self.assertTrue(report["warnings"])
        self.assertIn("edition_limitations", report)


class _FakeKey:
    def __init__(self, node: dict) -> None:
        self.node = node

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


class _ReadOnlyWinreg:
    """A winreg stand-in with read methods only: any write attempt raises AttributeError."""

    HKEY_LOCAL_MACHINE = "HKLM"
    HKEY_CURRENT_USER = "HKCU"
    HKEY_CLASSES_ROOT = "HKCR"
    KEY_READ = 0x20019

    def __init__(self, tree: dict) -> None:
        self.tree = tree
        self.access: list[int] = []

    def OpenKey(self, key, sub_key, reserved=0, access=KEY_READ):
        self.access.append(access)
        node = self.tree.get(key) if isinstance(key, str) else key.node
        for part in sub_key.split("\\"):
            if not isinstance(node, dict) or part not in node:
                raise FileNotFoundError(sub_key)
            node = node[part]
        return _FakeKey(node)

    def EnumKey(self, key, index):
        children = [k for k, v in key.node.items() if isinstance(v, dict)]
        if index >= len(children):
            raise OSError("no more items")
        return children[index]

    def QueryValueEx(self, key, name):
        if name not in key.node or isinstance(key.node[name], dict):
            raise FileNotFoundError(name)
        return key.node[name], 1


def _uninstall_tree(*entries: dict) -> dict:
    apps = {f"app{i}": entry for i, entry in enumerate(entries)}
    return {"HKLM": {"SOFTWARE": {"Microsoft": {"Windows": {"CurrentVersion": {"Uninstall": apps}}}}}}


class TestEditionDetection(unittest.TestCase):
    def _detect(self, fake):
        with patch.dict("sys.modules", {"winreg": fake}), \
                patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv)):
            return cst_bridge.detect_installed_cst_products()

    def test_classification(self) -> None:
        classify = cst_bridge.classify_cst_edition
        le = {"display_name": "CST Studio Suite 2026 Learning Edition"}
        se = {"display_name": "CST STUDIO SUITE 2019 Student Edition"}
        full = {"display_name": "CST Studio Suite 2026"}
        self.assertEqual(classify([]), "not_installed")
        self.assertEqual(classify([le]), "learning_edition")
        self.assertEqual(classify([se]), "learning_edition")
        self.assertEqual(classify([full]), "full_edition")
        self.assertEqual(classify([le, full]), "mixed")

    def test_detects_learning_edition_read_only(self) -> None:
        fake = _ReadOnlyWinreg(_uninstall_tree(
            {"DisplayName": "CST Studio Suite 2026 Learning Edition", "DisplayVersion": "1.0.0",
             "InstallLocation": "C:\\Program Files\\CST Studio Suite 2026\\"},
            {"DisplayName": "Some Other App"},
            {"NoDisplayName": "x"},
        ))
        products = self._detect(fake)
        self.assertEqual(products, [{"display_name": "CST Studio Suite 2026 Learning Edition",
                                     "version": "1.0.0",
                                     "install_location": "C:\\Program Files\\CST Studio Suite 2026\\"}])
        self.assertEqual(cst_bridge.classify_cst_edition(products), "learning_edition")
        self.assertTrue(fake.access)
        self.assertEqual(set(fake.access), {_ReadOnlyWinreg.KEY_READ})

    def test_missing_optional_values_and_roots(self) -> None:
        fake = _ReadOnlyWinreg(_uninstall_tree({"DisplayName": "CST Studio Suite 2026"}))
        self.assertEqual(self._detect(fake), [{"display_name": "CST Studio Suite 2026",
                                               "version": "", "install_location": ""}])
        self.assertEqual(self._detect(_ReadOnlyWinreg({})), [])

    def test_non_windows_returns_empty(self) -> None:
        with patch.object(cst_bridge, "os", SimpleNamespace(name="posix", getenv=os.getenv)):
            self.assertEqual(cst_bridge.detect_installed_cst_products(), [])

    def test_status_reports_edition_and_survives_detection_errors(self) -> None:
        tree = _uninstall_tree({"DisplayName": "CST Studio Suite 2026 Learning Edition"})
        tree["HKCR"] = {}
        fake = _ReadOnlyWinreg(tree)
        with patch.dict("sys.modules", {"winreg": fake}), \
                patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv)):
            status = CSTBridge(output_dir="x").status(test_connection=True)
            self.assertFalse(status["registered"])
            self.assertEqual(status["edition"], "learning_edition")
            with patch.object(cst_bridge, "detect_installed_cst_products", side_effect=PermissionError("denied")):
                status = CSTBridge(output_dir="x").status()
        self.assertEqual(status["edition"], "unknown")
        self.assertIn("denied", status["edition_detection_error"])



class TestProgIdResolution(unittest.TestCase):
    LE_PROGID = "CST DESIGN ENVIRONMENT_AMD64.Application.2026"

    def _resolve(self, hkcr: dict):
        fake = _ReadOnlyWinreg({"HKCR": hkcr})
        with patch.dict("sys.modules", {"winreg": fake}), \
                patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv)):
            result = cst_bridge.resolve_cst_progid()
        self.assertTrue(set(fake.access) <= {_ReadOnlyWinreg.KEY_READ})
        return result

    def test_commercial_progid_wins(self) -> None:
        hkcr = {"CSTStudio.Application.2026": {"CLSID": {"": "{other}"}},
                self.LE_PROGID: {"CLSID": {"": cst_bridge.CST_APPLICATION_CLSID}}}
        self.assertEqual(self._resolve(hkcr), ("CSTStudio.Application.2026", "default"))

    def test_learning_edition_registration_is_used_when_clsid_matches(self) -> None:
        hkcr = {self.LE_PROGID: {"CLSID": {"": cst_bridge.CST_APPLICATION_CLSID.lower()}}}
        self.assertEqual(self._resolve(hkcr), (self.LE_PROGID, "registered_fallback"))

    def test_fallback_with_wrong_clsid_is_ignored(self) -> None:
        hkcr = {self.LE_PROGID: {"CLSID": {"": "{00000000-0000-0000-0000-000000000000}"}}}
        self.assertEqual(self._resolve(hkcr), ("CSTStudio.Application.2026", "default"))

    def test_nothing_registered_keeps_default(self) -> None:
        self.assertEqual(self._resolve({}), ("CSTStudio.Application.2026", "default"))

    def test_explicit_settings_take_precedence(self) -> None:
        with patch.object(cst_bridge, "resolve_cst_progid", side_effect=AssertionError("not called")):
            bridge = CSTBridge(progid="X.Application", output_dir="o")
            self.assertEqual((bridge.progid, bridge.progid_source), ("X.Application", "argument"))
            with patch.dict(os.environ, {"PROMPT2CST_CST_PROGID": "Y.Application"}):
                bridge = CSTBridge(output_dir="o")
            self.assertEqual((bridge.progid, bridge.progid_source), ("Y.Application", "environment"))

    def test_bridge_uses_resolved_progid_and_survives_errors(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PROMPT2CST_CST_PROGID"}
        with patch.dict(os.environ, env, clear=True):
            with patch.object(cst_bridge, "resolve_cst_progid",
                              return_value=(self.LE_PROGID, "registered_fallback")):
                bridge = CSTBridge(output_dir="o")
            self.assertEqual((bridge.progid, bridge.progid_source), (self.LE_PROGID, "registered_fallback"))
            with patch.object(cst_bridge, "resolve_cst_progid", side_effect=OSError("registry unavailable")):
                bridge = CSTBridge(output_dir="o")
            self.assertEqual((bridge.progid, bridge.progid_source), ("CSTStudio.Application.2026", "default"))



class TestResolutionDiagnostics(unittest.TestCase):
    LE_PROGID = "CST DESIGN ENVIRONMENT_AMD64.Application.2026"
    CLSID = cst_bridge.CST_APPLICATION_CLSID

    def _fake(self, hkcr: dict, hkcu_classes: dict | None = None):
        tree = {"HKCR": hkcr}
        if hkcu_classes is not None:
            tree["HKCU"] = {"Software": {"Classes": hkcu_classes}}
        return _ReadOnlyWinreg(tree)

    def _in_registry(self, fake):
        return patch.dict("sys.modules", {"winreg": fake}), \
            patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv))

    def test_trace_explains_default_result(self) -> None:
        fake = self._fake({self.LE_PROGID: {"CLSID": {"": "{wrong}"}}})
        trace: list = []
        mods, osp = self._in_registry(fake)
        with mods, osp:
            self.assertEqual(cst_bridge.resolve_cst_progid(trace=trace)[1], "default")
        self.assertEqual([t["outcome"] for t in trace], ["not_visible", "clsid_mismatch"])
        self.assertEqual(trace[1]["clsid"], "{wrong}")

    def test_trace_records_selected_fallback(self) -> None:
        fake = self._fake({self.LE_PROGID: {"CLSID": {"": self.CLSID}}})
        trace: list = []
        mods, osp = self._in_registry(fake)
        with mods, osp:
            cst_bridge.resolve_cst_progid(trace=trace)
        self.assertEqual(trace[-1], {"progid": self.LE_PROGID, "outcome": "selected", "clsid": self.CLSID})

    def test_bridge_records_swallowed_resolution_error(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PROMPT2CST_CST_PROGID"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(cst_bridge, "resolve_cst_progid", side_effect=OSError("registry unavailable")):
            bridge = CSTBridge(output_dir="o")
        self.assertEqual(bridge.progid_source, "default")
        self.assertEqual(bridge.progid_resolution[-1]["outcome"], "resolution_error")
        self.assertIn("registry unavailable", bridge.progid_resolution[-1]["detail"])

    def test_per_user_registration_read_from_hkcu_directly(self) -> None:
        fake = self._fake({}, {self.LE_PROGID: {"CLSID": {"": self.CLSID}}})
        mods, osp = self._in_registry(fake)
        with mods, osp:
            self.assertEqual(cst_bridge.per_user_cst_registration(), self.LE_PROGID)
        self.assertEqual(set(fake.access), {_ReadOnlyWinreg.KEY_READ})
        fake = self._fake({}, {self.LE_PROGID: {"CLSID": {"": "{other}"}}})
        mods, osp = self._in_registry(fake)
        with mods, osp:
            self.assertIsNone(cst_bridge.per_user_cst_registration())

    def _status(self, fake, elevated):
        env = {k: v for k, v in os.environ.items() if k != "PROMPT2CST_CST_PROGID"}
        mods, osp = self._in_registry(fake)
        with patch.dict(os.environ, env, clear=True), mods, osp, \
                patch.object(cst_bridge, "is_process_elevated", return_value=elevated), \
                patch.object(cst_bridge, "detect_installed_cst_products", return_value=[]):
            bridge = CSTBridge(output_dir="o")
            bridge._application = MagicMock(side_effect=AssertionError("must not connect"))
            return bridge.status(test_connection=True)

    def test_elevated_process_hiding_per_user_registration_is_explained(self) -> None:
        # Elevated view: HKCR lacks the per-user class, HKCU still holds it.
        fake = self._fake({}, {self.LE_PROGID: {"CLSID": {"": self.CLSID}}})
        status = self._status(fake, elevated=True)
        self.assertFalse(status["registered"])
        self.assertTrue(status["process_elevated"])
        self.assertTrue(status["elevated_hides_per_user_registration"])
        self.assertIn("non-elevated terminal", status["error"])
        self.assertEqual(status["per_user_registration"], self.LE_PROGID)
        self.assertTrue(status["progid_resolution"])
        report = run_cst_preflight(SimpleNamespace(status=lambda test_connection: status))
        self.assertEqual(report["status"], "blocked_elevated_process")
        self.assertIn("non-elevated terminal", report["steps"]["com_connection"]["error"])

    def test_not_elevated_unregistered_has_no_elevation_error(self) -> None:
        status = self._status(self._fake({}, {}), elevated=False)
        self.assertFalse(status["registered"])
        self.assertNotIn("elevated_hides_per_user_registration", status)
        self.assertNotIn("error", status)

    def test_elevation_check_runs_on_this_platform(self) -> None:
        if os.name == "nt":
            self.assertIsInstance(cst_bridge.is_process_elevated(), bool)
        with patch.object(cst_bridge, "os", SimpleNamespace(name="posix", getenv=os.getenv)):
            self.assertIsNone(cst_bridge.is_process_elevated())
            self.assertIsNone(cst_bridge.per_user_cst_registration())


class TestCliProgIdOption(unittest.TestCase):
    def test_preflight_and_run_pass_pinned_progid(self) -> None:
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "pf"
            with patch("prompt2cst.cli.CSTBridge") as bridge_cls, \
                    patch("prompt2cst.cli.run_cst_preflight", return_value={"status": "failed"}), \
                    patch("builtins.print"):
                main(["cst-preflight", "--output-dir", str(out), "--progid", "X.Application"])
            self.assertEqual(bridge_cls.call_args.kwargs["progid"], "X.Application")
            with patch("prompt2cst.cli.CSTBridge") as bridge_cls, patch("builtins.print"):
                main(["cst-probe-patch-run", "--plan-id", "a", "--approval-hash", "b",
                      "--output-dir", str(Path(tmp) / "run"), "--progid", "Y.Application"])
            self.assertEqual(bridge_cls.call_args.kwargs["progid"], "Y.Application")

    def test_progid_defaults_to_resolution(self) -> None:
        with TemporaryDirectory() as tmp:
            with patch("prompt2cst.cli.CSTBridge") as bridge_cls, \
                    patch("prompt2cst.cli.run_cst_preflight", return_value={"status": "failed"}), \
                    patch("builtins.print"):
                main(["cst-preflight", "--output-dir", str(Path(tmp) / "pf")])
            self.assertIsNone(bridge_cls.call_args.kwargs["progid"])


if __name__ == "__main__":
    unittest.main()
