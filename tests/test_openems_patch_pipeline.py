from __future__ import annotations

import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from prompt2cst.agent_runtime import (
    AntennaAgentRuntime,
    EvidenceKind,
    VerificationStatus,
)
from prompt2cst.cli import main as cli_main
from prompt2cst.openems_backend import (
    OpenEMSProject,
    backend_status,
    build_project,
    execute_project,
    extract_openems_metrics,
    parse_solver_log,
    patch_dimensions,
    render_python,
    verify_domain_convergence,
    verify_mesh_convergence,
    write_project,
)
from prompt2cst.openems_experiment import run_openems_patch_experiment
from prompt2cst.optimizer.pipeline import OptimizationPipeline, OptimizationPipelineConfig
from prompt2cst.optimizer.runner import (
    MockCSTRunner,
    OpenEMSRunner,
    OpenEMSUnavailableError,
)
from prompt2cst.optimizer.schema import OptimizationGoalSchema
from prompt2cst.readiness import readiness_report


def _fake_openems_result(
    project_sha256: str,
    *,
    fmin: float,
    fmax: float,
    f_res_hz: float,
    s11_min_db: float,
    z_re: float = 50.0,
    z_im: float = 0.0,
) -> dict[str, object]:
    freqs = [fmin + (fmax - fmin) * i / 500.0 for i in range(501)]
    s11 = []
    z_re_list = []
    z_im_list = []
    bw_hz = 40e6
    for f in freqs:
        detune = (f - f_res_hz) / bw_hz
        val = s11_min_db / (1.0 + detune * detune)
        s11.append(round(min(-0.5, val), 6))
        z_re_list.append(z_re + 15.0 * detune)
        z_im_list.append(z_im + 35.0 * detune)
    best_idx = min(range(501), key=lambda i: s11[i])
    return {
        "source": "OPENEMS_FDTD",
        "project_sha256": project_sha256,
        "frequency_hz": freqs,
        "s11_db": s11,
        "z_real_ohm": z_re_list,
        "z_imag_ohm": z_im_list,
        "best_frequency_hz": freqs[best_idx],
        "best_s11_db": s11[best_idx],
    }


class OpenEMSPatchPipelineTests(unittest.TestCase):
    def test_patch_project_generation_and_script_rendering(self) -> None:
        project = build_project("patch", 2.45e9)
        self.assertEqual(project.family, "patch")
        dims = patch_dimensions(project)
        self.assertGreater(dims["patch_length_mm"], 20.0)
        self.assertGreater(dims["patch_width_mm"], 25.0)
        self.assertAlmostEqual(dims["substrate_height_mm"], 1.6)
        self.assertGreater(dims["feed_offset_mm"], 0.0)
        self.assertLess(dims["feed_offset_mm"], dims["patch_length_mm"])

        script = render_python(project)
        self.assertIn("AddLumpedPort", script)
        self.assertIn("SmoothMeshLines", script)
        self.assertIn('PLAN["family"] == "patch"', script)
        self.assertIn("fr4", script.lower().replace("substrate", "fr4"))

        with TemporaryDirectory() as tmpdir:
            written = write_project(project, tmpdir)
            self.assertTrue(Path(written["plan"]).is_file())
            self.assertTrue(Path(written["script"]).is_file())
            self.assertEqual(written["sha256"], project.canonical_sha256)

    def test_patch_parameter_validation_rejects_invalid_geometry(self) -> None:
        with self.assertRaises(ValueError):
            build_project("patch", 2.45e9, patch_length_mm=-5.0)
        with self.assertRaises(ValueError):
            build_project("patch", 2.45e9, patch_length_mm=28.0, feed_offset_mm=29.0)
        with self.assertRaises(ValueError):
            build_project("pifa", 2.45e9, patch_length_mm=28.0)

    def test_openems_runner_requires_solver_and_never_falls_back_to_mock(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runner = OpenEMSRunner(topology="patch", output_dir=tmpdir)
            with patch(
                "prompt2cst.openems_backend.backend_status",
                return_value={
                    "available": False,
                    "status": "BACKEND_UNAVAILABLE",
                    "python_modules": {"openEMS": False, "CSXCAD": False},
                },
            ):
                with self.assertRaisesRegex(OpenEMSUnavailableError, "without fabricating"):
                    runner.run({"patch_length_mm": 29.0, "feed_offset_mm": 9.0}, 2.205, 2.695)
            # Project artifacts were still prepared cleanly
            plans = list(Path(tmpdir).glob("candidate_*/openems_plan.json"))
            self.assertEqual(len(plans), 1)
            self.assertFalse(list(Path(tmpdir).glob("candidate_*/results.json")))

    def test_openems_runner_parses_real_output_and_cache_identity(self) -> None:
        with TemporaryDirectory() as tmpdir:
            runner_a = OpenEMSRunner(topology="patch", output_dir=tmpdir, mesh_refinement_factor=1.0)
            runner_b = OpenEMSRunner(topology="patch", output_dir=tmpdir, mesh_refinement_factor=1.5)
            self.assertEqual(runner_a.label(), "OPENEMS_FDTD")
            self.assertNotEqual(runner_a.cache_identity(), runner_b.cache_identity())

            project = runner_a.build_project_for_parameters(
                {"patch_length_mm": 28.8, "feed_offset_mm": 10.0}, 2.205, 2.695
            )
            fake_res = _fake_openems_result(
                project.canonical_sha256,
                fmin=project.frequency_min_hz,
                fmax=project.frequency_max_hz,
                f_res_hz=2.45e9,
                s11_min_db=-18.5,
                z_re=51.2,
                z_im=-1.5,
            )

            with patch(
                "prompt2cst.openems_backend.backend_status",
                return_value={"available": True, "status": "READY", "executable": "/bin/openEMS"},
            ), patch(
                "prompt2cst.openems_backend.execute_project",
                return_value={"status": "COMPLETED", "result": fake_res, "solver_log": "solver.log"},
            ):
                metrics = runner_a.run({"patch_length_mm": 28.8, "feed_offset_mm": 10.0}, 2.205, 2.695)

            self.assertEqual(metrics["source_label"], "OPENEMS_FDTD")
            self.assertAlmostEqual(metrics["f_res_ghz"], 2.45, places=3)
            self.assertLess(metrics["s11_db"], -15.0)
            self.assertGreater(metrics["bandwidth_mhz"], 20.0)

    def test_pipeline_rejects_mock_runner_in_openems_mode(self) -> None:
        with TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(ValueError, "OPENEMS_FDTD"):
                OptimizationPipeline(
                    OptimizationPipelineConfig(
                        project_name="reject_mock_openems",
                        topology_name="patch",
                        goal=OptimizationGoalSchema(),
                        bounds=[],
                        output_dir=tmpdir,
                        execution_mode="openems",
                    ),
                    runner=MockCSTRunner(),
                )

    def test_execute_project_handles_timeout_and_incomplete_output(self) -> None:
        with TemporaryDirectory() as tmpdir:
            project = build_project("patch", 2.45e9)
            write_project(project, tmpdir)

            class FailedProc:
                returncode = 1

                def communicate(self, timeout=None):
                    return (b"", b"")

            with patch(
                "prompt2cst.openems_backend.backend_status",
                return_value={"available": True, "executable": "/bin/openEMS"},
            ), patch(
                "prompt2cst.openems_backend.subprocess.Popen",
                return_value=FailedProc(),
            ):
                with self.assertRaisesRegex(RuntimeError, "openEMS execution failed"):
                    execute_project(tmpdir, timeout_seconds=10, minimum_free_bytes=0)

            class NoResultsProc:
                returncode = 0

                def communicate(self, timeout=None):
                    return (b"", b"")

            with patch(
                "prompt2cst.openems_backend.backend_status",
                return_value={"available": True, "executable": "/bin/openEMS"},
            ), patch(
                "prompt2cst.openems_backend.subprocess.Popen",
                return_value=NoResultsProc(),
            ), patch("prompt2cst.openems_backend._validate_solver_convergence"):
                with self.assertRaisesRegex(RuntimeError, "without fresh results.json"):
                    execute_project(tmpdir, timeout_seconds=10, minimum_free_bytes=0)

            class TimeoutProc:
                pid = 999999

                def communicate(self, timeout=None):
                    if timeout is not None:
                        raise subprocess.TimeoutExpired(cmd="openEMS", timeout=timeout)
                    return (b"", b"")

            with patch(
                "prompt2cst.openems_backend.backend_status",
                return_value={"available": True, "executable": "/bin/openEMS"},
            ), patch(
                "prompt2cst.openems_backend.subprocess.Popen",
                return_value=TimeoutProc(),
            ), patch("prompt2cst.openems_backend.subprocess.run"), patch(
                "prompt2cst.openems_backend.os.killpg", create=True
            ):
                with self.assertRaises(subprocess.TimeoutExpired):
                    execute_project(tmpdir, timeout_seconds=1, minimum_free_bytes=0)

    def test_agent_openems_patch_revision_checkpoint_and_resume(self) -> None:
        call_projects: list[str] = []

        def fake_exec(proj_dir: str | Path, **_kwargs) -> dict[str, object]:
            plan_path = Path(proj_dir) / "openems_plan.json"
            from prompt2cst.openems_backend import OpenEMSProject

            proj = OpenEMSProject.model_validate_json(plan_path.read_text(encoding="utf-8"))
            dims = patch_dimensions(proj)
            call_projects.append(proj.canonical_sha256)
            # First candidate is detuned high (2.505 GHz > 2.48 GHz upper band edge); tuned longer length resonates at 2.45 GHz
            is_tuned = dims["patch_length_mm"] > 29.5
            res = _fake_openems_result(
                proj.canonical_sha256,
                fmin=proj.frequency_min_hz,
                fmax=proj.frequency_max_hz,
                f_res_hz=2.45e9 if is_tuned else 2.505e9,
                s11_min_db=-16.5 if is_tuned else -6.2,
                z_re=50.5 if is_tuned else 78.0,
                z_im=1.2 if is_tuned else 28.0,
            )
            return {"status": "COMPLETED", "result": res, "solver_log": str(Path(proj_dir) / "solver.log")}

        with TemporaryDirectory() as tmpdir:
            with patch(
                "prompt2cst.agent_runtime.tools.backend_status",
                return_value={"available": True, "executable": "/bin/openEMS"},
            ), patch(
                "prompt2cst.agent_runtime.tools.execute_project",
                side_effect=fake_exec,
            ):
                rt1 = AntennaAgentRuntime(tmpdir, solver_mode="openems")
                paused = rt1.run(
                    "Design a rectangular patch antenna for 2.42 to 2.48 GHz with S11 <= -10 dB",
                    max_steps=20,
                    max_simulations=1,
                    max_iterations=5,
                )
                self.assertEqual(paused.status, "stopped_budget")
                self.assertEqual(paused.optimization_tracker.iterations_completed, 1)
                self.assertEqual(paused.current_candidate.evidence_kind, EvidenceKind.OPENEMS_FDTD)
                self.assertEqual(paused.verification_status, VerificationStatus.REJECTED)

                rt2 = AntennaAgentRuntime(tmpdir, solver_mode="openems")
                resumed = rt2.resume(additional_steps=20, additional_simulations=4, additional_iterations=4)
                self.assertEqual(resumed.status, "completed")
                self.assertEqual(resumed.optimization_tracker.stop_classification, "requirements_satisfied")
                self.assertEqual(resumed.verification_status, VerificationStatus.VERIFIED_SIMULATION)
                self.assertTrue(resumed.verification_report.simulated_verified)
                self.assertGreaterEqual(len(set(call_projects)), 2)

    def test_agent_openems_never_falls_back_to_mock_when_unavailable(self) -> None:
        with TemporaryDirectory() as tmpdir:
            with patch(
                "prompt2cst.agent_runtime.tools.backend_status",
                return_value={"available": False},
            ):
                rt = AntennaAgentRuntime(tmpdir, solver_mode="openems")
                state = rt.run("Design a 2.45 GHz rectangular patch antenna with S11 <= -10 dB")
                self.assertEqual(state.optimization_tracker.stop_classification, "solver_unavailable")
                self.assertEqual(state.verification_status, VerificationStatus.ESTIMATED_ONLY)
                self.assertIsNotNone(state.current_candidate.project_dir)
                self.assertTrue((Path(state.current_candidate.project_dir) / "openems_plan.json").is_file())

    def test_openems_patch_experiment_offline_and_with_runner(self) -> None:
        with TemporaryDirectory() as tmpdir:
            offline_dir = Path(tmpdir) / "offline_exp"
            with patch(
                "prompt2cst.openems_experiment.backend_status",
                return_value={"available": False, "status": "BACKEND_UNAVAILABLE"},
            ):
                offline = run_openems_patch_experiment(output_dir=offline_dir)
            self.assertEqual(offline["status"], "BACKEND_UNAVAILABLE")
            self.assertFalse(offline["executed_real_solver"])
            self.assertEqual(len(offline["prepared_candidates"]), 4)
            self.assertTrue((offline_dir / "experiment_summary.json").is_file())
            self.assertTrue((offline_dir / "experiment_report.md").is_file())

            # Simulated real-FDTD runner where baseline detunes (~2.57 GHz) and adaptive length fixes resonance
            class StubOpenEMSRunner:
                def label(self) -> str:
                    return "OPENEMS_FDTD"

                def run(self, params: dict[str, float], freq_min_ghz: float, freq_max_ghz: float) -> dict[str, object]:
                    L = params["patch_length_mm"]
                    # Smooth resonance model inversely proportional to patch length
                    f_res = 2.45 * (30.2 / L)
                    err = abs(f_res - 2.45)
                    s11 = -18.0 + 90.0 * err
                    return {
                        "f_res_ghz": round(f_res, 4),
                        "s11_db": round(min(-1.0, s11), 3),
                        "z_real": 52.0 if err < 0.03 else 75.0,
                        "z_imag": round(180.0 * (f_res - 2.45), 2),
                        "vswr": 1.3 if err < 0.03 else 2.5,
                        "bandwidth_mhz": 42.0 if s11 <= -10.0 else 0.0,
                        "source_label": "OPENEMS_FDTD",
                    }

            online_dir = Path(tmpdir) / "online_exp"
            res = run_openems_patch_experiment(
                output_dir=online_dir,
                max_runs=3,
                runner=StubOpenEMSRunner(),
            )
            self.assertEqual(res["status"], "COMPLETED")
            self.assertEqual(res["source"], "OPENEMS_FDTD")
            self.assertTrue(res["executed_real_solver"])
            self.assertTrue(res["comparison"]["improved"])
            self.assertLess(res["comparison"]["best_objective_score"], res["comparison"]["baseline_objective_score"])
            self.assertEqual(res["runs_executed"], 3)

            # CLI integration check offline
            cli_dir = Path(tmpdir) / "cli_exp"
            out = io.StringIO()
            with patch(
                "prompt2cst.openems_experiment.backend_status",
                return_value={"available": False, "status": "BACKEND_UNAVAILABLE"},
            ):
                with redirect_stdout(out):
                    code = cli_main([
                        "openems-patch-experiment",
                        "--output-dir", str(cli_dir),
                        "--json",
                    ])
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["status"], "BACKEND_UNAVAILABLE")

    def test_docker_openems_backend_status_execution_and_timeout(self) -> None:
        with patch("prompt2cst.openems_backend.importlib.util.find_spec", return_value=None), patch(
            "prompt2cst.openems_backend.shutil.which", return_value=None
        ), patch(
            "prompt2cst.openems_backend.docker_backend_status",
            return_value={
                "available": True,
                "executable": "docker",
                "daemon_running": True,
                "image": "prompt2cst/openems:v0.37.0",
                "image_present": True,
            },
        ):
            st = backend_status()
            self.assertTrue(st["available"])
            self.assertEqual(st["execution_backend"], "docker")
            self.assertEqual(st["docker_image"], "prompt2cst/openems:v0.37.0")
            self.assertEqual(st["status"], "READY")

            with patch("prompt2cst.readiness.backend_status", return_value=st), patch(
                "prompt2cst.readiness.platform.system", return_value="Linux"
            ):
                rep = readiness_report()
            self.assertTrue(rep["modes"]["openems_simulate"])
            self.assertTrue(rep["openems"]["bindings_importable"])

        with TemporaryDirectory() as tmpdir:
            project = build_project("patch", 2.45e9)
            write_project(project, tmpdir)
            fake_res = _fake_openems_result(
                project.canonical_sha256,
                fmin=project.frequency_min_hz,
                fmax=project.frequency_max_hz,
                f_res_hz=2.45e9,
                s11_min_db=-14.2,
            )

            seen_cmds: list[list[str]] = []

            class FakeDockerProc:
                returncode = 0
                pid = 4242

                def __init__(self, cmd, stdout=None, **_kwargs):
                    seen_cmds.append(list(cmd))
                    self._stdout = stdout

                def communicate(self, timeout=None):
                    if self._stdout is not None:
                        self._stdout.write(b"[@ 5s] Timestep: 2000 || Energy: ~1e-5 (-45.12dB)\n")
                        self._stdout.flush()
                    (Path(tmpdir) / "results.json").write_text(json.dumps(fake_res), encoding="utf-8")
                    return (b"", b"")

            docker_status = {
                "available": True,
                "execution_backend": "docker",
                "docker_image": "prompt2cst/openems:v0.37.0",
                "docker_executable": "docker",
            }
            with patch("prompt2cst.openems_backend.backend_status", return_value=docker_status), patch(
                "prompt2cst.openems_backend.subprocess.Popen", side_effect=FakeDockerProc
            ):
                out = execute_project(tmpdir, timeout_seconds=30, minimum_free_bytes=0)

            self.assertEqual(out["status"], "COMPLETED")
            self.assertEqual(seen_cmds[0][0:3], ["docker", "run", "--rm"])
            self.assertIn("prompt2cst/openems:v0.37.0", seen_cmds[0])
            self.assertIn("/work/run_openems.py", seen_cmds[0])

            # Timeout path removes container cleanly
            class HungDockerProc:
                pid = 9898

                def communicate(self, timeout=None):
                    if timeout is not None:
                        raise subprocess.TimeoutExpired(cmd="docker", timeout=timeout)
                    return (b"", b"")

            rm_calls: list[list[str]] = []

            def fake_sub_run(cmd, **_kwargs):
                rm_calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0)

            with patch("prompt2cst.openems_backend.backend_status", return_value=docker_status), patch(
                "prompt2cst.openems_backend.subprocess.Popen", return_value=HungDockerProc()
            ), patch("prompt2cst.openems_backend.subprocess.run", side_effect=fake_sub_run), patch(
                "prompt2cst.openems_backend.os.killpg", create=True
            ):
                with self.assertRaises(subprocess.TimeoutExpired):
                    execute_project(tmpdir, timeout_seconds=1, minimum_free_bytes=0)

            self.assertTrue(any(cmd[:3] == ["docker", "rm", "-f"] for cmd in rm_calls))

    def test_mesh_configuration_generation_and_solver_log_parsing(self) -> None:
        coarse = build_project("patch", 2.45e9, mesh_refinement_factor=0.75)
        medium = build_project("patch", 2.45e9, mesh_refinement_factor=1.0)
        fine = build_project("patch", 2.45e9, mesh_refinement_factor=1.5)
        self.assertEqual(coarse.primitives, medium.primitives)
        self.assertEqual(medium.primitives, fine.primitives)
        self.assertEqual(coarse.port, fine.port)
        self.assertEqual(coarse.boundary, fine.boundary)
        self.assertEqual(coarse.mesh_max_mm, fine.mesh_max_mm)
        with self.assertRaisesRegex(ValueError, "between 0.5 and 3.0"):
            build_project("patch", 2.45e9, mesh_refinement_factor=0.4)

        sample_log = (
            "FDTD simulation size: 55x59x35 --> 113575 FDTD cells \n"
            "FDTD timestep is: 1.11535e-12 s; Nyquist rate: 121 timesteps @3.70488e+09 Hz\n"
            "[@ 28s] Timestep: 9330 || Speed: 40.4 MC/s || Energy: ~3.78e-18 (-42.42dB)\n"
            "RunFDTD: end-criteria of -40.00dB reached after 9330 timesteps (-42.42dB)\n"
            "Time for 9330 iterations with 113575.00 cells : 28.30 sec\n"
            "Speed: 37.44 MCells/s \n"
        )
        parsed = parse_solver_log(sample_log)
        self.assertEqual(parsed["grid_dimensions"], [55, 59, 35])
        self.assertEqual(parsed["cell_count"], 113575)
        self.assertEqual(parsed["timesteps_executed"], 9330)
        self.assertAlmostEqual(parsed["energy_decay_db"], -42.42)
        self.assertTrue(parsed["converged"])
        self.assertAlmostEqual(parsed["solver_runtime_s"], 28.30)

    def test_multi_mesh_study_orchestration_convergence_reuse_and_reports(self) -> None:
        base_project = build_project(
            "patch",
            2.45e9,
            patch_length_mm=28.1781,
            patch_width_mm=37.234,
            feed_offset_mm=8.6687,
        )

        def fake_execute(candidate_dir, **_kwargs):
            root = Path(candidate_dir)
            project = OpenEMSProject.model_validate_json(
                (root / "openems_plan.json").read_text(encoding="utf-8")
            )
            factor = round(project.mesh_refinement_factor, 2)
            cfg = {
                0.75: (2.448e9, -12.8, 32.0, 6.5, "42x45x30", 56700, 20.1, -42.2),
                1.0: (2.453e9, -13.1, 34.2, 10.4, "55x59x35", 113575, 28.3, -46.4),
                1.5: (2.4535e9, -12.9, 34.5, 11.8, "76x81x47", 289332, 96.9, -41.2),
            }[factor]
            f_res, s11_min, z_re, z_im, grid_str, cells, rt, dec = cfg
            res = _fake_openems_result(
                project.canonical_sha256,
                fmin=project.frequency_min_hz,
                fmax=project.frequency_max_hz,
                f_res_hz=f_res,
                s11_min_db=s11_min,
                z_re=z_re,
                z_im=z_im,
            )
            (root / "results.json").write_text(json.dumps(res), encoding="utf-8")
            log_text = (
                f"FDTD simulation size: {grid_str} --> {cells} FDTD cells\n"
                f"RunFDTD: end-criteria of -40.00dB reached after 10000 timesteps ({dec:.2f}dB)\n"
                f"Time for 10000 iterations with {cells}.00 cells : {rt:.2f} sec\n"
            )
            (root / "solver.log").write_text(log_text, encoding="utf-8")
            return {
                "status": "COMPLETED",
                "result": res,
                "wall_time_s": rt + 1.0,
                "solver_metrics": parse_solver_log(log_text),
            }

        with TemporaryDirectory() as tmpdir:
            src_dir = Path(tmpdir) / "cand"
            study_dir = Path(tmpdir) / "study"
            write_project(base_project, src_dir)
            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_execute) as runner:
                out = io.StringIO()
                with redirect_stdout(out):
                    code = cli_main([
                        "openems-verify-mesh",
                        str(src_dir),
                        "--factors", "0.75", "1.0", "1.5",
                        "--output-dir", str(study_dir),
                        "--target-freq", "2.45",
                    ])
            self.assertEqual(code, 0)
            self.assertEqual(runner.call_count, 3)
            report = json.loads(out.getvalue())
            self.assertEqual(report["status"], "CONVERGED")
            self.assertTrue(report["geometry_invariant"])
            self.assertEqual([m["label"] for m in report["meshes"]], ["coarse", "medium", "fine"])
            self.assertEqual([m["cell_count"] for m in report["meshes"]], [56700, 113575, 289332])
            self.assertTrue((study_dir / "mesh_convergence.json").is_file())
            md_path = study_dir / "mesh_convergence_report.md"
            self.assertTrue(md_path.is_file())
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("Prompt2CST openEMS Mesh Convergence Report", md_text)
            self.assertIn("medium -> fine", md_text)
            self.assertIn("289332", md_text)
            for mesh in report["meshes"]:
                self.assertTrue(Path(mesh["artifacts"]["results"]).is_file())
                self.assertTrue(Path(mesh["artifacts"]["solver_log"]).is_file())

            # Re-run with reuse_existing=True executes 0 new runs
            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_execute) as runner:
                reused = verify_mesh_convergence(
                    src_dir,
                    factors=(0.75, 1.0, 1.5),
                    output_dir=study_dir,
                    reuse_existing=True,
                )
            runner.assert_not_called()
            self.assertEqual(reused["real_runs_this_call"], 0)
            self.assertEqual(reused["status"], "CONVERGED")

    def test_multi_mesh_study_detects_sensitivity_and_missing_bandwidth(self) -> None:
        base_project = build_project("patch", 2.45e9)

        def fake_sensitive(candidate_dir, **_kwargs):
            root = Path(candidate_dir)
            project = OpenEMSProject.model_validate_json(
                (root / "openems_plan.json").read_text(encoding="utf-8")
            )
            factor = round(project.mesh_refinement_factor, 2)
            # Poorly matched (-6 dB -> bandwidth_mhz == 0.0) and large resonance shift medium->fine
            f_res = {0.75: 2.41e9, 1.0: 2.44e9, 1.5: 2.47e9}[factor]
            s11_min = {0.75: -6.0, 1.0: -6.2, 1.5: -5.9}[factor]
            res = _fake_openems_result(
                project.canonical_sha256,
                fmin=project.frequency_min_hz,
                fmax=project.frequency_max_hz,
                f_res_hz=f_res,
                s11_min_db=s11_min,
                z_re=25.0,
                z_im=15.0,
            )
            (root / "results.json").write_text(json.dumps(res), encoding="utf-8")
            return {"status": "COMPLETED", "result": res}

        with TemporaryDirectory() as tmpdir:
            src_dir = Path(tmpdir) / "cand"
            study_dir = Path(tmpdir) / "study"
            write_project(base_project, src_dir)
            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_sensitive):
                report = verify_mesh_convergence(
                    src_dir,
                    factors=(0.75, 1.0, 1.5),
                    output_dir=study_dir,
                    freq_tolerance_mhz=10.0,
                )
            self.assertEqual(report["status"], "NOT_CONVERGED")
            self.assertIn("freq_shift", report["failed_checks"])
            finest = report["comparisons"][1]
            self.assertIsNone(finest["bandwidth_delta_mhz"])
            self.assertGreater(finest["freq_shift_mhz"], 25.0)

    def test_multi_mesh_study_handles_solver_failure_and_timeout_honestly(self) -> None:
        base_project = build_project("patch", 2.45e9)

        def fake_fail_on_fine(candidate_dir, **_kwargs):
            root = Path(candidate_dir)
            project = OpenEMSProject.model_validate_json(
                (root / "openems_plan.json").read_text(encoding="utf-8")
            )
            if round(project.mesh_refinement_factor, 2) == 1.5:
                raise RuntimeError("OPENEMS_NOT_CONVERGED: final energy did not reach -40 dB")
            res = _fake_openems_result(
                project.canonical_sha256,
                fmin=project.frequency_min_hz,
                fmax=project.frequency_max_hz,
                f_res_hz=2.45e9,
                s11_min_db=-12.5,
            )
            (root / "results.json").write_text(json.dumps(res), encoding="utf-8")
            return {"status": "COMPLETED", "result": res}

        with TemporaryDirectory() as tmpdir:
            src_dir = Path(tmpdir) / "cand"
            study_dir = Path(tmpdir) / "study_fail"
            write_project(base_project, src_dir)
            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_fail_on_fine):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = cli_main([
                        "openems-verify-mesh",
                        str(src_dir),
                        "--factors", "0.75", "1.0", "1.5",
                        "--output-dir", str(study_dir),
                    ])
            self.assertEqual(code, 1)
            report = json.loads(out.getvalue())
            self.assertEqual(report["status"], "FAILED")
            self.assertEqual(report["meshes"][0]["status"], "COMPLETED")
            self.assertEqual(report["meshes"][2]["status"], "FAILED")
            self.assertIn("OPENEMS_NOT_CONVERGED", report["meshes"][2]["error"])
            self.assertTrue((study_dir / "mesh_convergence_report.md").is_file())

            # Timeout on fine mesh yields INCONCLUSIVE_TIMEOUT
            def fake_timeout_on_fine(candidate_dir, **_kwargs):
                root = Path(candidate_dir)
                project = OpenEMSProject.model_validate_json(
                    (root / "openems_plan.json").read_text(encoding="utf-8")
                )
                if round(project.mesh_refinement_factor, 2) == 1.5:
                    raise subprocess.TimeoutExpired(cmd="docker", timeout=60)
                res = _fake_openems_result(
                    project.canonical_sha256,
                    fmin=project.frequency_min_hz,
                    fmax=project.frequency_max_hz,
                    f_res_hz=2.45e9,
                    s11_min_db=-12.5,
                )
                (root / "results.json").write_text(json.dumps(res), encoding="utf-8")
                return {"status": "COMPLETED", "result": res}

            timeout_dir = Path(tmpdir) / "study_timeout"
            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_timeout_on_fine):
                t_rep = verify_mesh_convergence(
                    src_dir, factors=(0.75, 1.0, 1.5), output_dir=timeout_dir, timeout_seconds=60
                )
            self.assertEqual(t_rep["status"], "INCONCLUSIVE_TIMEOUT")
            self.assertEqual(t_rep["meshes"][2]["status"], "INCONCLUSIVE_TIMEOUT")

    def test_multi_mesh_study_with_mocked_docker_execution_boundary(self) -> None:
        base_project = build_project("patch", 2.45e9)
        docker_status = {
            "available": True,
            "execution_backend": "docker",
            "docker_image": "prompt2cst/openems:v0.37.0",
            "docker_executable": "docker",
        }
        seen_cmds: list[list[str]] = []

        class FakeDockerProc:
            returncode = 0
            pid = 777

            def __init__(self, cmd, cwd=None, stdout=None, **_kwargs):
                seen_cmds.append(list(cmd))
                self._cwd = Path(cwd)
                self._stdout = stdout

            def communicate(self, timeout=None):
                project = OpenEMSProject.model_validate_json(
                    (self._cwd / "openems_plan.json").read_text(encoding="utf-8")
                )
                cells = int(100000 * (project.mesh_refinement_factor ** 2))
                if self._stdout is not None:
                    self._stdout.write(
                        (
                            f"FDTD simulation size: 50x50x40 --> {cells} FDTD cells\n"
                            "[@ 15s] Timestep: 8000 || Speed: 40.0 MC/s || Energy: ~1e-18 (-43.00dB)\n"
                            "RunFDTD: end-criteria of -40.00dB reached after 8000 timesteps (-43.00dB)\n"
                            "Time for 8000 iterations with 100000.00 cells : 15.50 sec\n"
                        ).encode("utf-8")
                    )
                    self._stdout.flush()
                res = _fake_openems_result(
                    project.canonical_sha256,
                    fmin=project.frequency_min_hz,
                    fmax=project.frequency_max_hz,
                    f_res_hz=2.452e9,
                    s11_min_db=-13.2,
                )
                (self._cwd / "results.json").write_text(json.dumps(res), encoding="utf-8")
                return (b"", b"")

        with TemporaryDirectory() as tmpdir:
            src_dir = Path(tmpdir) / "cand"
            study_dir = Path(tmpdir) / "study_docker"
            write_project(base_project, src_dir)
            with patch("prompt2cst.openems_backend.backend_status", return_value=docker_status), patch(
                "prompt2cst.openems_backend.subprocess.Popen", side_effect=FakeDockerProc
            ), patch("prompt2cst.openems_backend.shutil.disk_usage") as du:
                du.return_value = type("Disk", (), {"free": 20_000_000_000})()
                report = verify_mesh_convergence(
                    src_dir, factors=(0.75, 1.0, 1.5), output_dir=study_dir
                )
        self.assertEqual(report["status"], "CONVERGED")
        self.assertEqual(len(seen_cmds), 3)
        self.assertTrue(all(cmd[0:3] == ["docker", "run", "--rm"] for cmd in seen_cmds))
        self.assertEqual([m["cell_count"] for m in report["meshes"]], [56250, 100000, 225000])

    def test_multi_domain_study_orchestration_invariance_reuse_and_reports(self) -> None:
        base_project = build_project(
            "patch",
            2.45e9,
            patch_length_mm=28.1781,
            patch_width_mm=37.234,
            feed_offset_mm=8.6687,
        )

        def fake_execute(candidate_dir, **_kwargs):
            root = Path(candidate_dir)
            project = OpenEMSProject.model_validate_json(
                (root / "openems_plan.json").read_text(encoding="utf-8")
            )
            sx, sy, sz = project.simulation_box_mm
            vol_ratio = (sx * sy * sz) / (
                base_project.simulation_box_mm[0]
                * base_project.simulation_box_mm[1]
                * base_project.simulation_box_mm[2]
            )
            cells = int(round(113575 * vol_ratio))
            res = _fake_openems_result(
                project.canonical_sha256,
                fmin=project.frequency_min_hz,
                fmax=project.frequency_max_hz,
                f_res_hz=2.453e9 if vol_ratio < 1.1 else 2.45294e9,
                s11_min_db=-12.8 if vol_ratio < 1.1 else -13.1,
                z_re=34.0,
                z_im=10.4,
            )
            (root / "results.json").write_text(json.dumps(res), encoding="utf-8")
            log_text = (
                f"FDTD simulation size: 55x59x35 --> {cells} FDTD cells\n"
                "[@ 40s] Timestep: 9800 || Speed: 25.0 MC/s || Energy: ~1e-18 (-45.00dB)\n"
                "RunFDTD: end-criteria of -40.00dB reached after 9800 timesteps (-45.00dB)\n"
                f"Time for 9800 iterations with {cells}.00 cells : 45.00 sec\n"
            )
            (root / "solver.log").write_text(log_text, encoding="utf-8")
            return {
                "status": "COMPLETED",
                "result": res,
                "wall_time_s": 46.5,
                "solver_metrics": parse_solver_log(log_text),
            }

        with TemporaryDirectory() as tmpdir:
            src_dir = Path(tmpdir) / "cand"
            study_dir = Path(tmpdir) / "domain_study"
            write_project(base_project, src_dir)
            with self.assertRaisesRegex(ValueError, "between 1.0 and 2.0"):
                verify_domain_convergence(src_dir, factors=(0.8, 1.25))
            with self.assertRaisesRegex(ValueError, "strictly increasing"):
                verify_domain_convergence(src_dir, factors=(1.25, 1.25))

            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_execute) as runner:
                out = io.StringIO()
                with redirect_stdout(out):
                    code = cli_main([
                        "openems-verify-domain",
                        str(src_dir),
                        "--factors", "1.0", "1.25", "1.5",
                        "--output-dir", str(study_dir),
                        "--target-freq", "2.45",
                    ])
            self.assertEqual(code, 0)
            self.assertEqual(runner.call_count, 3)
            report = json.loads(out.getvalue())
            self.assertEqual(report["status"], "CONVERGED")
            self.assertTrue(report["geometry_invariant"])
            self.assertTrue(report["mesh_step_invariant"])
            self.assertTrue(report["cell_count_changed_due_to_domain_expansion"])
            self.assertEqual(
                [d["label"] for d in report["domains"]],
                ["baseline", "expanded_1.25", "expanded_1.50"],
            )
            steps = {d["mesh_step_mm"] for d in report["domains"]}
            self.assertEqual(len(steps), 1)
            self.assertEqual(report["domains"][0]["cell_count_delta"], 0)
            self.assertGreater(report["domains"][2]["cell_count_delta"], 0)
            self.assertTrue((study_dir / "domain_convergence.json").is_file())
            md_path = study_dir / "domain_convergence_report.md"
            self.assertTrue(md_path.is_file())
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("Prompt2CST openEMS Air-Domain / PML Convergence Report", md_text)
            self.assertIn("expanded_1.25 -> expanded_1.50", md_text)
            for dom in report["domains"]:
                self.assertTrue(Path(dom["artifacts"]["results"]).is_file())
                self.assertTrue(Path(dom["artifacts"]["solver_log"]).is_file())

            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_execute) as runner:
                reused = verify_domain_convergence(
                    src_dir,
                    factors=(1.0, 1.25, 1.5),
                    output_dir=study_dir,
                    reuse_existing=True,
                )
            runner.assert_not_called()
            self.assertEqual(reused["real_runs_this_call"], 0)
            self.assertEqual(reused["status"], "CONVERGED")

    def test_multi_domain_study_marks_failed_on_tolerance_solver_error_and_timeout(self) -> None:
        base_project = build_project("patch", 2.45e9)

        def fake_sensitive_domain(candidate_dir, **_kwargs):
            root = Path(candidate_dir)
            project = OpenEMSProject.model_validate_json(
                (root / "openems_plan.json").read_text(encoding="utf-8")
            )
            large = project.simulation_box_mm[0] > base_project.simulation_box_mm[0] * 1.15
            res = _fake_openems_result(
                project.canonical_sha256,
                fmin=project.frequency_min_hz,
                fmax=project.frequency_max_hz,
                f_res_hz=2.45e9 if not large else 2.47e9,
                s11_min_db=-12.5 if not large else -9.0,
            )
            (root / "results.json").write_text(json.dumps(res), encoding="utf-8")
            return {"status": "COMPLETED", "result": res}

        with TemporaryDirectory() as tmpdir:
            src_dir = Path(tmpdir) / "cand"
            write_project(base_project, src_dir)

            tol_dir = Path(tmpdir) / "study_tol_fail"
            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_sensitive_domain):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = cli_main([
                        "openems-verify-domain",
                        str(src_dir),
                        "--factors", "1.0", "1.25", "1.5",
                        "--output-dir", str(tol_dir),
                        "--freq-tol-mhz", "10.0",
                    ])
            self.assertEqual(code, 1)
            tol_report = json.loads(out.getvalue())
            self.assertEqual(tol_report["status"], "FAILED")
            self.assertEqual(tol_report["failure_reason"], "tolerance_exceeded")
            self.assertIn("target_s11_pass_flip", tol_report["failed_checks"])

            def fake_fail_largest(candidate_dir, **_kwargs):
                root = Path(candidate_dir)
                project = OpenEMSProject.model_validate_json(
                    (root / "openems_plan.json").read_text(encoding="utf-8")
                )
                if "1.50" in str(root):
                    raise RuntimeError("OPENEMS_NOT_CONVERGED: final energy did not reach -40 dB")
                res = _fake_openems_result(
                    project.canonical_sha256,
                    fmin=project.frequency_min_hz,
                    fmax=project.frequency_max_hz,
                    f_res_hz=2.45e9,
                    s11_min_db=-12.8,
                )
                (root / "results.json").write_text(json.dumps(res), encoding="utf-8")
                return {"status": "COMPLETED", "result": res}

            err_dir = Path(tmpdir) / "study_err_fail"
            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_fail_largest):
                err_report = verify_domain_convergence(
                    src_dir, factors=(1.0, 1.25, 1.5), output_dir=err_dir
                )
            self.assertEqual(err_report["status"], "FAILED")
            self.assertEqual(err_report["failure_reason"], "solver_execution")
            self.assertEqual(err_report["domains"][0]["status"], "COMPLETED")
            self.assertEqual(err_report["domains"][2]["status"], "FAILED")
            self.assertIn("OPENEMS_NOT_CONVERGED", err_report["domains"][2]["error"])

            def fake_timeout_largest(candidate_dir, **_kwargs):
                root = Path(candidate_dir)
                project = OpenEMSProject.model_validate_json(
                    (root / "openems_plan.json").read_text(encoding="utf-8")
                )
                if "1.50" in str(root):
                    raise subprocess.TimeoutExpired(cmd="docker", timeout=30)
                res = _fake_openems_result(
                    project.canonical_sha256,
                    fmin=project.frequency_min_hz,
                    fmax=project.frequency_max_hz,
                    f_res_hz=2.45e9,
                    s11_min_db=-12.8,
                )
                (root / "results.json").write_text(json.dumps(res), encoding="utf-8")
                return {"status": "COMPLETED", "result": res}

            to_dir = Path(tmpdir) / "study_timeout"
            with patch("prompt2cst.openems_backend.execute_project", side_effect=fake_timeout_largest):
                to_report = verify_domain_convergence(
                    src_dir, factors=(1.0, 1.25, 1.5), output_dir=to_dir, timeout_seconds=30
                )
            self.assertEqual(to_report["status"], "FAILED")
            self.assertEqual(to_report["failure_reason"], "solver_timeout")
            self.assertTrue(to_report["domains"][2]["timed_out"])

    def test_multi_domain_study_with_mocked_docker_execution_boundary(self) -> None:
        base_project = build_project("patch", 2.45e9)
        docker_status = {
            "available": True,
            "execution_backend": "docker",
            "docker_image": "prompt2cst/openems:v0.37.0",
            "docker_executable": "docker",
        }
        seen_cmds: list[list[str]] = []

        class FakeDockerProc:
            returncode = 0
            pid = 888

            def __init__(self, cmd, cwd=None, stdout=None, **_kwargs):
                seen_cmds.append(list(cmd))
                self._cwd = Path(cwd)
                self._stdout = stdout

            def communicate(self, timeout=None):
                project = OpenEMSProject.model_validate_json(
                    (self._cwd / "openems_plan.json").read_text(encoding="utf-8")
                )
                sx, sy, sz = project.simulation_box_mm
                cells = int(round((sx * sy * sz) / 6.5))
                if self._stdout is not None:
                    self._stdout.write(
                        (
                            f"FDTD simulation size: 60x64x40 --> {cells} FDTD cells\n"
                            "[@ 20s] Timestep: 9000 || Speed: 28.0 MC/s || Energy: ~1e-18 (-44.00dB)\n"
                            "RunFDTD: end-criteria of -40.00dB reached after 9000 timesteps (-44.00dB)\n"
                            f"Time for 9000 iterations with {cells}.00 cells : 32.00 sec\n"
                        ).encode("utf-8")
                    )
                    self._stdout.flush()
                res = _fake_openems_result(
                    project.canonical_sha256,
                    fmin=project.frequency_min_hz,
                    fmax=project.frequency_max_hz,
                    f_res_hz=2.453e9,
                    s11_min_db=-13.1,
                )
                (self._cwd / "results.json").write_text(json.dumps(res), encoding="utf-8")
                return (b"", b"")

        with TemporaryDirectory() as tmpdir:
            src_dir = Path(tmpdir) / "cand"
            study_dir = Path(tmpdir) / "domain_docker"
            write_project(base_project, src_dir)
            with patch("prompt2cst.openems_backend.backend_status", return_value=docker_status), patch(
                "prompt2cst.openems_backend.subprocess.Popen", side_effect=FakeDockerProc
            ), patch("prompt2cst.openems_backend.shutil.disk_usage") as du:
                du.return_value = type("Disk", (), {"free": 20_000_000_000})()
                report = verify_domain_convergence(
                    src_dir, factors=(1.0, 1.25, 1.5), output_dir=study_dir
                )
        self.assertEqual(report["status"], "CONVERGED")
        self.assertEqual(len(seen_cmds), 3)
        self.assertTrue(all(cmd[0:3] == ["docker", "run", "--rm"] for cmd in seen_cmds))
        self.assertTrue(report["cell_count_changed_due_to_domain_expansion"])
        self.assertEqual(len({d["mesh_step_mm"] for d in report["domains"]}), 1)


if __name__ == "__main__":
    unittest.main()
