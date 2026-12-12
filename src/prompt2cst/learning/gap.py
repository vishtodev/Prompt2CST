"""Measure the gap between the analytic patch model and full-wave results.

Read-only with respect to every source.  Reference cases come from:

* v1 training records (``records.jsonl`` from ``dataset-export``), i.e. CST runs;
* openEMS candidate folders (``openems_plan.json`` + ``results.json``).

For each case the analytic model (``analytic_patch``) is evaluated on the
reference's own frequency samples and both sides are scored with
``prompt2cst.rf_metrics.sampled_s11_metrics``, so every metric uses one
definition.  "Implied" corrections are first-order estimates of the
``GapParameters`` values that would close each gap; they size the
randomization ranges of research-proposal step 2 and are not fitted values.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from typing import Any

from ..cst_validation import ensure_safe_output_dir
from .analytic_patch import ASSUMPTIONS, MODEL_VERSION, linear_sweep, simulate_patch
from .schema import PatchGeometryMM, Substrate

GAP_REPORT_VERSION = "1.0"
REFERENCE_PORT_IMPEDANCE_OHM = 50.0
_METRIC_KEYS = ("resonance_ghz", "s11_min_db", "zin_at_resonance_real_ohm", "zin_at_resonance_imag_ohm",
                "bandwidth_10db_mhz", "s11_at_f0_db")


def cases_from_cst_records(records_path: str | Path) -> list[dict[str, Any]]:
    """One case per ``simulation`` record; other record kinds carry no results."""
    cases = []
    for line in Path(records_path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("record_kind") != "simulation" or not record.get("result"):
            continue
        result = record["result"]
        zin = result.get("zin_at_resonance_ohm") or (None, None)
        cases.append({
            "source": "cst",
            "label": f"{record['design_id']}/{record['mesh']['label']}",
            "design_id": record["design_id"],
            "mesh_cells": record["mesh"].get("mesh_cells"),
            "geometry": PatchGeometryMM(**record["geometry_mm"]),
            "substrate": Substrate(**record["substrate"]),
            "f0_ghz": record["spec"]["f0_ghz"],
            "frequencies_ghz": linear_sweep(result["sweep_ghz"][0], result["sweep_ghz"][1],
                                            result["sample_count"]),
            "reference": {
                "resonance_ghz": result.get("resonance_ghz"),
                "s11_min_db": result.get("s11_min_db"),
                "zin_at_resonance_real_ohm": zin[0],
                "zin_at_resonance_imag_ohm": zin[1],
                "bandwidth_10db_mhz": result.get("bandwidth_containing_f0_mhz"),
                "s11_at_f0_db": result.get("s11_at_f0_db"),
            },
        })
    return cases


def _openems_case(folder: Path, f0_ghz: float) -> dict[str, Any]:
    from ..rf_metrics import sampled_s11_metrics

    plan = json.loads((folder / "openems_plan.json").read_text(encoding="utf-8"))
    results = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    if plan.get("family") != "patch":
        raise ValueError(f"{folder.name}: not a patch plan")
    prims = {p["name"]: p for p in plan["primitives"]}
    patch, ground, sub = prims["patch"], prims["ground"], prims["substrate"]
    dielectric = next(m for m in plan["materials"] if m["kind"] == "dielectric")
    height = sub["stop"][2] - sub["start"][2]
    port = plan["port"]
    if port["kind"] != "lumped" or port["direction"] != "z" or abs(port["start"][1]) > 1e-9:
        raise ValueError(f"{folder.name}: port is not a centred vertical lumped port")
    geometry = PatchGeometryMM(
        patch_length_mm=patch["stop"][0] - patch["start"][0],
        patch_width_mm=patch["stop"][1] - patch["start"][1],
        feed_offset_from_radiating_edge_mm=port["start"][0] - patch["start"][0],
        ground_length_mm=ground["stop"][0] - ground["start"][0],
        ground_width_mm=ground["stop"][1] - ground["start"][1],
        substrate_height_mm=height,
        # openEMS uses zero-thickness sheets; the schema needs a positive value
        # and the analytic model ignores it.
        metal_thickness_mm=0.035,
    )
    z0 = port.get("resistance_ohm") or REFERENCE_PORT_IMPEDANCE_OHM
    freqs = [f / 1e9 for f in results["frequency_hz"]]
    gammas = [(complex(r, x) - z0) / (complex(r, x) + z0)
              for r, x in zip(results["z_real_ohm"], results["z_imag_ohm"])]
    metrics = sampled_s11_metrics(
        [{"frequency_ghz": f, "value": v} for f, v in zip(freqs, results["s11_db"])],
        [{"frequency_ghz": f, "gamma_re": g.real, "gamma_im": g.imag, "reference_impedance_ohm": z0}
         for f, g in zip(freqs, gammas)],
        f0_ghz,
    )
    return {
        "source": "openems",
        "label": folder.name,
        "design_id": results.get("project_sha256", folder.name),
        "mesh_cells": None,
        "geometry": geometry,
        "substrate": Substrate(relative_permittivity=dielectric["epsilon_r"],
                               loss_tangent=dielectric["loss_tangent"], height_mm=height),
        "f0_ghz": f0_ghz,
        "frequencies_ghz": tuple(freqs),
        "reference": {key: metrics.get(key) for key in _METRIC_KEYS},
        "reference_unavailable": {k: v for k, v in metrics["unavailable"].items() if k in _METRIC_KEYS},
    }


def cases_from_openems(candidates_root: str | Path, f0_ghz: float = 2.45) -> list[dict[str, Any]]:
    root = Path(candidates_root)
    return [_openems_case(folder, f0_ghz) for folder in sorted(root.iterdir())
            if (folder / "openems_plan.json").is_file() and (folder / "results.json").is_file()]


def _delta(a: Any, b: Any) -> float | None:
    return a - b if a is not None and b is not None else None


MODEL_SWEEP_MARGIN = 0.2
MODEL_SWEEP_MAX_SPACING_GHZ = 0.001


def model_sweep(reference_ghz: tuple[float, ...], f0_ghz: float) -> tuple[float, ...]:
    """Sweep for the analytic model: the reference span widened by 20 % around f0.

    The model's resonance can lie outside a narrow reference sweep (the openEMS
    candidates cover only 2.389-2.511 GHz), which would hide it.  Spacing is
    the reference's finest spacing, capped at 1 MHz.
    """
    start = (1 - MODEL_SWEEP_MARGIN) * min(reference_ghz[0], f0_ghz)
    stop = (1 + MODEL_SWEEP_MARGIN) * max(reference_ghz[-1], f0_ghz)
    spacing = min(min(b - a for a, b in zip(reference_ghz, reference_ghz[1:])), MODEL_SWEEP_MAX_SPACING_GHZ)
    return linear_sweep(start, stop, int(math.ceil((stop - start) / spacing)) + 1)


def compare_case(case: dict[str, Any]) -> dict[str, Any]:
    sweep = model_sweep(tuple(case["frequencies_ghz"]), case["f0_ghz"])
    model = simulate_patch(case["geometry"], case["substrate"], sweep)
    m = model.metrics(case["f0_ghz"])
    model_metrics = {key: m.get(key) for key in _METRIC_KEYS}
    ref = case["reference"]
    implied: dict[str, Any] = {}
    if ref["resonance_ghz"] and model_metrics["resonance_ghz"]:
        implied["eps_eff_scale"] = (model_metrics["resonance_ghz"] / ref["resonance_ghz"]) ** 2
    if ref["zin_at_resonance_real_ohm"] and model_metrics["zin_at_resonance_real_ohm"]:
        implied["edge_resistance_scale"] = ref["zin_at_resonance_real_ohm"] / model_metrics["zin_at_resonance_real_ohm"]
    implied["feed_reactance_offset_ohm"] = _delta(ref["zin_at_resonance_imag_ohm"],
                                                  model_metrics["zin_at_resonance_imag_ohm"])
    res_err = _delta(model_metrics["resonance_ghz"], ref["resonance_ghz"])
    return {
        "source": case["source"],
        "label": case["label"],
        "design_id": case["design_id"],
        "mesh_cells": case["mesh_cells"],
        "geometry_mm": case["geometry"].model_dump(),
        "substrate": case["substrate"].model_dump(),
        "reference": ref,
        "reference_unavailable": case.get("reference_unavailable", {}),
        "model": model_metrics,
        "model_sweep_ghz": [sweep[0], sweep[-1], len(sweep)],
        "model_unavailable": {k: v for k, v in m["unavailable"].items() if k in _METRIC_KEYS},
        "model_internals": {
            "analytic_resonance_ghz": model.resonance_ghz,
            "effective_permittivity": model.effective_permittivity,
            "fringing_extension_mm": model.fringing_extension_mm,
            "q_rad": model.q_rad, "q_total": model.q_total,
            "edge_resistance_ohm": model.edge_resistance_ohm,
            "feed_resistance_ohm": model.feed_resistance_ohm,
        },
        "errors": {
            "resonance_mhz": None if res_err is None else res_err * 1e3,
            "resonance_pct": None if res_err is None else 100 * res_err / ref["resonance_ghz"],
            "s11_min_db": _delta(model_metrics["s11_min_db"], ref["s11_min_db"]),
            "zin_real_at_resonance_ohm": _delta(model_metrics["zin_at_resonance_real_ohm"],
                                                ref["zin_at_resonance_real_ohm"]),
            "zin_imag_at_resonance_ohm": _delta(model_metrics["zin_at_resonance_imag_ohm"],
                                                ref["zin_at_resonance_imag_ohm"]),
            "bandwidth_10db_mhz": _delta(model_metrics["bandwidth_10db_mhz"], ref["bandwidth_10db_mhz"]),
        },
        "implied_corrections_first_order": implied,
    }


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for source in sorted({r["source"] for r in rows}):
        sel = [r for r in rows if r["source"] == source]
        block: dict[str, Any] = {"cases": len(sel), "independent_designs": len({r["design_id"] for r in sel})}
        for group, keys in (("errors", ("resonance_pct", "zin_real_at_resonance_ohm", "zin_imag_at_resonance_ohm",
                                        "s11_min_db")),
                            ("implied_corrections_first_order", ("eps_eff_scale", "edge_resistance_scale",
                                                                 "feed_reactance_offset_ohm"))):
            for key in keys:
                values = [r[group].get(key) for r in sel if r[group].get(key) is not None]
                if values:
                    block[f"{key}_range"] = [min(values), max(values)]
                    block[f"{key}_mean"] = mean(values)
        out[source] = block
    return out


def measure_gap(cst_records: str | Path | None, openems_candidates: str | Path | None,
                f0_ghz: float = 2.45) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    if cst_records:
        cases += cases_from_cst_records(cst_records)
    if openems_candidates:
        cases += cases_from_openems(openems_candidates, f0_ghz)
    if not cases:
        raise ValueError("no reference cases found")
    rows = [compare_case(c) for c in cases]
    for row in rows:
        for key in ("resonance_pct",):
            value = row["errors"][key]
            if value is not None and not math.isfinite(value):
                raise ValueError(f"non-finite error for {row['label']}")
    return {
        "report_version": GAP_REPORT_VERSION,
        "model_version": MODEL_VERSION,
        "model_assumptions": list(ASSUMPTIONS),
        "created_at": datetime.now(UTC).isoformat(),
        "sources": {"cst_records": str(cst_records) if cst_records else None,
                    "openems_candidates": str(openems_candidates) if openems_candidates else None},
        "summary": _summary(rows),
        "cases": rows,
        "notes": [
            "Errors are model minus reference; both scored with prompt2cst.rf_metrics sampled definitions.",
            "The model is evaluated on its own sweep (reference span widened 20 % around f0) so its "
            "resonance is visible; the model bandwidth is measured on that sweep.",
            "Implied corrections are first-order single-parameter estimates, not a joint fit.",
            "CST mesh levels of one design are not independent designs.",
        ],
    }


def write_gap_report(report: dict[str, Any], out_dir: str | Path, name: str | None = None) -> Path:
    folder = ensure_safe_output_dir(Path(out_dir) / (name or f"analytic_gap_{datetime.now(UTC):%Y%m%dT%H%M%SZ}"))
    if folder.exists():
        raise FileExistsError(f"{folder} already exists; gap reports are never overwritten")
    folder.mkdir(parents=True)
    path = folder / "gap_report.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return path
