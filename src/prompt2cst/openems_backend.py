"""Deterministic openEMS project generation for advanced antenna families.

The generated Python is an inspectable solver input, not an EM result.  This
module deliberately does not import openEMS while planning, allowing the
desktop application to create and review projects before a solver is installed.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections import deque
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

C0 = 299_792_458.0
DEFAULT_OPENEMS_DOCKER_IMAGE = "prompt2cst/openems:v0.37.0"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Material(_StrictModel):
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    kind: Literal["metal", "dielectric"]
    epsilon_r: float = Field(default=1.0, ge=1.0)
    loss_tangent: float = Field(default=0.0, ge=0.0)


class Primitive(_StrictModel):
    name: str
    material: str
    kind: Literal["box", "cylinder", "curve"]
    start: tuple[float, float, float] | None = None
    stop: tuple[float, float, float] | None = None
    radius_mm: float | None = Field(default=None, gt=0)
    points: list[tuple[float, float, float]] | None = None
    priority: int = Field(default=10, ge=0)

    @model_validator(mode="after")
    def validate_shape(self) -> "Primitive":
        if self.kind == "box" and (self.start is None or self.stop is None):
            raise ValueError("box requires start and stop")
        if self.kind == "cylinder" and (
            self.start is None or self.stop is None or self.radius_mm is None
        ):
            raise ValueError("cylinder requires start, stop and radius_mm")
        if self.kind == "curve" and (self.points is None or len(self.points) < 2):
            raise ValueError("curve requires at least two points")
        return self


class Port(_StrictModel):
    kind: Literal["lumped", "rect_waveguide"]
    number: int = Field(default=1, ge=1)
    resistance_ohm: float = Field(default=50.0, gt=0)
    start: tuple[float, float, float]
    stop: tuple[float, float, float]
    direction: Literal["x", "y", "z"]
    waveguide_a_mm: float | None = Field(default=None, gt=0)
    waveguide_b_mm: float | None = Field(default=None, gt=0)
    mode_name: str | None = None

    @model_validator(mode="after")
    def validate_waveguide(self) -> "Port":
        if self.kind == "rect_waveguide" and (
            self.waveguide_a_mm is None
            or self.waveguide_b_mm is None
            or self.mode_name is None
        ):
            raise ValueError("rect_waveguide port requires a, b and mode")
        return self


class OpenEMSProject(_StrictModel):
    schema_version: Literal["openems-plan-1.0"] = "openems-plan-1.0"
    solver_recipe_version: Literal[
        "openems-fdtd-v2", "openems-fdtd-v3", "openems-fdtd-v4"
    ] = "openems-fdtd-v4"
    family: Literal["patch", "pifa", "helix", "yagi_uda", "horn", "vivaldi"]
    frequency_min_hz: float = Field(gt=0)
    frequency_max_hz: float = Field(gt=0)
    unit_m: float = Field(default=1e-3, gt=0)
    boundary: tuple[str, str, str, str, str, str] = (
        "PML_8", "PML_8", "PML_8", "PML_8", "PML_8", "PML_8"
    )
    mesh_max_mm: float = Field(gt=0)
    mesh_refinement_factor: float = Field(default=1.0, ge=0.5, le=3.0)
    simulation_box_mm: tuple[float, float, float]
    materials: list[Material]
    primitives: list[Primitive]
    port: Port
    nf2ff: bool = False
    assumptions: list[str]
    verification_required: list[str]
    source_urls: list[str]

    @model_validator(mode="after")
    def validate_project(self) -> "OpenEMSProject":
        if self.frequency_max_hz <= self.frequency_min_hz:
            raise ValueError("frequency_max_hz must exceed frequency_min_hz")
        materials = [item.name for item in self.materials]
        if len(materials) != len(set(materials)):
            raise ValueError("material names must be unique")
        missing = {item.material for item in self.primitives} - set(materials)
        if missing:
            raise ValueError(f"unknown primitive materials: {sorted(missing)}")
        return self

    @property
    def canonical_sha256(self) -> str:
        raw = self.model_dump_json(exclude_none=True).encode("utf-8")
        return sha256(raw).hexdigest()


@lru_cache(maxsize=4)
def _probe_native_bindings(python_exe: str, install_root: str) -> bool:
    """Verify native CSXCAD/openEMS shared libraries actually load cleanly."""
    try:
        probe = subprocess.run(
            [python_exe, "-c", "import CSXCAD, openEMS"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return probe.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


_DOCKER_PROBE_TTL_S = 15.0
_DOCKER_STATUS_CACHE: dict[tuple[str, str], tuple[float, dict[str, object]]] = {}


def docker_backend_status() -> dict[str, object]:
    """Check whether Docker CLI, Linux engine daemon, and configured openEMS image are available."""
    image = os.environ.get("PROMPT2CST_OPENEMS_DOCKER_IMAGE", DEFAULT_OPENEMS_DOCKER_IMAGE)
    docker_exe = shutil.which("docker")
    if not docker_exe:
        return {
            "available": False,
            "executable": None,
            "daemon_running": False,
            "image": image,
            "image_present": False,
        }
    cache_key = (docker_exe, image)
    now = time.monotonic()
    cached = _DOCKER_STATUS_CACHE.get(cache_key)
    if cached is not None and (now - cached[0]) < _DOCKER_PROBE_TTL_S:
        return dict(cached[1])
    try:
        info = subprocess.run(
            [docker_exe, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        daemon_running = info.returncode == 0 and bool(info.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        daemon_running = False
    image_present = False
    if daemon_running:
        try:
            inspect = subprocess.run(
                [docker_exe, "image", "inspect", image],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            image_present = inspect.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            image_present = False
    result: dict[str, object] = {
        "available": bool(docker_exe and daemon_running and image_present),
        "executable": docker_exe,
        "daemon_running": daemon_running,
        "image": image,
        "image_present": image_present,
    }
    _DOCKER_STATUS_CACHE[cache_key] = (now, result)
    return dict(result)


def backend_status() -> dict[str, object]:
    root = configure_openems_environment()
    modules = {
        "openEMS": importlib.util.find_spec("openEMS") is not None,
        "CSXCAD": importlib.util.find_spec("CSXCAD") is not None,
    }
    executable = shutil.which("openEMS")
    if executable is None and root is not None:
        candidate = root / "openEMS.exe"
        executable = str(candidate) if candidate.is_file() else None
    native_candidates = all(modules.values()) and executable is not None
    native_usable = (
        native_candidates and _probe_native_bindings(sys.executable, str(root or ""))
    )

    docker = docker_backend_status() if not native_usable else {"available": False, "image": os.environ.get("PROMPT2CST_OPENEMS_DOCKER_IMAGE", DEFAULT_OPENEMS_DOCKER_IMAGE)}
    docker_usable = bool(docker.get("available"))

    if native_usable:
        execution_backend = "native"
    elif docker_usable:
        execution_backend = "docker"
    else:
        execution_backend = "none"

    available = native_usable or docker_usable
    return {
        "available": available,
        "execution_backend": execution_backend,
        "python_modules": modules,
        "executable": executable if native_usable else (str(docker.get("executable")) if docker_usable else executable),
        "install_root": str(root) if root is not None else None,
        "native_usable": native_usable,
        "docker": docker,
        "docker_image": str(docker.get("image", "")) if docker_usable else None,
        "docker_executable": str(docker.get("executable", "")) if docker_usable else None,
        "status": "READY" if available else "BACKEND_UNAVAILABLE",
    }


def configure_openems_environment() -> Path | None:
    """Discover the per-user free-solver install without changing user settings."""
    configured = os.environ.get("CSXCAD_INSTALL_PATH") or os.environ.get(
        "OPENEMS_INSTALL_PATH"
    )
    candidates = [Path(configured)] if configured else []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(
            Path(local_app_data) / "Prompt2CST" / "openEMS-v0.0.36" / "openEMS"
        )
    for candidate in candidates:
        if (candidate / "openEMS.exe").is_file():
            os.environ.setdefault("CSXCAD_INSTALL_PATH", str(candidate))
            os.environ.setdefault("OPENEMS_INSTALL_PATH", str(candidate))
            current_path = os.environ.get("PATH", "")
            if str(candidate) not in current_path.split(os.pathsep):
                os.environ["PATH"] = str(candidate) + os.pathsep + current_path
            return candidate
    return None


def build_project(
    family: str,
    center_frequency_hz: float,
    *,
    bandwidth_fraction: float = 0.20,
    include_far_field: bool = False,
    mesh_refinement_factor: float = 1.0,
    pifa_length_scale: float = 1.0,
    pifa_feed_fraction: float = 0.22,
    patch_length_mm: float | None = None,
    patch_width_mm: float | None = None,
    substrate_height_mm: float | None = None,
    feed_offset_mm: float | None = None,
    relative_permittivity: float = 4.3,
    loss_tangent: float = 0.02,
    target_impedance_ohm: float = 50.0,
) -> OpenEMSProject:
    if center_frequency_hz <= 0:
        raise ValueError("center_frequency_hz must be positive")
    if not 0 < bandwidth_fraction < 1:
        raise ValueError("bandwidth_fraction must be between zero and one")
    if not 0.5 <= mesh_refinement_factor <= 3.0:
        raise ValueError("mesh_refinement_factor must be between 0.5 and 3.0")
    if not 0.6 <= pifa_length_scale <= 1.6:
        raise ValueError("pifa_length_scale must be between 0.6 and 1.6")
    if not 0.05 <= pifa_feed_fraction <= 0.95:
        raise ValueError("pifa_feed_fraction must be between 0.05 and 0.95")
    if target_impedance_ohm <= 0:
        raise ValueError("target_impedance_ohm must be positive")
    builders = {
        "patch": _patch,
        "pifa": _pifa,
        "helix": _helix,
        "yagi": _yagi,
        "yagi_uda": _yagi,
        "horn": _horn,
        "vivaldi": _vivaldi,
    }
    normalized = family.strip().casefold().replace("-", "_").replace(" ", "_")
    try:
        builder = builders[normalized]
    except KeyError as exc:
        raise ValueError(f"unsupported openEMS family: {family}") from exc
    fmin = center_frequency_hz * (1 - bandwidth_fraction / 2)
    fmax = center_frequency_hz * (1 + bandwidth_fraction / 2)
    if normalized != "pifa" and (
        pifa_length_scale != 1.0 or pifa_feed_fraction != 0.22
    ):
        raise ValueError("PIFA tuning parameters require family=pifa")
    if normalized != "patch" and any(
        val is not None
        for val in (patch_length_mm, patch_width_mm, substrate_height_mm, feed_offset_mm)
    ):
        raise ValueError("Patch geometry parameters require family=patch")
    if normalized == "pifa":
        project = _pifa(fmin, fmax, pifa_length_scale, pifa_feed_fraction)
    elif normalized == "patch":
        project = _patch(
            fmin,
            fmax,
            patch_length_mm=patch_length_mm,
            patch_width_mm=patch_width_mm,
            substrate_height_mm=substrate_height_mm,
            feed_offset_mm=feed_offset_mm,
            relative_permittivity=relative_permittivity,
            loss_tangent=loss_tangent,
            target_impedance_ohm=target_impedance_ohm,
        )
    else:
        project = builder(fmin, fmax)
    return project.model_copy(update={
        "nf2ff": include_far_field,
        "mesh_refinement_factor": mesh_refinement_factor,
    })


def write_project(project: OpenEMSProject, output_dir: str | Path) -> dict[str, str]:
    root = Path(output_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    plan_path = root / "openems_plan.json"
    script_path = root / "run_openems.py"
    plan_path.write_text(
        json.dumps(project.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    script_path.write_text(render_python(project), encoding="utf-8")
    return {
        "plan": str(plan_path),
        "script": str(script_path),
        "sha256": project.canonical_sha256,
        "backend_status": str(backend_status().get("status", "BACKEND_UNAVAILABLE")),
    }


def execute_project(
    project_dir: str | Path,
    *,
    timeout_seconds: int = 1800,
    minimum_free_bytes: int = 2_000_000_000,
) -> dict[str, object]:
    """Run a generated project with bounded time and disk preflight."""
    root = Path(project_dir).resolve()
    plan_path = root / "openems_plan.json"
    script_path = root / "run_openems.py"
    if not plan_path.is_file() or not script_path.is_file():
        raise FileNotFoundError("generated openEMS plan and script are required")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    project = OpenEMSProject.model_validate_json(
        plan_path.read_text(encoding="utf-8")
    )
    if script_path.read_text(encoding="utf-8") != render_python(project):
        raise RuntimeError(
            "OPENEMS_SCRIPT_HASH_MISMATCH: generated script differs from the "
            "validated plan; regenerate the project before execution"
        )
    status = backend_status()
    if not status["available"]:
        raise RuntimeError("openEMS backend is unavailable")
    free_bytes = shutil.disk_usage(root).free
    required = 8_000_000_000 if project.nf2ff else minimum_free_bytes
    if free_bytes < required:
        raise RuntimeError(
            f"OPENEMS_DISK_PREFLIGHT_FAILED: {free_bytes} bytes free; "
            f"{required} required for {'far-field' if project.nf2ff else 'port'} run"
        )
    result_path = root / "results.json"
    if result_path.is_file():
        result_path.unlink()
    run_started_ns = time.time_ns()
    run_started_monotonic = time.monotonic()
    log_path = root / "solver.log"
    use_docker = status.get("execution_backend") == "docker"
    container_name = f"p2c-openems-{uuid.uuid4().hex[:12]}"
    if use_docker:
        docker_exe = str(status.get("docker_executable") or shutil.which("docker") or "docker")
        docker_image = str(
            status.get("docker_image")
            or os.environ.get("PROMPT2CST_OPENEMS_DOCKER_IMAGE", DEFAULT_OPENEMS_DOCKER_IMAGE)
        )
        cmd = [
            docker_exe,
            "run",
            "--rm",
            "--name",
            container_name,
            "-v",
            f"{root}:/work",
            "-w",
            "/work",
            docker_image,
            "/work/run_openems.py",
            "--run",
        ]
    else:
        cmd = [sys.executable, "-u", str(script_path), "--run"]

    with log_path.open("wb") as log_file:
        process = subprocess.Popen(
            cmd,
            cwd=root, stdout=log_file, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        try:
            process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            if use_docker:
                subprocess.run(
                    [docker_exe, "rm", "-f", container_name],
                    capture_output=True, check=False,
                )
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True, check=False,
                )
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise
    wall_time_s = round(time.monotonic() - run_started_monotonic, 3)
    full_log = log_path.read_text(encoding="utf-8", errors="replace")
    log_tail = full_log[-4000:]
    if process.returncode != 0:
        raise RuntimeError(
            f"openEMS execution failed (see {log_path}): " + log_tail
        )
    _validate_solver_convergence(log_tail, log_path)
    result_path = root / "results.json"
    if not result_path.is_file() or result_path.stat().st_mtime_ns < run_started_ns:
        raise RuntimeError("openEMS completed without fresh results.json")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    validate_result(result, project)
    return {
        "status": "COMPLETED",
        "results": str(result_path),
        "result": result,
        "solver_log": str(log_path),
        "stdout_tail": log_tail[-2000:],
        "wall_time_s": wall_time_s,
        "solver_metrics": parse_solver_log(full_log),
    }


def parse_solver_log(log_text: str) -> dict[str, object]:
    """Parse cell counts, timesteps, energy decay, and runtime from solver.log."""
    grid_match = re.search(
        r"FDTD simulation size:\s*(\d+)x(\d+)x(\d+)\s*-->\s*(\d+)\s*FDTD cells",
        log_text,
    )
    grid_dims = (
        [int(grid_match.group(1)), int(grid_match.group(2)), int(grid_match.group(3))]
        if grid_match
        else None
    )
    cell_count = int(grid_match.group(4)) if grid_match else None

    ts_match = re.search(r"FDTD timestep is:\s*([0-9.eE+-]+)\s*s", log_text)
    timestep_s = float(ts_match.group(1)) if ts_match else None

    end_match = re.search(
        r"RunFDTD:\s*end-criteria.*?reached after\s*(\d+)\s*timesteps\s*\(-\s*([0-9.]+)dB\)",
        log_text,
    )
    timesteps_executed: int | None = None
    energy_decay_db: float | None = None
    end_criteria_reached = False
    if end_match:
        end_criteria_reached = True
        timesteps_executed = int(end_match.group(1))
        energy_decay_db = -float(end_match.group(2))
    else:
        ts_all = re.findall(r"Timestep:\s*(\d+)", log_text)
        if ts_all:
            timesteps_executed = int(ts_all[-1])
        en_all = re.findall(r"Energy:.*?\(-\s*([0-9.]+)dB\)", log_text)
        if en_all:
            energy_decay_db = -float(en_all[-1])

    rt_match = re.search(r"Time for \d+ iterations.*?:\s*([0-9.]+)\s*sec", log_text)
    solver_runtime_s = float(rt_match.group(1)) if rt_match else None

    spd_match = re.search(r"Speed:\s*([0-9.]+)\s*MCells/s", log_text)
    speed_mcells = float(spd_match.group(1)) if spd_match else None

    converged = bool(
        end_criteria_reached
        or (energy_decay_db is not None and energy_decay_db <= -40.0)
    )
    return {
        "grid_dimensions": grid_dims,
        "cell_count": cell_count,
        "timestep_s": timestep_s,
        "timesteps_executed": timesteps_executed,
        "energy_decay_db": energy_decay_db,
        "end_criteria_reached": end_criteria_reached,
        "converged": converged,
        "solver_runtime_s": solver_runtime_s,
        "speed_mcells_per_s": speed_mcells,
    }


def _validate_solver_convergence(log_tail: str, log_path: Path) -> None:
    """Require the FDTD energy to decay to the configured -40 dB criterion."""
    energy_db = re.findall(r"Energy:.*?\(-\s*([0-9.]+)dB\)", log_tail)
    if not energy_db or float(energy_db[-1]) < 40.0:
        raise RuntimeError(
            f"OPENEMS_NOT_CONVERGED: final energy did not reach -40 dB; "
            f"inspect {log_path}"
        )


def validate_result(result: dict[str, object], project: OpenEMSProject) -> None:
    """Reject incomplete or nonfinite solver output before reporting success."""
    if result.get("source") != "OPENEMS_FDTD":
        raise RuntimeError("unexpected openEMS result provenance")
    if result.get("project_sha256") != project.canonical_sha256:
        raise RuntimeError("OPENEMS_RESULT_PLAN_MISMATCH")
    names = ("frequency_hz", "s11_db", "z_real_ohm", "z_imag_ohm")
    arrays = [result.get(name) for name in names]
    if any(not isinstance(values, list) or len(values) != 501 for values in arrays):
        raise RuntimeError("OPENEMS_RESULT_INVALID: expected 501 samples")
    if any(
        not isinstance(value, (int, float)) or not math.isfinite(value)
        for values in arrays for value in values
    ):
        raise RuntimeError("OPENEMS_RESULT_INVALID: nonfinite or nonnumeric sample")
    frequency = arrays[0]
    if frequency[0] != project.frequency_min_hz or frequency[-1] != project.frequency_max_hz:
        raise RuntimeError("OPENEMS_RESULT_INVALID: frequency range mismatch")
    if any(b <= a for a, b in zip(frequency, frequency[1:])):
        raise RuntimeError("OPENEMS_RESULT_INVALID: frequencies are not increasing")
    best_index = min(range(501), key=lambda index: arrays[1][index])
    if not isinstance(result.get("best_s11_db"), (int, float)) or not math.isclose(result["best_s11_db"], arrays[1][best_index], abs_tol=1e-6):
        raise RuntimeError("OPENEMS_RESULT_INVALID: best S11 mismatch")
    if not isinstance(result.get("best_frequency_hz"), (int, float)) or not math.isclose(result["best_frequency_hz"], frequency[best_index], abs_tol=1):
        raise RuntimeError("OPENEMS_RESULT_INVALID: best frequency mismatch")
    if project.nf2ff:
        far_field = result.get("far_field")
        if not isinstance(far_field, dict):
            raise RuntimeError("OPENEMS_RESULT_INVALID: missing far-field result")
        required = (
            "directivity_dbi", "radiation_efficiency_percent",
            "realized_gain_dbi", "radiated_power_w", "accepted_power_w",
        )
        if any(
            not isinstance(far_field.get(name), (int, float))
            or not math.isfinite(far_field[name]) for name in required
        ):
            raise RuntimeError("OPENEMS_RESULT_INVALID: nonfinite far-field metric")
        if not 0 <= far_field["radiation_efficiency_percent"] <= 105:
            raise RuntimeError("OPENEMS_RESULT_INVALID: implausible radiation efficiency")


def patch_dimensions(project: OpenEMSProject) -> dict[str, float]:
    """Extract build dimensions from a microstrip patch OpenEMSProject."""
    if project.family != "patch":
        raise ValueError("Patch dimensions require a patch project")
    parts = {primitive.name: primitive for primitive in project.primitives}
    ground, substrate, patch = (
        parts["ground"],
        parts["substrate"],
        parts["patch"],
    )
    mats = {m.name: m for m in project.materials}
    sub_mat = mats[substrate.material]
    patch_len = patch.stop[0] - patch.start[0]
    return {
        "patch_length_mm": round(patch_len, 4),
        "patch_width_mm": round(patch.stop[1] - patch.start[1], 4),
        "substrate_height_mm": round(substrate.stop[2] - substrate.start[2], 4),
        "ground_length_mm": round(ground.stop[0] - ground.start[0], 4),
        "ground_width_mm": round(ground.stop[1] - ground.start[1], 4),
        "feed_offset_mm": round(project.port.start[0] - patch.start[0], 4),
        "relative_permittivity": float(sub_mat.epsilon_r),
        "loss_tangent": float(sub_mat.loss_tangent),
    }


def extract_openems_metrics(
    result: dict[str, object],
    target_frequency_hz: float,
    *,
    target_s11_db: float = -10.0,
) -> dict[str, object]:
    """Convert validated openEMS ``results.json`` output into canonical RF metrics."""
    freqs = list(result["frequency_hz"])  # type: ignore[arg-type]
    s11_curve = list(result["s11_db"])  # type: ignore[arg-type]
    z_re_curve = list(result["z_real_ohm"])  # type: ignore[arg-type]
    z_im_curve = list(result["z_imag_ohm"])  # type: ignore[arg-type]

    target_idx = min(
        range(len(freqs)), key=lambda i: abs(float(freqs[i]) - target_frequency_hz)
    )
    target_s11 = float(s11_curve[target_idx])
    best_freq_hz = float(result["best_frequency_hz"])  # type: ignore[arg-type]
    best_idx = min(
        range(len(freqs)), key=lambda i: abs(float(freqs[i]) - best_freq_hz)
    )
    res_s11 = float(result["best_s11_db"])  # type: ignore[arg-type]

    # Sampled -10 dB (or target_s11_db) impedance bandwidth around resonance and target
    target_band = sampled_s11_band(result, target_frequency_hz, threshold_db=target_s11_db)
    res_band = sampled_s11_band(result, best_freq_hz, threshold_db=target_s11_db)
    bw_mhz = (
        float(target_band["sampled_bandwidth_hz"]) / 1e6
        if target_band is not None
        else 0.0
    )
    res_bw_mhz = (
        float(res_band["sampled_bandwidth_hz"]) / 1e6
        if res_band is not None
        else 0.0
    )

    z_re = float(z_re_curve[target_idx])
    z_im = float(z_im_curve[target_idx])
    gamma = min(max(10.0 ** (res_s11 / 20.0), 0.0), 0.999999)
    vswr = (1.0 + gamma) / (1.0 - gamma)

    metrics: dict[str, object] = {
        "f_res_ghz": round(best_freq_hz / 1e9, 6),
        "best_frequency_hz": best_freq_hz,
        "s11_db": round(res_s11, 4),
        "target_s11_db_at_center": round(target_s11, 4),
        "best_s11_db": round(res_s11, 4),
        "z_real": round(z_re, 4),
        "z_imag": round(z_im, 4),
        "z_real_at_resonance": round(float(z_re_curve[best_idx]), 4),
        "z_imag_at_resonance": round(float(z_im_curve[best_idx]), 4),
        "vswr": round(vswr, 4),
        "bandwidth_mhz": round(bw_mhz, 3),
        "resonance_bandwidth_mhz": round(res_bw_mhz, 3),
        "sampled_band_at_target": target_band,
        "sampled_band_at_resonance": res_band,
        "frequency_hz": freqs,
        "s11_curve_db": s11_curve,
        "project_sha256": str(result.get("project_sha256", "")),
        "source_label": "OPENEMS_FDTD",
    }
    if "far_field" in result and isinstance(result["far_field"], dict):
        ff = result["far_field"]
        metrics["gain_dbi"] = ff.get("realized_gain_dbi")
        metrics["directivity_dbi"] = ff.get("directivity_dbi")
        metrics["efficiency_pct"] = ff.get("radiation_efficiency_percent")
    return metrics


def pifa_dimensions(project: OpenEMSProject) -> dict[str, float]:
    """Extract build dimensions from the exact simulated PIFA geometry."""
    if project.family != "pifa":
        raise ValueError("PIFA dimensions require a PIFA project")
    parts = {primitive.name: primitive for primitive in project.primitives}
    ground, radiator, short = (parts[name] for name in ("ground", "radiator", "short"))
    return {
        "radiator_length_mm": radiator.stop[0] - radiator.start[0],
        "radiator_width_mm": radiator.stop[1] - radiator.start[1],
        "radiator_height_mm": radiator.start[2] - ground.start[2],
        "ground_length_mm": ground.stop[0] - ground.start[0],
        "ground_width_mm": ground.stop[1] - ground.start[1],
        "short_wall_width_mm": short.stop[0] - short.start[0],
        "feed_distance_from_short_edge_mm": project.port.start[0] - short.start[0],
        "feed_clearance_from_short_wall_mm": project.port.start[0] - short.stop[0],
    }


def pifa_search_parameters(project: OpenEMSProject) -> tuple[float, float]:
    """Recover the two bounded search controls from exact PIFA geometry."""
    if project.family != "pifa":
        raise ValueError("PIFA search parameters require a PIFA project")
    center_hz = (project.frequency_min_hz + project.frequency_max_hz) / 2
    reference_length = 0.64 * (C0 / center_hz * 1000 / 4)
    dimensions = pifa_dimensions(project)
    length = dimensions["radiator_length_mm"]
    return (
        round(length / reference_length, 4),
        round(dimensions["feed_distance_from_short_edge_mm"] / length, 4),
    )


def sampled_s11_band(
    result: dict[str, object], target_frequency_hz: float, threshold_db: float = -10.0
) -> dict[str, object] | None:
    """Report the contiguous sampled match band containing the target frequency."""
    if not math.isfinite(target_frequency_hz) or target_frequency_hz <= 0:
        raise ValueError("target_frequency_hz must be positive and finite")
    if not math.isfinite(threshold_db):
        raise ValueError("threshold_db must be finite")
    frequency = result["frequency_hz"]
    s11 = result["s11_db"]
    if not frequency or not frequency[0] <= target_frequency_hz <= frequency[-1]:
        raise ValueError("target_frequency_hz must lie within the sampled sweep")
    center = min(range(len(frequency)), key=lambda i: abs(frequency[i] - target_frequency_hz))
    if s11[center] > threshold_db:
        return None
    low = high = center
    while low > 0 and s11[low - 1] <= threshold_db:
        low -= 1
    while high < len(frequency) - 1 and s11[high + 1] <= threshold_db:
        high += 1
    width = frequency[high] - frequency[low]
    return {
        "threshold_db": threshold_db,
        "sampled_lower_hz": frequency[low],
        "sampled_upper_hz": frequency[high],
        "sampled_bandwidth_hz": width,
        "fractional_percent": 100 * width / target_frequency_hz,
        "lower_edge_outside_sweep": low == 0,
        "upper_edge_outside_sweep": high == len(frequency) - 1,
    }


def _search_pifa_unlocked(
    center_frequency_hz: float,
    output_dir: str | Path,
    *,
    length_scales: tuple[float, ...] = (1.4, 1.2, 1.0),
    feed_fractions: tuple[float, ...] = (0.10, 0.22, 0.4),
    target_s11_db: float = -10.0,
    max_runs: int = 9,
    timeout_seconds: int = 600,
    mesh_refinement_factor: float = 1.5,
    on_candidate: Callable[[dict[str, object]], None] | None = None,
) -> dict[str, object]:
    """Resume a bounded grid search, ranking only validated FDTD results."""
    if not length_scales or not feed_fractions:
        raise ValueError("length_scales and feed_fractions cannot be empty")
    if not 1 <= max_runs <= 25:
        raise ValueError("max_runs must be between 1 and 25")
    if not math.isfinite(target_s11_db) or target_s11_db >= 0:
        raise ValueError("target_s11_db must be finite and negative")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    root = Path(output_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    candidates: list[dict[str, object]] = []
    real_runs = 0
    queue = deque((length_scale, feed_fraction) for length_scale in length_scales for feed_fraction in feed_fractions)
    queued = set(queue)
    evaluated: set[tuple[float, float]] = set()
    while queue:
            length_scale, feed_fraction = queue.popleft()
            queued.discard((length_scale, feed_fraction))
            if (length_scale, feed_fraction) in evaluated:
                continue
            evaluated.add((length_scale, feed_fraction))
            project = build_project(
                "pifa", center_frequency_hz,
                pifa_length_scale=length_scale,
                pifa_feed_fraction=feed_fraction,
                mesh_refinement_factor=mesh_refinement_factor,
            )
            label = f"candidate_{project.canonical_sha256[:12]}"
            candidate_dir = root / label
            write_project(project, candidate_dir)
            result_path = candidate_dir / "results.json"
            result = None
            if result_path.is_file():
                try:
                    cached = json.loads(result_path.read_text(encoding="utf-8"))
                    validate_result(cached, project)
                except (RuntimeError, ValueError, TypeError):
                    pass
                else:
                    result = cached
            if result is None:
                if real_runs >= max_runs:
                    break
                result = execute_project(candidate_dir, timeout_seconds=timeout_seconds)["result"]
                real_runs += 1
            frequency = result["frequency_hz"]
            center_index = min(
                range(len(frequency)),
                key=lambda index: abs(frequency[index] - center_frequency_hz),
            )
            candidate = {
                "length_scale": length_scale,
                "feed_fraction": feed_fraction,
                "project_sha256": project.canonical_sha256,
                "results": str(result_path),
                "center_s11_db": result["s11_db"][center_index],
                "center_z_real_ohm": result["z_real_ohm"][center_index],
                "center_z_imag_ohm": result["z_imag_ohm"][center_index],
                "best_band_s11_db": result["best_s11_db"],
                "best_band_frequency_hz": result["best_frequency_hz"],
                "meets_target": result["s11_db"][center_index] <= target_s11_db,
                "dimensions_mm": pifa_dimensions(project),
            }
            candidates.append(candidate)
            best = min(candidates, key=lambda item: item["center_s11_db"])
            summary = {
                "source": "OPENEMS_FDTD",
                "status": "TARGET_MET" if best["meets_target"] else "TARGET_UNMET",
                "target_frequency_hz": center_frequency_hz,
                "target_s11_db": target_s11_db,
                "mesh_refinement_factor": mesh_refinement_factor,
                "real_runs_this_call": real_runs,
                "evaluated_candidates": len(candidates),
                "best": best,
                "candidates": candidates.copy(),
            }
            pending = root / "search_summary.pending.json"
            pending.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            pending.replace(root / "search_summary.json")
            if on_candidate is not None:
                on_candidate(candidate)
            if best["meets_target"]:
                return summary
            best_frequency = result["best_frequency_hz"]
            if (
                result["best_s11_db"] <= target_s11_db
                and project.frequency_min_hz < best_frequency < project.frequency_max_hz
                and abs(best_frequency - center_frequency_hz) >= 2e6
            ):
                # First-order resonance scaling: f is approximately inverse to length.
                corrected = round(length_scale * best_frequency / center_frequency_hz, 4)
                proposal = (corrected, feed_fraction)
                if (
                    0.6 <= corrected <= 1.6
                    and proposal not in evaluated
                    and proposal not in queued
                ):
                    queue.appendleft(proposal)
                    queued.add(proposal)
    return summary


def search_pifa(
    center_frequency_hz: float,
    output_dir: str | Path,
    *,
    length_scales: tuple[float, ...] = (1.4, 1.2, 1.0),
    feed_fractions: tuple[float, ...] = (0.10, 0.22, 0.4),
    target_s11_db: float = -10.0,
    max_runs: int = 9,
    timeout_seconds: int = 600,
    mesh_refinement_factor: float = 1.5,
    on_candidate: Callable[[dict[str, object]], None] | None = None,
) -> dict[str, object]:
    """Serialize searches in one directory so candidates cannot race."""
    root = Path(output_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".search.lock").open("a+b") as lock_file:
        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"0")
            lock_file.flush()
        lock_file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("PIFA_SEARCH_ALREADY_RUNNING") from exc
        try:
            return _search_pifa_unlocked(
                center_frequency_hz, root,
                length_scales=length_scales,
                feed_fractions=feed_fractions,
                target_s11_db=target_s11_db,
                max_runs=max_runs,
                timeout_seconds=timeout_seconds,
                mesh_refinement_factor=mesh_refinement_factor,
                on_candidate=on_candidate,
            )
        finally:
            lock_file.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _mesh_step_mm(project: OpenEMSProject) -> float:
    sx, sy, sz = project.simulation_box_mm
    return min(project.mesh_max_mm, sx / 20.0, sy / 20.0, sz / 20.0) / project.mesh_refinement_factor


def _project_with_mesh_factor(project: OpenEMSProject, factor: float) -> OpenEMSProject:
    updated = OpenEMSProject.model_validate({
        **project.model_dump(mode="python"),
        "mesh_refinement_factor": float(factor),
    })
    invariant_fields = (
        "family", "frequency_min_hz", "frequency_max_hz", "unit_m",
        "boundary", "mesh_max_mm", "simulation_box_mm", "materials",
        "primitives", "port", "nf2ff", "solver_recipe_version",
    )
    for field in invariant_fields:
        if getattr(updated, field) != getattr(project, field):
            raise RuntimeError(f"mesh variant modified invariant field: {field}")
    return updated


def _summarize_mesh_run(
    label: str,
    project: OpenEMSProject,
    mesh_dir: Path,
    result: dict[str, object],
    *,
    target_frequency_hz: float,
    target_s11_db: float,
    solver_metrics: dict[str, object] | None = None,
    wall_time_s: float | None = None,
    reused_existing: bool = False,
) -> dict[str, object]:
    log_path = mesh_dir / "solver.log"
    if solver_metrics is None and log_path.is_file():
        solver_metrics = parse_solver_log(log_path.read_text(encoding="utf-8", errors="replace"))
    parsed_log = solver_metrics or {}
    rf = extract_openems_metrics(result, target_frequency_hz, target_s11_db=target_s11_db)
    z_re = float(rf["z_real"])
    z_im = float(rf["z_imag"])
    z_re_res = float(rf["z_real_at_resonance"])
    z_im_res = float(rf["z_imag_at_resonance"])
    return {
        "label": label,
        "status": "COMPLETED",
        "mesh_refinement_factor": round(float(project.mesh_refinement_factor), 4),
        "mesh_step_mm": round(_mesh_step_mm(project), 6),
        "project_sha256": project.canonical_sha256,
        "reused_existing": reused_existing,
        "grid_dimensions": parsed_log.get("grid_dimensions"),
        "cell_count": parsed_log.get("cell_count"),
        "timestep_s": parsed_log.get("timestep_s"),
        "timesteps_executed": parsed_log.get("timesteps_executed"),
        "energy_decay_db": parsed_log.get("energy_decay_db"),
        "solver_converged": parsed_log.get("converged") if parsed_log else None,
        "solver_runtime_s": parsed_log.get("solver_runtime_s"),
        "speed_mcells_per_s": parsed_log.get("speed_mcells_per_s"),
        "wall_time_s": wall_time_s,
        "f_res_ghz": rf["f_res_ghz"],
        "best_frequency_hz": rf["best_frequency_hz"],
        "best_s11_db": rf["best_s11_db"],
        "s11_at_target_db": rf["target_s11_db_at_center"],
        "bandwidth_mhz": rf["bandwidth_mhz"],
        "resonance_bandwidth_mhz": rf["resonance_bandwidth_mhz"],
        "z_real": z_re,
        "z_imag": z_im,
        "z_real_at_resonance": z_re_res,
        "z_imag_at_resonance": z_im_res,
        "vswr": rf["vswr"],
        "target_s11_met": bool(float(rf["target_s11_db_at_center"]) <= target_s11_db),
        "best_s11_met": bool(float(rf["best_s11_db"]) <= target_s11_db),
        "artifacts": {
            "project_dir": str(mesh_dir),
            "plan": str(mesh_dir / "openems_plan.json"),
            "script": str(mesh_dir / "run_openems.py"),
            "results": str(mesh_dir / "results.json"),
            "solver_log": str(log_path) if log_path.is_file() else None,
        },
    }


def _compare_mesh_pair(
    coarse: dict[str, object],
    fine: dict[str, object],
    *,
    tolerances: dict[str, float],
    factor_key: str = "mesh_refinement_factor",
) -> dict[str, object]:
    signed_freq_mhz = round((float(fine["f_res_ghz"]) - float(coarse["f_res_ghz"])) * 1000.0, 4)
    freq_shift_mhz = round(abs(signed_freq_mhz), 4)
    signed_best_s11_db = round(float(fine["best_s11_db"]) - float(coarse["best_s11_db"]), 4)
    best_s11_delta_db = round(abs(signed_best_s11_db), 4)
    signed_target_s11_db = round(float(fine["s11_at_target_db"]) - float(coarse["s11_at_target_db"]), 4)
    target_s11_delta_db = round(abs(signed_target_s11_db), 4)
    impedance_delta_ohm = round(
        abs(complex(
            float(fine["z_real"]) - float(coarse["z_real"]),
            float(fine["z_imag"]) - float(coarse["z_imag"]),
        )),
        4,
    )
    resonance_impedance_delta_ohm = round(
        abs(complex(
            float(fine["z_real_at_resonance"]) - float(coarse["z_real_at_resonance"]),
            float(fine["z_imag_at_resonance"]) - float(coarse["z_imag_at_resonance"]),
        )),
        4,
    )
    signed_vswr = round(float(fine["vswr"]) - float(coarse["vswr"]), 4)
    vswr_delta = round(abs(signed_vswr), 4)

    bw_a = float(coarse.get("bandwidth_mhz") or 0.0)
    bw_b = float(fine.get("bandwidth_mhz") or 0.0)
    bandwidth_delta_mhz = round(abs(bw_b - bw_a), 3) if bw_a > 0.0 and bw_b > 0.0 else None

    rbw_a = float(coarse.get("resonance_bandwidth_mhz") or 0.0)
    rbw_b = float(fine.get("resonance_bandwidth_mhz") or 0.0)
    res_bandwidth_delta_mhz = round(abs(rbw_b - rbw_a), 3) if rbw_a > 0.0 and rbw_b > 0.0 else None

    checks = {
        "freq_shift": freq_shift_mhz <= tolerances["freq_tolerance_mhz"],
        "s11_at_target": target_s11_delta_db <= tolerances["s11_tolerance_db"],
        "s11_at_resonance": best_s11_delta_db <= tolerances["s11_res_tolerance_db"],
        "impedance_at_target": impedance_delta_ohm <= tolerances["impedance_tolerance_ohm"],
        "vswr": vswr_delta <= tolerances["vswr_tolerance"],
    }
    if bandwidth_delta_mhz is not None:
        checks["bandwidth"] = bandwidth_delta_mhz <= tolerances["bandwidth_tolerance_mhz"]
    failed_checks = [name for name, ok in checks.items() if not ok]

    return {
        "from_label": coarse["label"],
        "to_label": fine["label"],
        "from_factor": coarse[factor_key],
        "to_factor": fine[factor_key],
        "freq_shift_mhz": freq_shift_mhz,
        "signed_freq_shift_mhz": signed_freq_mhz,
        "best_s11_delta_db": best_s11_delta_db,
        "signed_best_s11_delta_db": signed_best_s11_db,
        "s11_delta_db": target_s11_delta_db,
        "signed_target_s11_delta_db": signed_target_s11_db,
        "impedance_delta_ohm": impedance_delta_ohm,
        "resonance_impedance_delta_ohm": resonance_impedance_delta_ohm,
        "vswr_delta": vswr_delta,
        "signed_vswr_delta": signed_vswr,
        "bandwidth_delta_mhz": bandwidth_delta_mhz,
        "resonance_bandwidth_delta_mhz": res_bandwidth_delta_mhz,
        "checks": checks,
        "failed_checks": failed_checks,
        "within_all_tolerances": not failed_checks,
    }


def _render_mesh_convergence_markdown(report: dict[str, object]) -> str:
    lines = [
        "# Prompt2CST openEMS Mesh Convergence Report",
        "",
        f"- **Status:** `{report['status']}`",
        f"- **Source Provenance:** `{report['source']}`",
        f"- **Target Frequency:** `{float(report['center_frequency_hz']) / 1e9:.4f} GHz`",
        f"- **Geometry Invariant:** `{report.get('geometry_invariant', True)}`",
        f"- **Assessment Basis:** `{report.get('assessment_basis', 'pairwise')}`",
    ]
    tolerances = report.get("tolerances")
    if isinstance(tolerances, dict):
        lines.append(
            "- **Tolerances:** "
            f"`|df_res| <= {tolerances.get('freq_tolerance_mhz')} MHz`, "
            f"`|dS11@res| <= {tolerances.get('s11_res_tolerance_db')} dB`, "
            f"`|dS11@target| <= {tolerances.get('s11_tolerance_db')} dB`, "
            f"`|dZ@target| <= {tolerances.get('impedance_tolerance_ohm')} ohm`, "
            f"`|dVSWR| <= {tolerances.get('vswr_tolerance')}`, "
            f"`|dBW| <= {tolerances.get('bandwidth_tolerance_mhz')} MHz`"
        )
    meshes = report.get("meshes") or []
    if isinstance(meshes, list) and meshes:
        lines.extend([
            "",
            "## Mesh Configurations and Solver Results",
            "",
            "| Mesh | Factor | Step (mm) | Grid | Cells | Timesteps | Decay (dB) | Solver Time (s) | f_res (GHz) | S11@res (dB) | S11@target (dB) | BW (MHz) | Zin@target (ohm) | VSWR | Status |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for m in meshes:
            if m.get("status") != "COMPLETED":
                lines.append(
                    f"| {m.get('label')} | {m.get('mesh_refinement_factor')} | {m.get('mesh_step_mm')} | "
                    f"- | - | - | - | - | - | - | - | - | - | - | `{m.get('status')}` |"
                )
                continue
            grid = "x".join(str(v) for v in m["grid_dimensions"]) if m.get("grid_dimensions") else "-"
            cells = m.get("cell_count") if m.get("cell_count") is not None else "-"
            ts = m.get("timesteps_executed") if m.get("timesteps_executed") is not None else "-"
            decay = f"{m['energy_decay_db']:.2f}" if m.get("energy_decay_db") is not None else "-"
            rt = (
                f"{m['solver_runtime_s']:.2f}"
                if m.get("solver_runtime_s") is not None
                else (f"{m['wall_time_s']:.2f}" if m.get("wall_time_s") is not None else "-")
            )
            zin = f"{float(m['z_real']):.2f}{float(m['z_imag']):+.2f}j"
            lines.append(
                f"| {m['label']} | {m['mesh_refinement_factor']} | {m['mesh_step_mm']:.4f} | "
                f"{grid} | {cells} | {ts} | {decay} | {rt} | "
                f"{float(m['f_res_ghz']):.5f} | {float(m['best_s11_db']):.4f} | "
                f"{float(m['s11_at_target_db']):.4f} | {float(m['bandwidth_mhz']):.2f} | "
                f"{zin} | {float(m['vswr']):.4f} | `{m['status']}` |"
            )
    comparisons = report.get("comparisons") or []
    if isinstance(comparisons, list) and comparisons:
        lines.extend([
            "",
            "## Mesh Refinement Differences",
            "",
            "| Transition | df_res (MHz) | dS11@res (dB) | dS11@target (dB) | dBW (MHz) | |dZ| (ohm) | dVSWR | Within Tolerances | Failed Checks |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for c in comparisons:
            bw = f"{c['bandwidth_delta_mhz']:.2f}" if c.get("bandwidth_delta_mhz") is not None else "n/a"
            failed = ", ".join(c.get("failed_checks") or []) or "none"
            lines.append(
                f"| {c['from_label']} -> {c['to_label']} | {c['freq_shift_mhz']:.3f} ({c['signed_freq_shift_mhz']:+.3f}) | "
                f"{c['best_s11_delta_db']:.3f} | {c['s11_delta_db']:.3f} | {bw} | "
                f"{c['impedance_delta_ohm']:.3f} | {c['vswr_delta']:.3f} | "
                f"`{c['within_all_tolerances']}` | {failed} |"
            )
    failed_checks = report.get("failed_checks") or []
    lines.extend([
        "",
        "## Conclusion",
        "",
        f"- **Summary:** {report.get('summary', report['status'])}",
    ])
    if failed_checks:
        lines.append(f"- **Failed Checks:** `{', '.join(str(x) for x in failed_checks)}`")
    if isinstance(meshes, list) and meshes:
        lines.append("")
        lines.append("### Raw Solver Output Paths")
        for m in meshes:
            art = m.get("artifacts") or {}
            lines.append(f"- `{m.get('label')}`: `{art.get('project_dir')}`")
    return "\n".join(lines) + "\n"


def _write_mesh_reports(root: Path, report: dict[str, object]) -> None:
    json_path = root / "mesh_convergence.json"
    md_path = root / "mesh_convergence_report.md"
    report.setdefault("report_json", str(json_path))
    report.setdefault("report_markdown", str(md_path))
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_mesh_convergence_markdown(report), encoding="utf-8")


def _mesh_labels(factors: list[float]) -> list[str]:
    if len(factors) == 3:
        return ["coarse", "medium", "fine"]
    if len(factors) == 2:
        return ["baseline", "refined"]
    return [f"mesh_{idx + 1}" for idx in range(len(factors))]


def verify_mesh_convergence(
    project_dir: str | Path,
    *,
    refinement_factor: float = 1.5,
    factors: tuple[float, ...] | list[float] | None = None,
    output_dir: str | Path | None = None,
    target_frequency_hz: float | None = None,
    target_s11_db: float = -10.0,
    timeout_seconds: int = 1200,
    s11_tolerance_db: float = 1.0,
    s11_res_tolerance_db: float = 1.5,
    freq_tolerance_mhz: float = 10.0,
    impedance_tolerance_ohm: float = 10.0,
    vswr_tolerance: float = 0.25,
    bandwidth_tolerance_mhz: float = 10.0,
    reuse_existing: bool = True,
) -> dict[str, object]:
    """Run and compare one or multiple FDTD mesh resolutions for the same design."""
    root = Path(project_dir).resolve()
    plan_path = root / "openems_plan.json"
    if not plan_path.is_file():
        raise FileNotFoundError("generated openEMS plan is required")
    project = OpenEMSProject.model_validate_json(plan_path.read_text(encoding="utf-8"))
    center_hz = (
        float(target_frequency_hz)
        if target_frequency_hz is not None
        else (project.frequency_min_hz + project.frequency_max_hz) / 2.0
    )
    tolerances = {
        "freq_tolerance_mhz": float(freq_tolerance_mhz),
        "s11_tolerance_db": float(s11_tolerance_db),
        "s11_res_tolerance_db": float(s11_res_tolerance_db),
        "impedance_tolerance_ohm": float(impedance_tolerance_ohm),
        "vswr_tolerance": float(vswr_tolerance),
        "bandwidth_tolerance_mhz": float(bandwidth_tolerance_mhz),
    }

    if factors is not None:
        factor_list = [float(f) for f in factors]
        if len(factor_list) < 2:
            raise ValueError("factors must contain at least two distinct mesh refinement factors")
        if any(not 0.5 <= f <= 3.0 for f in factor_list):
            raise ValueError("all mesh factors must be between 0.5 and 3.0")
        if any(b <= a for a, b in zip(factor_list, factor_list[1:])):
            raise ValueError("factors must be strictly increasing from coarse to fine")

        study_root = Path(output_dir).resolve() if output_dir is not None else root / "mesh_study"
        study_root.mkdir(parents=True, exist_ok=True)
        labels = _mesh_labels(factor_list)
        meshes: list[dict[str, object]] = []
        real_runs = 0
        had_timeout = False
        had_failure = False

        for idx, (label, factor) in enumerate(zip(labels, factor_list), start=1):
            variant = _project_with_mesh_factor(project, factor)
            mesh_dir = study_root / f"{idx:02d}_{label}_factor_{factor:.2f}"
            write_project(variant, mesh_dir)
            result_path = mesh_dir / "results.json"
            cached_result = None
            if reuse_existing and result_path.is_file():
                try:
                    candidate = json.loads(result_path.read_text(encoding="utf-8"))
                    validate_result(candidate, variant)
                except (RuntimeError, ValueError, TypeError, json.JSONDecodeError):
                    pass
                else:
                    cached_result = candidate

            if cached_result is not None:
                meshes.append(
                    _summarize_mesh_run(
                        label, variant, mesh_dir, cached_result,
                        target_frequency_hz=center_hz, target_s11_db=target_s11_db,
                        reused_existing=True,
                    )
                )
                continue

            try:
                exec_out = execute_project(mesh_dir, timeout_seconds=timeout_seconds)
            except subprocess.TimeoutExpired:
                real_runs += 1
                had_timeout = True
                meshes.append({
                    "label": label,
                    "status": "INCONCLUSIVE_TIMEOUT",
                    "mesh_refinement_factor": round(factor, 4),
                    "mesh_step_mm": round(_mesh_step_mm(variant), 6),
                    "project_sha256": variant.canonical_sha256,
                    "error": f"openEMS timed out after {timeout_seconds}s",
                    "artifacts": {
                        "project_dir": str(mesh_dir),
                        "plan": str(mesh_dir / "openems_plan.json"),
                        "script": str(mesh_dir / "run_openems.py"),
                        "results": None,
                        "solver_log": str(mesh_dir / "solver.log") if (mesh_dir / "solver.log").is_file() else None,
                    },
                })
            except (RuntimeError, ValueError, OSError) as exc:
                real_runs += 1
                had_failure = True
                meshes.append({
                    "label": label,
                    "status": "FAILED",
                    "mesh_refinement_factor": round(factor, 4),
                    "mesh_step_mm": round(_mesh_step_mm(variant), 6),
                    "project_sha256": variant.canonical_sha256,
                    "error": f"{type(exc).__name__}: {exc}",
                    "artifacts": {
                        "project_dir": str(mesh_dir),
                        "plan": str(mesh_dir / "openems_plan.json"),
                        "script": str(mesh_dir / "run_openems.py"),
                        "results": str(result_path) if result_path.is_file() else None,
                        "solver_log": str(mesh_dir / "solver.log") if (mesh_dir / "solver.log").is_file() else None,
                    },
                })
            else:
                real_runs += 1
                meshes.append(
                    _summarize_mesh_run(
                        label, variant, mesh_dir, exec_out["result"],
                        target_frequency_hz=center_hz, target_s11_db=target_s11_db,
                        solver_metrics=exec_out.get("solver_metrics"),
                        wall_time_s=exec_out.get("wall_time_s"),
                        reused_existing=False,
                    )
                )

        completed = [m for m in meshes if m.get("status") == "COMPLETED"]
        comparisons: list[dict[str, object]] = []
        for idx in range(len(meshes) - 1):
            if meshes[idx].get("status") == "COMPLETED" and meshes[idx + 1].get("status") == "COMPLETED":
                comparisons.append(_compare_mesh_pair(meshes[idx], meshes[idx + 1], tolerances=tolerances))
        if len(meshes) >= 3 and meshes[0].get("status") == "COMPLETED" and meshes[-1].get("status") == "COMPLETED":
            span = _compare_mesh_pair(meshes[0], meshes[-1], tolerances=tolerances)
            span["span_comparison"] = True
            comparisons.append(span)

        adjacent = [c for c in comparisons if not c.get("span_comparison")]
        failed_checks: list[str] = []
        if had_failure:
            status = "FAILED"
            failed_checks.append("solver_execution")
            summary = "One or more mesh resolutions failed to solve cleanly; results are not converged."
        elif had_timeout or len(completed) < len(meshes):
            status = "INCONCLUSIVE_TIMEOUT"
            failed_checks.append("solver_timeout")
            summary = "One or more mesh resolutions timed out; convergence is inconclusive."
        else:
            finest_pair = adjacent[-1]
            failed_checks.extend(finest_pair["failed_checks"])
            med_mesh, fine_mesh = completed[-2], completed[-1]
            if med_mesh["solver_converged"] is False or fine_mesh["solver_converged"] is False:
                failed_checks.append("fdtd_energy_decay")
            if med_mesh["best_s11_met"] != fine_mesh["best_s11_met"]:
                failed_checks.append("target_s11_pass_flip")
            if not failed_checks:
                status = "CONVERGED"
                summary = (
                    f"Finest transition ({finest_pair['from_label']} -> {finest_pair['to_label']}) "
                    f"is within all configured tolerances: |df_res|={finest_pair['freq_shift_mhz']} MHz, "
                    f"|dS11@res|={finest_pair['best_s11_delta_db']} dB, "
                    f"|dS11@target|={finest_pair['s11_delta_db']} dB, "
                    f"|dZ|={finest_pair['impedance_delta_ohm']} ohm."
                )
            else:
                status = "NOT_CONVERGED"
                summary = (
                    f"Finest transition ({finest_pair['from_label']} -> {finest_pair['to_label']}) "
                    f"exceeded tolerances ({', '.join(failed_checks)}); unresolved mesh sensitivity remains."
                )

        report: dict[str, object] = {
            "source": "OPENEMS_FDTD",
            "mode": "multi_mesh_study",
            "status": status,
            "real_runs_this_call": real_runs,
            "center_frequency_hz": center_hz,
            "target_s11_db": float(target_s11_db),
            "source_project_dir": str(root),
            "study_dir": str(study_root),
            "geometry_invariant": True,
            "factors": factor_list,
            "tolerances": tolerances,
            "assessment_basis": f"finest adjacent step ({labels[-2]} -> {labels[-1]})",
            "meshes": meshes,
            "comparisons": comparisons,
            "failed_checks": failed_checks,
            "summary": summary,
        }
        _write_mesh_reports(study_root, report)
        return report

    if not 1.0 < refinement_factor <= 3.0:
        raise ValueError("refinement_factor must be greater than 1 and at most 3")
    if project.mesh_refinement_factor * refinement_factor > 3.0:
        raise ValueError("combined mesh refinement exceeds 3.0")
    baseline_path = root / "results.json"
    baseline = None
    baseline_exec: dict[str, object] | None = None
    real_runs = 0
    if baseline_path.is_file():
        try:
            cached = json.loads(baseline_path.read_text(encoding="utf-8"))
            validate_result(cached, project)
        except (RuntimeError, ValueError, TypeError):
            pass
        else:
            baseline = cached
    if baseline is None:
        baseline_exec = execute_project(root, timeout_seconds=timeout_seconds)
        baseline = baseline_exec["result"]
        real_runs += 1
    refined = _project_with_mesh_factor(project, project.mesh_refinement_factor * refinement_factor)
    refined_dir = root / f"mesh_refined_{refinement_factor:.2f}"
    write_project(refined, refined_dir)
    refined_path = refined_dir / "results.json"
    refined_result = None
    refined_exec: dict[str, object] | None = None
    if refined_path.is_file():
        try:
            cached = json.loads(refined_path.read_text(encoding="utf-8"))
            validate_result(cached, refined)
        except (RuntimeError, ValueError, TypeError):
            pass
        else:
            refined_result = cached
    if refined_result is None:
        try:
            refined_exec = execute_project(refined_dir, timeout_seconds=timeout_seconds)
            refined_result = refined_exec["result"]
        except subprocess.TimeoutExpired:
            report = {
                "source": "OPENEMS_FDTD",
                "real_runs_this_call": real_runs + 1,
                "status": "INCONCLUSIVE_TIMEOUT",
                "center_frequency_hz": center_hz,
                "baseline_project_sha256": project.canonical_sha256,
                "refined_project_sha256": refined.canonical_sha256,
                "baseline_results": str(baseline_path),
                "refined_results": None,
                "timeout_seconds": timeout_seconds,
                "geometry_invariant": True,
                "summary": f"Refined mesh timed out after {timeout_seconds}s.",
            }
            _write_mesh_reports(root, report)
            return report
        real_runs += 1

    baseline_index = min(range(501), key=lambda i: abs(baseline["frequency_hz"][i] - center_hz))
    refined_index = min(range(501), key=lambda i: abs(refined_result["frequency_hz"][i] - center_hz))
    s11_delta = abs(baseline["s11_db"][baseline_index] - refined_result["s11_db"][refined_index])
    impedance_delta = abs(complex(
        baseline["z_real_ohm"][baseline_index] - refined_result["z_real_ohm"][refined_index],
        baseline["z_imag_ohm"][baseline_index] - refined_result["z_imag_ohm"][refined_index],
    ))
    base_summary = _summarize_mesh_run(
        "baseline", project, root, baseline,
        target_frequency_hz=center_hz, target_s11_db=target_s11_db,
        solver_metrics=baseline_exec.get("solver_metrics") if baseline_exec else None,
        wall_time_s=baseline_exec.get("wall_time_s") if baseline_exec else None,
        reused_existing=baseline_exec is None,
    )
    ref_summary = _summarize_mesh_run(
        "refined", refined, refined_dir, refined_result,
        target_frequency_hz=center_hz, target_s11_db=target_s11_db,
        solver_metrics=refined_exec.get("solver_metrics") if refined_exec else None,
        wall_time_s=refined_exec.get("wall_time_s") if refined_exec else None,
        reused_existing=refined_exec is None,
    )
    pair = _compare_mesh_pair(base_summary, ref_summary, tolerances=tolerances)
    converged = s11_delta <= s11_tolerance_db and impedance_delta <= impedance_tolerance_ohm
    report = {
        "source": "OPENEMS_FDTD",
        "mode": "two_mesh_check",
        "real_runs_this_call": real_runs,
        "status": "CONVERGED" if converged else "NOT_CONVERGED",
        "center_frequency_hz": center_hz,
        "geometry_invariant": True,
        "baseline_project_sha256": project.canonical_sha256,
        "refined_project_sha256": refined.canonical_sha256,
        "baseline_results": str(baseline_path),
        "refined_results": str(refined_path),
        "baseline_s11_db": baseline["s11_db"][baseline_index],
        "refined_s11_db": refined_result["s11_db"][refined_index],
        "s11_delta_db": s11_delta,
        "impedance_delta_ohm": impedance_delta,
        "s11_tolerance_db": s11_tolerance_db,
        "impedance_tolerance_ohm": impedance_tolerance_ohm,
        "tolerances": tolerances,
        "meshes": [base_summary, ref_summary],
        "comparisons": [pair],
        "failed_checks": pair["failed_checks"],
        "summary": (
            f"Two-mesh comparison ({base_summary['mesh_refinement_factor']}x -> "
            f"{ref_summary['mesh_refinement_factor']}x): dS11@target={s11_delta:.3f} dB, "
            f"|dZ|={impedance_delta:.3f} ohm, df_res={pair['freq_shift_mhz']:.3f} MHz."
        ),
    }
    _write_mesh_reports(root, report)
    return report


def _effective_mesh_max_mm(project: OpenEMSProject) -> float:
    return min(
        project.mesh_max_mm,
        *(size / 20.0 for size in project.simulation_box_mm),
    )


def _domain_air_padding_mm(project: OpenEMSProject) -> list[float]:
    geometry_points = [
        point
        for primitive in project.primitives
        for point in (primitive.start, primitive.stop)
        if point is not None
    ]
    geometry_points.extend(
        point for primitive in project.primitives
        for point in (primitive.points or [])
    )
    geometry_points.extend((project.port.start, project.port.stop))
    paddings: list[float] = []
    for axis, box_size in enumerate(project.simulation_box_mm):
        occupied = max(abs(point[axis]) for point in geometry_points)
        occupied = max([occupied, *(
            abs(point[axis]) + primitive.radius_mm
            for primitive in project.primitives if primitive.kind == "cylinder"
            for point in (primitive.start, primitive.stop)
        )])
        padding = box_size / 2.0 - occupied
        if padding <= 0:
            raise ValueError("geometry must remain inside the simulation box")
        paddings.append(float(padding))
    return paddings


def _project_with_domain_factor(
    project: OpenEMSProject, padding_factor: float
) -> tuple[OpenEMSProject, list[float], float]:
    effective_mesh_max_mm = _effective_mesh_max_mm(project)
    base_paddings = _domain_air_padding_mm(project)
    if math.isclose(padding_factor, 1.0, rel_tol=0.0, abs_tol=1e-12):
        new_box = list(project.simulation_box_mm)
        new_paddings = base_paddings
    else:
        new_box = []
        new_paddings = []
        for axis, (box_size, base_pad) in enumerate(
            zip(project.simulation_box_mm, base_paddings)
        ):
            occupied = box_size / 2.0 - base_pad
            expanded_pad = padding_factor * base_pad
            new_paddings.append(expanded_pad)
            new_box.append(2.0 * (occupied + expanded_pad))

    updated = OpenEMSProject.model_validate({
        **project.model_dump(mode="python"),
        "simulation_box_mm": tuple(new_box),
        "mesh_max_mm": effective_mesh_max_mm,
    })
    invariant_fields = (
        "family", "frequency_min_hz", "frequency_max_hz", "unit_m",
        "boundary", "mesh_refinement_factor", "materials",
        "primitives", "port", "nf2ff", "solver_recipe_version",
    )
    for field in invariant_fields:
        if getattr(updated, field) != getattr(project, field):
            raise RuntimeError(f"domain variant modified invariant field: {field}")
    return updated, new_paddings, effective_mesh_max_mm


def _domain_labels(factors: list[float]) -> list[str]:
    labels: list[str] = []
    for idx, factor in enumerate(factors):
        if idx == 0 and math.isclose(factor, 1.0, rel_tol=0.0, abs_tol=1e-9):
            labels.append("baseline")
        else:
            labels.append(f"expanded_{factor:.2f}")
    return labels


def _render_domain_convergence_markdown(report: dict[str, object]) -> str:
    lines = [
        "# Prompt2CST openEMS Air-Domain / PML Convergence Report",
        "",
        f"- **Status:** `{report['status']}`",
        f"- **Source Provenance:** `{report['source']}`",
        f"- **Target Frequency:** `{float(report['center_frequency_hz']) / 1e9:.4f} GHz`",
        f"- **Geometry & Mesh Step Invariant:** `{report.get('geometry_invariant', True)}` (step=`{report.get('invariant_mesh_step_mm')}` mm, factor=`{report.get('mesh_refinement_factor')}`)",
        f"- **Cell Count Changed on Domain Expansion:** `{report.get('cell_count_changed_due_to_domain_expansion')}`",
        f"- **Assessment Basis:** `{report.get('assessment_basis', 'pairwise')}`",
    ]
    tolerances = report.get("tolerances")
    if isinstance(tolerances, dict):
        lines.append(
            "- **Tolerances:** "
            f"`|df_res| <= {tolerances.get('freq_tolerance_mhz')} MHz`, "
            f"`|dS11@res| <= {tolerances.get('s11_res_tolerance_db')} dB`, "
            f"`|dS11@target| <= {tolerances.get('s11_tolerance_db')} dB`, "
            f"`|dZ@target| <= {tolerances.get('impedance_tolerance_ohm')} ohm`, "
            f"`|dVSWR| <= {tolerances.get('vswr_tolerance')}`, "
            f"`|dBW| <= {tolerances.get('bandwidth_tolerance_mhz')} MHz`"
        )
    domains = report.get("domains") or []
    if isinstance(domains, list) and domains:
        lines.extend([
            "",
            "## Air-Domain Configurations and Solver Results",
            "",
            "| Domain | Factor | Box (mm) | Air Padding (mm) | Step (mm) | Grid | Cells (dCells) | Timesteps | Decay (dB) | Solver Time (s) | f_res (GHz) | S11@res (dB) | S11@target (dB) | BW (MHz) | Zin@target (ohm) | VSWR | Status |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for d in domains:
            box_str = "x".join(f"{float(v):.1f}" for v in d.get("simulation_box_mm", ())) or "-"
            pad_str = "x".join(f"{float(v):.1f}" for v in d.get("air_padding_mm", ())) or "-"
            if d.get("status") != "COMPLETED":
                lines.append(
                    f"| {d.get('label')} | {d.get('padding_factor')} | {box_str} | {pad_str} | {d.get('mesh_step_mm')} | "
                    f"- | - | - | - | - | - | - | - | - | - | - | `{d.get('status')}` |"
                )
                continue
            grid = "x".join(str(v) for v in d["grid_dimensions"]) if d.get("grid_dimensions") else "-"
            cells = d.get("cell_count")
            delta_c = d.get("cell_count_delta")
            if cells is not None and delta_c is not None:
                cells_str = f"{cells} ({delta_c:+d})"
            else:
                cells_str = str(cells) if cells is not None else "-"
            ts = d.get("timesteps_executed") if d.get("timesteps_executed") is not None else "-"
            decay = f"{d['energy_decay_db']:.2f}" if d.get("energy_decay_db") is not None else "-"
            rt = (
                f"{d['solver_runtime_s']:.2f}"
                if d.get("solver_runtime_s") is not None
                else (f"{d['wall_time_s']:.2f}" if d.get("wall_time_s") is not None else "-")
            )
            zin = f"{float(d['z_real']):.2f}{float(d['z_imag']):+.2f}j"
            lines.append(
                f"| {d['label']} | {d['padding_factor']} | {box_str} | {pad_str} | {float(d['mesh_step_mm']):.4f} | "
                f"{grid} | {cells_str} | {ts} | {decay} | {rt} | "
                f"{float(d['f_res_ghz']):.5f} | {float(d['best_s11_db']):.4f} | "
                f"{float(d['s11_at_target_db']):.4f} | {float(d['bandwidth_mhz']):.2f} | "
                f"{zin} | {float(d['vswr']):.4f} | `{d['status']}` |"
            )
    comparisons = report.get("comparisons") or []
    if isinstance(comparisons, list) and comparisons:
        lines.extend([
            "",
            "## Air-Domain Expansion Differences",
            "",
            "| Transition | df_res (MHz) | dS11@res (dB) | dS11@target (dB) | dBW (MHz) | |dZ| (ohm) | dVSWR | Within Tolerances | Failed Checks |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for c in comparisons:
            bw = f"{c['bandwidth_delta_mhz']:.2f}" if c.get("bandwidth_delta_mhz") is not None else "n/a"
            failed = ", ".join(c.get("failed_checks") or []) or "none"
            lines.append(
                f"| {c['from_label']} -> {c['to_label']} | {c['freq_shift_mhz']:.3f} ({c['signed_freq_shift_mhz']:+.3f}) | "
                f"{c['best_s11_delta_db']:.3f} | {c['s11_delta_db']:.3f} | {bw} | "
                f"{c['impedance_delta_ohm']:.3f} | {c['vswr_delta']:.3f} | "
                f"`{c['within_all_tolerances']}` | {failed} |"
            )
    failed_checks = report.get("failed_checks") or []
    lines.extend([
        "",
        "## Conclusion",
        "",
        f"- **Summary:** {report.get('summary', report['status'])}",
    ])
    if failed_checks:
        lines.append(f"- **Failed Checks:** `{', '.join(str(x) for x in failed_checks)}`")
    if isinstance(domains, list) and domains:
        lines.append("")
        lines.append("### Raw Solver Output Paths")
        for d in domains:
            art = d.get("artifacts") or {}
            lines.append(f"- `{d.get('label')}`: `{art.get('project_dir')}`")
    return "\n".join(lines) + "\n"


def _write_domain_reports(root: Path, report: dict[str, object]) -> None:
    json_path = root / "domain_convergence.json"
    md_path = root / "domain_convergence_report.md"
    report.setdefault("report_json", str(json_path))
    report.setdefault("report_markdown", str(md_path))
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_domain_convergence_markdown(report), encoding="utf-8")


def verify_domain_convergence(
    project_dir: str | Path,
    *,
    padding_factor: float = 1.25,
    factors: tuple[float, ...] | list[float] | None = None,
    output_dir: str | Path | None = None,
    target_frequency_hz: float | None = None,
    target_s11_db: float = -10.0,
    timeout_seconds: int = 1200,
    s11_tolerance_db: float = 1.0,
    s11_res_tolerance_db: float = 1.5,
    freq_tolerance_mhz: float = 10.0,
    impedance_tolerance_ohm: float = 10.0,
    vswr_tolerance: float = 0.25,
    bandwidth_tolerance_mhz: float = 10.0,
    reuse_existing: bool = True,
) -> dict[str, object]:
    """Move absorbing PML boundaries outward and compare real FDTD port metrics.

    Mesh step size, geometry, materials, ports, and frequency sweep remain
    fixed while the surrounding air padding grows by each domain factor.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    root = Path(project_dir).resolve()
    plan_path = root / "openems_plan.json"
    if not plan_path.is_file():
        raise FileNotFoundError("generated openEMS plan is required")
    project = OpenEMSProject.model_validate_json(plan_path.read_text(encoding="utf-8"))
    center_hz = (
        float(target_frequency_hz)
        if target_frequency_hz is not None
        else (project.frequency_min_hz + project.frequency_max_hz) / 2.0
    )
    tolerances = {
        "freq_tolerance_mhz": float(freq_tolerance_mhz),
        "s11_tolerance_db": float(s11_tolerance_db),
        "s11_res_tolerance_db": float(s11_res_tolerance_db),
        "impedance_tolerance_ohm": float(impedance_tolerance_ohm),
        "vswr_tolerance": float(vswr_tolerance),
        "bandwidth_tolerance_mhz": float(bandwidth_tolerance_mhz),
    }

    if factors is not None:
        factor_list = [float(f) for f in factors]
        if len(factor_list) < 2:
            raise ValueError("factors must contain at least two distinct domain padding factors")
        if any(not math.isfinite(f) or not 1.0 <= f <= 2.0 for f in factor_list):
            raise ValueError("all domain padding factors must be finite and between 1.0 and 2.0")
        if any(b <= a for a, b in zip(factor_list, factor_list[1:])):
            raise ValueError("factors must be strictly increasing from baseline to largest domain")

        study_root = Path(output_dir).resolve() if output_dir is not None else root / "domain_study"
        study_root.mkdir(parents=True, exist_ok=True)
        labels = _domain_labels(factor_list)
        domains: list[dict[str, object]] = []
        real_runs = 0
        had_timeout = False
        had_failure = False

        for idx, (label, factor) in enumerate(zip(labels, factor_list), start=1):
            variant, air_paddings, eff_mesh_max = _project_with_domain_factor(project, factor)
            domain_dir = study_root / f"{idx:02d}_{label}_factor_{factor:.2f}"
            write_project(variant, domain_dir)
            result_path = domain_dir / "results.json"
            cached_result = None
            if reuse_existing and result_path.is_file():
                try:
                    candidate = json.loads(result_path.read_text(encoding="utf-8"))
                    validate_result(candidate, variant)
                except (RuntimeError, ValueError, TypeError, json.JSONDecodeError):
                    pass
                else:
                    cached_result = candidate

            def _attach_domain_fields(entry: dict[str, object]) -> dict[str, object]:
                entry["padding_factor"] = round(factor, 4)
                entry["simulation_box_mm"] = [round(float(v), 4) for v in variant.simulation_box_mm]
                entry["air_padding_mm"] = [round(float(p), 4) for p in air_paddings]
                entry["effective_mesh_max_mm"] = round(float(eff_mesh_max), 6)
                return entry

            if cached_result is not None:
                entry = _summarize_mesh_run(
                    label, variant, domain_dir, cached_result,
                    target_frequency_hz=center_hz, target_s11_db=target_s11_db,
                    reused_existing=True,
                )
                domains.append(_attach_domain_fields(entry))
                continue

            try:
                exec_out = execute_project(domain_dir, timeout_seconds=timeout_seconds)
            except subprocess.TimeoutExpired:
                real_runs += 1
                had_timeout = True
                domains.append(_attach_domain_fields({
                    "label": label,
                    "status": "FAILED",
                    "timed_out": True,
                    "mesh_refinement_factor": round(float(variant.mesh_refinement_factor), 4),
                    "mesh_step_mm": round(_mesh_step_mm(variant), 6),
                    "project_sha256": variant.canonical_sha256,
                    "error": f"openEMS timed out after {timeout_seconds}s",
                    "artifacts": {
                        "project_dir": str(domain_dir),
                        "plan": str(domain_dir / "openems_plan.json"),
                        "script": str(domain_dir / "run_openems.py"),
                        "results": None,
                        "solver_log": str(domain_dir / "solver.log") if (domain_dir / "solver.log").is_file() else None,
                    },
                }))
            except (RuntimeError, ValueError, OSError) as exc:
                real_runs += 1
                had_failure = True
                domains.append(_attach_domain_fields({
                    "label": label,
                    "status": "FAILED",
                    "timed_out": False,
                    "mesh_refinement_factor": round(float(variant.mesh_refinement_factor), 4),
                    "mesh_step_mm": round(_mesh_step_mm(variant), 6),
                    "project_sha256": variant.canonical_sha256,
                    "error": f"{type(exc).__name__}: {exc}",
                    "artifacts": {
                        "project_dir": str(domain_dir),
                        "plan": str(domain_dir / "openems_plan.json"),
                        "script": str(domain_dir / "run_openems.py"),
                        "results": str(result_path) if result_path.is_file() else None,
                        "solver_log": str(domain_dir / "solver.log") if (domain_dir / "solver.log").is_file() else None,
                    },
                }))
            else:
                real_runs += 1
                entry = _summarize_mesh_run(
                    label, variant, domain_dir, exec_out["result"],
                    target_frequency_hz=center_hz, target_s11_db=target_s11_db,
                    solver_metrics=exec_out.get("solver_metrics"),
                    wall_time_s=exec_out.get("wall_time_s"),
                    reused_existing=False,
                )
                domains.append(_attach_domain_fields(entry))

        # Record cell-count expansion explicitly relative to the first domain run
        base_cells = domains[0].get("cell_count") if domains else None
        for d in domains:
            cells = d.get("cell_count")
            if isinstance(base_cells, int) and base_cells > 0 and isinstance(cells, int):
                d["cell_count_delta"] = cells - base_cells
                d["cell_growth_ratio"] = round(cells / base_cells, 4)
            else:
                d["cell_count_delta"] = None
                d["cell_growth_ratio"] = None

        completed = [d for d in domains if d.get("status") == "COMPLETED"]
        cell_counts = [d.get("cell_count") for d in completed if isinstance(d.get("cell_count"), int)]
        cell_count_changed = len(set(cell_counts)) > 1 if len(cell_counts) >= 2 else False

        comparisons: list[dict[str, object]] = []
        for idx in range(len(domains) - 1):
            if domains[idx].get("status") == "COMPLETED" and domains[idx + 1].get("status") == "COMPLETED":
                comparisons.append(
                    _compare_mesh_pair(
                        domains[idx], domains[idx + 1],
                        tolerances=tolerances, factor_key="padding_factor",
                    )
                )
        if len(domains) >= 3 and domains[0].get("status") == "COMPLETED" and domains[-1].get("status") == "COMPLETED":
            span = _compare_mesh_pair(
                domains[0], domains[-1],
                tolerances=tolerances, factor_key="padding_factor",
            )
            span["span_comparison"] = True
            comparisons.append(span)

        adjacent = [c for c in comparisons if not c.get("span_comparison")]
        span_comps = [c for c in comparisons if c.get("span_comparison")]
        failed_checks: list[str] = []
        failure_reason: str | None = None
        if had_failure or had_timeout or len(completed) < len(domains):
            status = "FAILED"
            failure_reason = "solver_timeout" if had_timeout and not had_failure else "solver_execution"
            failed_checks.append(failure_reason)
            summary = (
                "One or more air-domain simulations failed or timed out; "
                "PML boundary independence is NOT verified."
            )
        else:
            finest_pair = adjacent[-1]
            failed_checks.extend(finest_pair["failed_checks"])
            if span_comps:
                for chk in span_comps[0]["failed_checks"]:
                    tag = f"overall_span:{chk}"
                    if tag not in failed_checks:
                        failed_checks.append(tag)
            for d in completed:
                if d["solver_converged"] is False and "fdtd_energy_decay" not in failed_checks:
                    failed_checks.append("fdtd_energy_decay")
            if len({bool(d["best_s11_met"]) for d in completed}) > 1:
                failed_checks.append("target_s11_pass_flip")
            if not failed_checks:
                status = "CONVERGED"
                summary = (
                    f"All domain expansions converged within tolerances: finest step "
                    f"({finest_pair['from_label']} -> {finest_pair['to_label']}) had "
                    f"|df_res|={finest_pair['freq_shift_mhz']} MHz, "
                    f"|dS11@res|={finest_pair['best_s11_delta_db']} dB, "
                    f"|dS11@target|={finest_pair['s11_delta_db']} dB, "
                    f"|dZ|={finest_pair['impedance_delta_ohm']} ohm."
                )
            else:
                status = "FAILED"
                failure_reason = "tolerance_exceeded"
                summary = (
                    f"Air-domain sensitivity exceeded tolerances ({', '.join(failed_checks)}); "
                    "PML distance convergence failed."
                )

        report: dict[str, object] = {
            "source": "OPENEMS_FDTD",
            "mode": "multi_domain_study",
            "status": status,
            "failure_reason": failure_reason,
            "real_runs_this_call": real_runs,
            "center_frequency_hz": center_hz,
            "target_s11_db": float(target_s11_db),
            "source_project_dir": str(root),
            "study_dir": str(study_root),
            "geometry_invariant": True,
            "mesh_step_invariant": True,
            "invariant_mesh_step_mm": round(_mesh_step_mm(project), 6),
            "mesh_refinement_factor": round(float(project.mesh_refinement_factor), 4),
            "cell_count_changed_due_to_domain_expansion": cell_count_changed,
            "factors": factor_list,
            "tolerances": tolerances,
            "assessment_basis": (
                f"finest adjacent step ({labels[-2]} -> {labels[-1]}) and overall span ({labels[0]} -> {labels[-1]})"
                if len(labels) >= 3
                else f"pairwise ({labels[0]} -> {labels[-1]})"
            ),
            "domains": domains,
            "comparisons": comparisons,
            "failed_checks": failed_checks,
            "summary": summary,
        }
        _write_domain_reports(study_root, report)
        return report

    if not math.isfinite(padding_factor) or not 1.0 < padding_factor <= 2.0:
        raise ValueError("padding_factor must be greater than 1 and at most 2")
    baseline_path = root / "results.json"
    baseline = None
    baseline_exec: dict[str, object] | None = None
    real_runs = 0
    if baseline_path.is_file():
        try:
            cached = json.loads(baseline_path.read_text(encoding="utf-8"))
            validate_result(cached, project)
        except (RuntimeError, ValueError, TypeError):
            pass
        else:
            baseline = cached
    if baseline is None:
        baseline_exec = execute_project(root, timeout_seconds=timeout_seconds)
        baseline = baseline_exec["result"]
        real_runs += 1

    enlarged, new_paddings, effective_mesh_max_mm = _project_with_domain_factor(project, padding_factor)
    new_box = list(enlarged.simulation_box_mm)
    enlarged_dir = root / f"domain_enlarged_{padding_factor:.2f}"
    write_project(enlarged, enlarged_dir)
    enlarged_path = enlarged_dir / "results.json"
    enlarged_result = None
    enlarged_exec: dict[str, object] | None = None
    if enlarged_path.is_file():
        try:
            cached = json.loads(enlarged_path.read_text(encoding="utf-8"))
            validate_result(cached, enlarged)
        except (RuntimeError, ValueError, TypeError):
            pass
        else:
            enlarged_result = cached
    if enlarged_result is None:
        try:
            enlarged_exec = execute_project(
                enlarged_dir, timeout_seconds=timeout_seconds
            )
            enlarged_result = enlarged_exec["result"]
        except subprocess.TimeoutExpired:
            report = {
                "source": "OPENEMS_FDTD",
                "status": "INCONCLUSIVE_TIMEOUT",
                "real_runs_this_call": real_runs + 1,
                "center_frequency_hz": center_hz,
                "baseline_project_sha256": project.canonical_sha256,
                "enlarged_project_sha256": enlarged.canonical_sha256,
                "baseline_results": str(baseline_path),
                "enlarged_results": None,
                "timeout_seconds": timeout_seconds,
                "geometry_invariant": True,
                "mesh_step_invariant": True,
                "invariant_mesh_step_mm": round(_mesh_step_mm(project), 6),
                "summary": f"Enlarged domain timed out after {timeout_seconds}s.",
            }
            _write_domain_reports(root, report)
            return report
        real_runs += 1
    baseline_index = min(
        range(501), key=lambda i: abs(baseline["frequency_hz"][i] - center_hz)
    )
    enlarged_index = min(
        range(501), key=lambda i: abs(enlarged_result["frequency_hz"][i] - center_hz)
    )
    s11_delta = abs(
        baseline["s11_db"][baseline_index]
        - enlarged_result["s11_db"][enlarged_index]
    )
    impedance_delta = abs(complex(
        baseline["z_real_ohm"][baseline_index]
        - enlarged_result["z_real_ohm"][enlarged_index],
        baseline["z_imag_ohm"][baseline_index]
        - enlarged_result["z_imag_ohm"][enlarged_index],
    ))
    base_summary = _summarize_mesh_run(
        "baseline", project, root, baseline,
        target_frequency_hz=center_hz, target_s11_db=target_s11_db,
        solver_metrics=baseline_exec.get("solver_metrics") if baseline_exec else None,
        wall_time_s=baseline_exec.get("wall_time_s") if baseline_exec else None,
        reused_existing=baseline_exec is None,
    )
    base_summary["padding_factor"] = 1.0
    base_summary["simulation_box_mm"] = [round(float(v), 4) for v in project.simulation_box_mm]
    base_summary["air_padding_mm"] = [round(float(p), 4) for p in _domain_air_padding_mm(project)]
    enl_summary = _summarize_mesh_run(
        f"expanded_{padding_factor:.2f}", enlarged, enlarged_dir, enlarged_result,
        target_frequency_hz=center_hz, target_s11_db=target_s11_db,
        solver_metrics=enlarged_exec.get("solver_metrics") if enlarged_exec else None,
        wall_time_s=enlarged_exec.get("wall_time_s") if enlarged_exec else None,
        reused_existing=enlarged_exec is None,
    )
    enl_summary["padding_factor"] = round(float(padding_factor), 4)
    enl_summary["simulation_box_mm"] = [round(float(v), 4) for v in enlarged.simulation_box_mm]
    enl_summary["air_padding_mm"] = [round(float(p), 4) for p in new_paddings]
    pair = _compare_mesh_pair(base_summary, enl_summary, tolerances=tolerances, factor_key="padding_factor")
    report = {
        "source": "OPENEMS_FDTD",
        "mode": "two_domain_check",
        "status": (
            "CONVERGED" if s11_delta <= s11_tolerance_db
            and impedance_delta <= impedance_tolerance_ohm else "NOT_CONVERGED"
        ),
        "real_runs_this_call": real_runs,
        "center_frequency_hz": center_hz,
        "padding_factor": padding_factor,
        "baseline_box_mm": project.simulation_box_mm,
        "enlarged_box_mm": tuple(new_box),
        "effective_mesh_max_mm": effective_mesh_max_mm,
        "geometry_invariant": True,
        "mesh_step_invariant": True,
        "invariant_mesh_step_mm": round(_mesh_step_mm(project), 6),
        "baseline_project_sha256": project.canonical_sha256,
        "enlarged_project_sha256": enlarged.canonical_sha256,
        "baseline_results": str(baseline_path),
        "enlarged_results": str(enlarged_path),
        "baseline_s11_db": baseline["s11_db"][baseline_index],
        "enlarged_s11_db": enlarged_result["s11_db"][enlarged_index],
        "s11_delta_db": s11_delta,
        "impedance_delta_ohm": impedance_delta,
        "s11_tolerance_db": s11_tolerance_db,
        "impedance_tolerance_ohm": impedance_tolerance_ohm,
        "tolerances": tolerances,
        "domains": [base_summary, enl_summary],
        "comparisons": [pair],
        "failed_checks": pair["failed_checks"],
        "summary": (
            f"Two-domain comparison (1.0x -> {padding_factor:.2f}x): "
            f"dS11@target={s11_delta:.3f} dB, |dZ|={impedance_delta:.3f} ohm, "
            f"df_res={pair['freq_shift_mhz']:.3f} MHz."
        ),
    }
    _write_domain_reports(root, report)
    return report


def render_python(project: OpenEMSProject) -> str:
    """Render a self-contained Python/CSXCAD input from validated operations."""
    payload = json.dumps(project.model_dump(mode="json"), indent=2, sort_keys=True)
    return f'''"""Generated by Prompt2CST. Review openems_plan.json before execution."""
import json
import os
from pathlib import Path

_local = os.environ.get("LOCALAPPDATA")
_bundled = Path(_local) / "Prompt2CST" / "openEMS-v0.0.36" / "openEMS" if _local else None
if _bundled is not None and (_bundled / "openEMS.exe").is_file():
    os.environ.setdefault("CSXCAD_INSTALL_PATH", str(_bundled))
    os.environ.setdefault("OPENEMS_INSTALL_PATH", str(_bundled))
    os.environ["PATH"] = str(_bundled) + os.pathsep + os.environ.get("PATH", "")

import numpy as np
from CSXCAD import CSXCAD
from openEMS import openEMS
from openEMS.physical_constants import EPS0

PLAN = json.loads({payload!r})
PROJECT_SHA256 = {project.canonical_sha256!r}
ROOT = Path(__file__).resolve().parent
SIM_PATH = ROOT / "simulation"
F0 = (PLAN["frequency_min_hz"] + PLAN["frequency_max_hz"]) / 2
FC = max((PLAN["frequency_max_hz"] - PLAN["frequency_min_hz"]) / 2, F0 / 2)

fdtd = openEMS(NrTS=30000, EndCriteria=1e-4)
fdtd.SetGaussExcite(F0, FC)
fdtd.SetBoundaryCond(PLAN["boundary"])
csx = CSXCAD.ContinuousStructure()
fdtd.SetCSX(csx)
grid = csx.GetGrid()
grid.SetDeltaUnit(PLAN["unit_m"])

sx, sy, sz = PLAN["simulation_box_mm"]
step = min(PLAN["mesh_max_mm"], sx/20, sy/20, sz/20) / PLAN["mesh_refinement_factor"]
grid.SetLines("x", [-sx/2, sx/2])
grid.SetLines("y", [-sy/2, sy/2])
grid.SetLines("z", [-sz/2, sz/2])

# Zero-thickness metal planes and lumped ports must align with Yee lines.
# Around the broad PIFA conductor edges, intentionally offset x/y lines to
# follow the 1/3-metal, 2/3-air rule from the openEMS mesh guide. The 1 mm
# short-wall x limits stay exact to keep that narrow connection resolved.
axis_names = ("x", "y", "z")
edge_lines = {{"x": [], "y": [], "z": []}}
for primitive in PLAN["primitives"]:
    if primitive["kind"] in ("box", "cylinder"):
        for axis, lo, hi in zip(axis_names, primitive["start"], primitive["stop"]):
            pifa_edge = (
                PLAN["family"] == "pifa"
                and PLAN["solver_recipe_version"] in ("openems-fdtd-v3", "openems-fdtd-v4")
                and axis in ("x", "y")
                and (primitive["name"] in ("ground", "radiator")
                     or (primitive["name"] == "short" and axis == "y"))
            )
            patch_edge = (
                PLAN["family"] == "patch"
                and axis in ("x", "y")
                and primitive["name"] in ("ground", "patch")
            )
            if pifa_edge or patch_edge:
                highres = min(step / 1.5, (hi - lo) / 8)
                if (PLAN["solver_recipe_version"] == "openems-fdtd-v4"
                        and primitive["name"] == "radiator" and axis == "x"):
                    # The short wall starts exactly at this x limit. An
                    # offset here plus the exact short-wall line creates a
                    # tiny Yee cell and an impractically short FDTD timestep.
                    edge_lines[axis].extend((
                        lo, hi - highres/3, hi + 2*highres/3,
                    ))
                else:
                    edge_lines[axis].extend((
                        lo - 2*highres/3, lo + highres/3,
                        hi - highres/3, hi + 2*highres/3,
                    ))
            else:
                edge_lines[axis].extend((lo, hi))
        if PLAN["family"] == "patch" and primitive["name"] == "substrate":
            z0, z1 = primitive["start"][2], primitive["stop"][2]
            if z1 > z0:
                dz = (z1 - z0) / 3.0
                edge_lines["z"].extend((z0 + dz, z0 + 2.0 * dz))
    if primitive["kind"] == "cylinder":
        radius = primitive["radius_mm"]
        for index, axis in enumerate(axis_names):
            center = (primitive["start"][index] + primitive["stop"][index]) / 2
            edge_lines[axis].extend((center-radius, center, center+radius))
    if primitive["kind"] == "curve":
        points = np.asarray(primitive["points"], dtype=float)
        for index, axis in enumerate(axis_names):
            edge_lines[axis].extend((points[:, index].min(), points[:, index].max()))
for axis, lo, hi in zip(axis_names, PLAN["port"]["start"], PLAN["port"]["stop"]):
    edge_lines[axis].extend((lo, hi))
for axis in axis_names:
    grid.AddLine(axis, sorted(set(edge_lines[axis])))
    grid.SmoothMeshLines(axis, step, ratio=1.4)

properties = {{}}
for material in PLAN["materials"]:
    if material["kind"] == "metal":
        properties[material["name"]] = csx.AddMetal(material["name"])
    else:
        prop = csx.AddMaterial(material["name"])
        kappa = 2*np.pi*F0*EPS0*material["epsilon_r"]*material["loss_tangent"]
        prop.SetMaterialProperty(epsilon=material["epsilon_r"], mue=1, kappa=kappa)
        properties[material["name"]] = prop

for primitive in PLAN["primitives"]:
    prop = properties[primitive["material"]]
    if primitive["kind"] == "box":
        prop.AddBox(priority=primitive["priority"], start=primitive["start"], stop=primitive["stop"])
    elif primitive["kind"] == "cylinder":
        prop.AddCylinder(priority=primitive["priority"], start=primitive["start"], stop=primitive["stop"], radius=primitive["radius_mm"])
    elif primitive["kind"] == "curve":
        prop.AddCurve(np.asarray(primitive["points"], dtype=float).T)

p = PLAN["port"]
if p["kind"] == "lumped":
    port = fdtd.AddLumpedPort(p["number"], p["resistance_ohm"], p["start"], p["stop"], p["direction"], 1.0, priority=20)
else:
    port = fdtd.AddRectWaveGuidePort(p["number"], p["start"], p["stop"], p["direction"], p["waveguide_a_mm"]*PLAN["unit_m"], p["waveguide_b_mm"]*PLAN["unit_m"], p["mode_name"], 1)

if PLAN["nf2ff"]:
    nf2ff_resolution = 299792458.0 / PLAN["frequency_max_hz"] / PLAN["unit_m"] / 15
    nf2ff = fdtd.CreateNF2FFBox(opt_resolution=[nf2ff_resolution]*3)

SIM_PATH.mkdir(parents=True, exist_ok=True)
csx.Write2XML(str(ROOT / "geometry.xml"))
if "--run" in __import__("sys").argv:
    fdtd.Run(str(SIM_PATH), cleanup=True)
    freq = np.linspace(PLAN["frequency_min_hz"], PLAN["frequency_max_hz"], 501)
    port.CalcPort(str(SIM_PATH), freq)
    s11 = port.uf_ref / port.uf_inc
    zin = port.uf_tot / port.if_tot
    idx = int(np.argmin(np.abs(s11)))
    result = {{
        "source": "OPENEMS_FDTD",
        "project_sha256": PROJECT_SHA256,
        "frequency_hz": freq.tolist(),
        "s11_db": (20*np.log10(np.maximum(np.abs(s11), 1e-15))).tolist(),
        "z_real_ohm": np.real(zin).tolist(),
        "z_imag_ohm": np.imag(zin).tolist(),
        "best_frequency_hz": float(freq[idx]),
        "best_s11_db": float(20*np.log10(max(abs(s11[idx]), 1e-15))),
    }}
    if PLAN["nf2ff"]:
        theta = np.arange(0.0, 181.0, 5.0)
        phi = np.arange(-180.0, 180.0, 5.0)
        far = nf2ff.CalcNF2FF(str(SIM_PATH), F0, theta, phi)
        accepted = float(np.interp(F0, freq, port.P_acc))
        radiated = float(far.Prad[0])
        directivity = float(far.Dmax[0])
        if accepted <= 0 or radiated < 0 or directivity <= 0:
            raise RuntimeError("invalid NF2FF power or directivity")
        efficiency = radiated / accepted
        center_index = int(np.argmin(np.abs(freq-F0)))
        mismatch_efficiency = max(0.0, 1.0-abs(s11[center_index])**2)
        realized_gain = directivity * efficiency * mismatch_efficiency
        if realized_gain <= 0:
            raise RuntimeError("invalid realized gain")
        result["far_field"] = {{
            "source": "OPENEMS_NF2FF",
            "frequency_hz": F0,
            "directivity_dbi": float(10*np.log10(directivity)),
            "radiation_efficiency_percent": float(100*efficiency),
            "realized_gain_dbi": float(10*np.log10(realized_gain)),
            "radiated_power_w": radiated,
            "accepted_power_w": accepted,
        }}
    (ROOT / "results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
'''


def _common(fmin: float, fmax: float) -> dict[str, object]:
    wavelength_mm = C0 / fmin * 1000
    return {
        "frequency_min_hz": fmin,
        "frequency_max_hz": fmax,
        "mesh_max_mm": wavelength_mm / 25,
        "materials": [Material(name="pec", kind="metal")],
        "verification_required": [
            "mesh convergence",
            "S11 and complex input impedance",
            "radiation and total efficiency",
            "realized gain and radiation pattern",
            "fabrication tolerance sweep",
        ],
    }


def _patch(
    fmin: float,
    fmax: float,
    *,
    patch_length_mm: float | None = None,
    patch_width_mm: float | None = None,
    substrate_height_mm: float | None = None,
    feed_offset_mm: float | None = None,
    relative_permittivity: float = 4.3,
    loss_tangent: float = 0.02,
    target_impedance_ohm: float = 50.0,
) -> OpenEMSProject:
    from .design import PatchInputs, calculate_rectangular_patch

    f0 = (fmin + fmax) / 2.0
    h_init = substrate_height_mm if substrate_height_mm is not None else 1.6
    design = calculate_rectangular_patch(
        PatchInputs(
            frequency_ghz=f0 / 1e9,
            relative_permittivity=relative_permittivity,
            substrate_height_mm=h_init,
            loss_tangent=loss_tangent,
            feed_impedance_ohm=target_impedance_ohm,
        )
    )
    length = float(patch_length_mm) if patch_length_mm is not None else float(design.patch_length_mm)
    width = float(patch_width_mm) if patch_width_mm is not None else float(design.patch_width_mm)
    h = float(h_init)
    feed_off = float(feed_offset_mm) if feed_offset_mm is not None else float(design.inset_depth_mm)

    if length <= 0 or width <= 0 or h <= 0:
        raise ValueError("Patch dimensions and substrate height must be positive")
    if feed_off <= 0 or feed_off >= length:
        raise ValueError(f"feed_offset_mm ({feed_off}) must lie strictly within (0, {length})")

    ground_l = length + max(6.0 * h, 12.0)
    ground_w = width + max(6.0 * h, 12.0)
    feed_x = -length / 2.0 + feed_off
    air_padding_mm = C0 / fmin * 1000.0 / 4.0

    common = _common(fmin, fmax)
    base_materials = common.pop("materials")
    wavelength_mm = C0 / fmin * 1000.0
    common["mesh_max_mm"] = min(
        wavelength_mm / 25.0,
        wavelength_mm / (25.0 * math.sqrt(relative_permittivity)),
    )

    return OpenEMSProject(
        family="patch",
        **common,
        simulation_box_mm=(
            ground_l + 2.0 * air_padding_mm,
            ground_w + 2.0 * air_padding_mm,
            2.0 * (h + air_padding_mm),
        ),
        materials=base_materials
        + [
            Material(
                name="substrate",
                kind="dielectric",
                epsilon_r=relative_permittivity,
                loss_tangent=loss_tangent,
            )
        ],
        primitives=[
            Primitive(
                name="ground",
                material="pec",
                kind="box",
                start=(-ground_l / 2.0, -ground_w / 2.0, 0.0),
                stop=(ground_l / 2.0, ground_w / 2.0, 0.0),
                priority=10,
            ),
            Primitive(
                name="substrate",
                material="substrate",
                kind="box",
                start=(-ground_l / 2.0, -ground_w / 2.0, 0.0),
                stop=(ground_l / 2.0, ground_w / 2.0, h),
                priority=1,
            ),
            Primitive(
                name="patch",
                material="pec",
                kind="box",
                start=(-length / 2.0, -width / 2.0, h),
                stop=(length / 2.0, width / 2.0, h),
                priority=10,
            ),
        ],
        port=Port(
            kind="lumped",
            resistance_ohm=target_impedance_ohm,
            start=(feed_x, 0.0, 0.0),
            stop=(feed_x, 0.0, h),
            direction="z",
        ),
        assumptions=[
            "probe-fed rectangular microstrip patch antenna",
            f"patch length={length:.3f} mm, width={width:.3f} mm, substrate height={h:.3f} mm",
            f"substrate er={relative_permittivity}, tan_d={loss_tangent}",
            f"vertical 50-ohm lumped feed offset={feed_off:.3f} mm from radiating edge",
            "quarter-wave PML_8 airbox boundary around ground and substrate",
        ],
        source_urls=[
            "https://docs.openems.de/en/latest/python/openEMS/Tutorials/Simple_Patch_Antenna.html"
        ],
    )


def _pifa(
    fmin: float, fmax: float,
    length_scale: float = 1.0,
    feed_fraction: float = 0.22,
) -> OpenEMSProject:
    f0 = (fmin + fmax) / 2
    q = C0 / f0 * 1000 / 4
    length, width, height = 0.64 * q * length_scale, 0.36 * q, max(3.0, 0.08 * q)
    ground_l, ground_w = length + 20, max(width + 20, 35)
    feed_x = -length / 2 + feed_fraction * length
    # Keep the nearest radiator/ground edge at least a quarter wavelength
    # (at the lowest sweep frequency) from the PML boundary. A smaller box
    # saved time in the pilot but did not establish domain convergence.
    air_padding_mm = C0 / fmin * 1000 / 4
    common = _common(fmin, fmax)
    base_materials = common.pop("materials")
    return OpenEMSProject(
        family="pifa", **common,
        simulation_box_mm=(
            ground_l + 2 * air_padding_mm,
            ground_w + 2 * air_padding_mm,
            2 * (height + air_padding_mm),
        ),
        materials=base_materials,
        primitives=[
            Primitive(name="ground", material="pec", kind="box", start=(-ground_l/2,-ground_w/2,0.0), stop=(ground_l/2,ground_w/2,0.0)),
            Primitive(name="radiator", material="pec", kind="box", start=(-length/2,-width/2,height), stop=(length/2,width/2,height)),
            Primitive(name="short", material="pec", kind="box", start=(-length/2,-width/2,0), stop=(-length/2+1.0,width/2,height)),
        ],
        port=Port(kind="lumped", resistance_ohm=50, start=(feed_x,0,0), stop=(feed_x,0,height), direction="z"),
        assumptions=["quarter-wave PIFA initial sizing", f"radiator length scale {length_scale}", f"feed fraction from shorted edge {feed_fraction}", "finite ground included", "enclosure and user phantom not included"],
        source_urls=["https://www.mdpi.com/2079-9292/10/21/2576", "https://docs.openems.de/en/latest/concepts/sar.html"],
    )


def _helix(fmin: float, fmax: float) -> OpenEMSProject:
    f0 = (fmin + fmax) / 2
    wavelength = C0 / f0 * 1000
    radius, pitch, turns, feed_h = wavelength/(2*math.pi), wavelength/4, 8, 3.0
    points = []
    for i in range(turns * 24 + 1):
        angle = 2 * math.pi * i / 24
        points.append((radius*math.cos(angle), radius*math.sin(angle), feed_h + pitch*i/24))
    common = _common(fmin, fmax)
    return OpenEMSProject(
        family="helix", **common,
        simulation_box_mm=(3*wavelength, 3*wavelength, turns*pitch + 2*wavelength),
        primitives=[
            Primitive(name="ground", material="pec", kind="cylinder", start=(0,0,-0.1), stop=(0,0,0.1), radius_mm=wavelength/2),
            Primitive(name="helix", material="pec", kind="curve", points=points),
        ],
        port=Port(kind="lumped", resistance_ohm=120, start=(radius,0,0), stop=(radius,0,feed_h), direction="z"),
        assumptions=["eight-turn axial-mode starting design", "circumference approximately one wavelength", "wire curve uses zero-thickness PEC representation"],
        source_urls=["https://docs.openems.de/en/latest/python/openEMS/Tutorials/Helical_Antenna.html"],
    )


def _yagi(fmin: float, fmax: float) -> OpenEMSProject:
    f0 = (fmin + fmax) / 2
    wavelength = C0 / f0 * 1000
    radius, gap = 0.00425*wavelength, 0.01*wavelength
    xs = [-0.20*wavelength, 0, 0.20*wavelength, 0.40*wavelength, 0.60*wavelength]
    lengths = [0.482*wavelength, 0.47*wavelength, 0.43*wavelength, 0.42*wavelength, 0.41*wavelength]
    parts: list[Primitive] = [
        Primitive(name="boom", material="fiberglass", kind="cylinder", start=(xs[0]-0.1*wavelength,0,0), stop=(xs[-1]+0.1*wavelength,0,0), radius_mm=radius, priority=5)
    ]
    for index, (x, length) in enumerate(zip(xs, lengths)):
        if index == 1:
            parts.extend([
                Primitive(name="driven_a", material="pec", kind="cylinder", start=(x,-length/2,0), stop=(x,-gap/2,0), radius_mm=radius),
                Primitive(name="driven_b", material="pec", kind="cylinder", start=(x,gap/2,0), stop=(x,length/2,0), radius_mm=radius),
            ])
        else:
            parts.append(Primitive(name=f"element_{index}", material="pec", kind="cylinder", start=(x,-length/2,0), stop=(x,length/2,0), radius_mm=radius))
    common = _common(fmin, fmax)
    base_materials = common.pop("materials")
    return OpenEMSProject(
        family="yagi_uda", **common,
        simulation_box_mm=(2*wavelength, 2*wavelength, 1.5*wavelength),
        materials=base_materials + [
            Material(name="fiberglass", kind="dielectric", epsilon_r=4.5, loss_tangent=0.01)
        ],
        primitives=parts,
        port=Port(kind="lumped", resistance_ohm=50, start=(0,-gap/2,0), stop=(0,gap/2,0), direction="y"),
        assumptions=["five-element initial array", "dimensions initialized from NBS normalized design data", "insulating fiberglass boom keeps the driven-feed gap open", "boom and mounting corrections require optimization"],
        source_urls=["https://nvlpubs.nist.gov/nistpubs/Legacy/TN/nbstechnicalnote688.pdf"],
    )


def _horn(fmin: float, fmax: float) -> OpenEMSProject:
    f0 = (fmin + fmax) / 2
    wavelength = C0 / f0 * 1000
    a, b = 0.75*wavelength, 0.375*wavelength
    length, aperture_w, aperture_h, wall = 1.5*wavelength, 1.5*wavelength, wavelength, 0.5
    feed_l, segments = 0.5*wavelength, 24
    parts: list[Primitive] = [
        Primitive(name="wg_left", material="pec", kind="box", start=(-a/2-wall,-b/2,-feed_l), stop=(-a/2,b/2,0)),
        Primitive(name="wg_right", material="pec", kind="box", start=(a/2,-b/2,-feed_l), stop=(a/2+wall,b/2,0)),
        Primitive(name="wg_bottom", material="pec", kind="box", start=(-a/2-wall,-b/2-wall,-feed_l), stop=(a/2+wall,-b/2,0)),
        Primitive(name="wg_top", material="pec", kind="box", start=(-a/2-wall,b/2,-feed_l), stop=(a/2+wall,b/2+wall,0)),
    ]
    dz = length / segments
    for i in range(segments):
        z0, z1 = i*dz, (i+1)*dz
        w0 = a + (aperture_w-a)*i/segments
        w1 = a + (aperture_w-a)*(i+1)/segments
        h0 = b + (aperture_h-b)*i/segments
        h1 = b + (aperture_h-b)*(i+1)/segments
        parts.extend([
            Primitive(name=f"flare_l_{i}", material="pec", kind="box", start=(-w1/2-wall,-h1/2,z0), stop=(-w0/2,h1/2,z1)),
            Primitive(name=f"flare_r_{i}", material="pec", kind="box", start=(w0/2,-h1/2,z0), stop=(w1/2+wall,h1/2,z1)),
            Primitive(name=f"flare_b_{i}", material="pec", kind="box", start=(-w1/2,-h1/2-wall,z0), stop=(w1/2,-h0/2,z1)),
            Primitive(name=f"flare_t_{i}", material="pec", kind="box", start=(-w1/2,h0/2,z0), stop=(w1/2,h1/2+wall,z1)),
        ])
    common = _common(fmin, fmax)
    return OpenEMSProject(
        family="horn", **common,
        simulation_box_mm=(aperture_w+2*wavelength, aperture_h+2*wavelength, length+feed_l+2*wavelength),
        primitives=parts,
        port=Port(kind="rect_waveguide", start=(-a/2,-b/2,-feed_l), stop=(a/2,b/2,-feed_l/2), direction="z", waveguide_a_mm=a, waveguide_b_mm=b, mode_name="TE10"),
        assumptions=["pyramidal horn initialized for TE10", "flare is a 24-section staircase approximation and must pass mesh refinement"],
        source_urls=["https://docs.openems.de/en/latest/octave/Tutorials/Horn_Antenna.html"],
    )


def _vivaldi(fmin: float, fmax: float) -> OpenEMSProject:
    wavelength_low = C0 / fmin * 1000
    board_l, board_w, h = 0.65*wavelength_low, 0.55*wavelength_low, 0.8
    strips = 48
    parts: list[Primitive] = [
        Primitive(name="substrate", material="substrate", kind="box", start=(-board_l/2,-board_w/2,0), stop=(board_l/2,board_w/2,h))
    ]
    dx = board_l / strips
    slot_min, slot_max = 0.5, board_w*0.82
    rate = math.log(slot_max/slot_min)
    feed_gap = slot_min * math.exp(rate/strips)
    for i in range(strips):
        x0, x1 = -board_l/2+i*dx, -board_l/2+(i+1)*dx
        slot = slot_min * math.exp(rate*(i+1)/strips)
        parts.extend([
            Primitive(name=f"lower_{i}", material="pec", kind="box", start=(x0,-board_w/2,h), stop=(x1,-slot/2,h)),
            Primitive(name=f"upper_{i}", material="pec", kind="box", start=(x0,slot/2,h), stop=(x1,board_w/2,h)),
        ])
    common = _common(fmin, fmax)
    base_materials = common.pop("materials")
    return OpenEMSProject(
        family="vivaldi", **common,
        simulation_box_mm=(board_l+2*wavelength_low, board_w+2*wavelength_low, 1.5*wavelength_low),
        materials=base_materials + [
            Material(name="substrate", kind="dielectric", epsilon_r=4.3, loss_tangent=0.02)
        ],
        primitives=parts,
        port=Port(kind="lumped", resistance_ohm=50, start=(-board_l/2+dx/2,-feed_gap/2,h), stop=(-board_l/2+dx/2,feed_gap/2,h), direction="y"),
        assumptions=["exponential tapered-slot initial geometry", "48-section staircase taper", "idealized lumped slot feed; production design requires a broadband transition"],
        source_urls=["https://www.mdpi.com/1424-8220/24/16/5368"],
    )
