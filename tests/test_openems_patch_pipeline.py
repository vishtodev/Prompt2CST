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
    backend_status,
    build_project,
    execute_project,
    extract_openems_metrics,
    patch_dimensions,
    render_python,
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


if __name__ == "__main__":
    unittest.main()
