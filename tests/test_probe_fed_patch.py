"""Offline tests for the probe-fed rectangular patch DesignIR builder.

These verify geometry, materials, feed placement, port generation and compiler
output against the frozen openEMS ``cand_005`` plan.  They do not establish
physical validity; that requires a real CST solve.
"""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from pathlib import Path

from prompt2cst.cst_compiler.compiler import compile_design
from prompt2cst.design_ir import MaterialKind, resolve_parameters
from prompt2cst.openems_backend import OpenEMSProject
from prompt2cst.probe_fed_patch import (
    TOPOLOGY,
    ProbeFedPatchInputs,
    probe_fed_patch_inputs_from_openems_project,
    probe_fed_patch_to_design_ir,
)
from prompt2cst.validation import geometry_bbox, validate_design

FIXTURE = Path(__file__).parent / "fixtures" / "cand_005_openems_plan.json"
CAND_005_SHA256 = "5a2cabae127a66e184f8f4fd008eaca6a054f83b4d8cbcbfdbd7aed0c193be42"
TOL = 1e-6


def _load_cand_005() -> OpenEMSProject:
    return OpenEMSProject.model_validate(json.loads(FIXTURE.read_text(encoding="utf-8")))


class TestCand005Fixture(unittest.TestCase):
    def test_fixture_is_exact_frozen_cand_005_plan(self) -> None:
        self.assertEqual(_load_cand_005().canonical_sha256, CAND_005_SHA256)


class TestOpenEMSAdaptation(unittest.TestCase):
    def setUp(self) -> None:
        self.project = _load_cand_005()
        self.inputs = probe_fed_patch_inputs_from_openems_project(self.project)

    def test_reference_parameters_are_recovered(self) -> None:
        expected = {
            "patch_length_mm": 28.1781,
            "patch_width_mm": 37.234,
            "feed_offset_mm": 8.6687,
            "ground_length_mm": 40.1781,
            "ground_width_mm": 49.234,
            "substrate_height_mm": 1.6,
            "relative_permittivity": 4.3,
            "loss_tangent": 0.02,
            "port_impedance_ohm": 50.0,
        }
        for name, value in expected.items():
            self.assertAlmostEqual(getattr(self.inputs, name), value, places=6, msg=name)
        self.assertAlmostEqual(self.inputs.frequency_ghz, 2.45, places=6)
        self.assertTrue(self.inputs.sweep_start_ghz <= 2.45 <= self.inputs.sweep_stop_ghz)

    def _variant(self, **changes) -> OpenEMSProject:
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        for path, value in changes.items():
            target = data
            *parents, leaf = path.split(".")
            for key in parents:
                target = target[int(key)] if key.isdigit() else target[key]
            target[leaf] = value
        return OpenEMSProject.model_validate(data)

    def test_rejects_non_patch_family(self) -> None:
        with self.assertRaisesRegex(ValueError, "family"):
            probe_fed_patch_inputs_from_openems_project(self._variant(family="pifa"))

    def test_rejects_horizontal_feed(self) -> None:
        bad = self._variant(**{"port.direction": "x"})
        with self.assertRaisesRegex(ValueError, "vertical"):
            probe_fed_patch_inputs_from_openems_project(bad)

    def test_rejects_feed_off_centre_line(self) -> None:
        bad = self._variant(**{"port.start": [-5.42035, 3.0, 0.0], "port.stop": [-5.42035, 3.0, 1.6]})
        with self.assertRaisesRegex(ValueError, "y = 0"):
            probe_fed_patch_inputs_from_openems_project(bad)

    def test_rejects_feed_not_reaching_patch(self) -> None:
        bad = self._variant(**{"port.stop": [-5.42035, 0.0, 1.0]})
        with self.assertRaisesRegex(ValueError, "ground"):
            probe_fed_patch_inputs_from_openems_project(bad)


class TestProbeFedPatchDesignIR(unittest.TestCase):
    def setUp(self) -> None:
        self.inputs = probe_fed_patch_inputs_from_openems_project(_load_cand_005())
        self.ir = probe_fed_patch_to_design_ir(
            self.inputs, "cst_validation_cand_005", source_reference=f"openems:cand_005:{CAND_005_SHA256}"
        )
        self.params = resolve_parameters(self.ir)
        self.boxes = {g.id: geometry_bbox(g, self.params) for g in self.ir.geometry}

    def assertBox(self, box, expected) -> None:
        for got, want in zip(box, expected):
            self.assertAlmostEqual(got, want, delta=TOL)

    def test_topology_and_no_inset_feed(self) -> None:
        self.assertEqual(self.ir.project.requested_topology, TOPOLOGY)
        ids = {g.id for g in self.ir.geometry}
        self.assertEqual(ids, {"substrate", "ground", "patch"})
        self.assertFalse(any("inset" in g.id or "feed_line" in g.id for g in self.ir.geometry))

    def test_geometry_matches_cand_005_footprint(self) -> None:
        hx, hy = 40.1781 / 2, 49.234 / 2
        px, py = 28.1781 / 2, 37.234 / 2
        t = self.inputs.metal_thickness_mm
        self.assertBox(self.boxes["substrate"], (-hx, hx, -hy, hy, 0.0, 1.6))
        self.assertBox(self.boxes["ground"], (-hx, hx, -hy, hy, -t, 0.0))
        self.assertBox(self.boxes["patch"], (-px, px, -py, py, 1.6, 1.6 + t))

    def test_materials(self) -> None:
        (sub,) = self.ir.materials
        self.assertEqual(sub.kind, MaterialKind.DIELECTRIC)
        self.assertAlmostEqual(sub.relative_permittivity, 4.3)
        self.assertAlmostEqual(sub.loss_tangent, 0.02)
        by_id = {g.id: g.material for g in self.ir.geometry}
        self.assertEqual(by_id, {"substrate": sub.id, "ground": "PEC", "patch": "PEC"})

    def test_feed_position_and_port(self) -> None:
        (port,) = self.ir.excitations
        self.assertEqual(port.type, "discrete_port")
        self.assertEqual(port.impedance_ohm, 50.0)
        self.assertEqual((port.negative_conductor, port.positive_conductor), ("ground", "patch"))
        from prompt2cst.design_ir import evaluate_expression

        p1 = [evaluate_expression(v, self.params) for v in port.p1]
        p2 = [evaluate_expression(v, self.params) for v in port.p2]
        # openEMS lumped port: start (-5.42035, 0, 0) -> stop (-5.42035, 0, 1.6)
        for got, want in zip(p1, (-5.42035, 0.0, 0.0)):
            self.assertAlmostEqual(got, want, delta=TOL)
        for got, want in zip(p2, (-5.42035, 0.0, 1.6)):
            self.assertAlmostEqual(got, want, delta=TOL)
        self.assertAlmostEqual(p1[0] - self.boxes["patch"][0], 8.6687, delta=TOL)

    def test_validation_passes_with_no_blocking_findings(self) -> None:
        report = validate_design(self.ir)
        self.assertFalse(report.blocking, [f.code for f in report.findings])

    def test_solver_and_boundaries(self) -> None:
        self.assertEqual(self.ir.solver.type, "time_domain")
        self.assertTrue(any("time-domain (FIT" in w for w in self.ir.warnings))
        self.assertLess(float(self.ir.solver.frequency_min), 2.45)
        self.assertGreater(float(self.ir.solver.frequency_max), 2.45)
        self.assertEqual(set(self.ir.boundaries.model_dump(exclude={"airbox_distance"}).values()), {"expanded_open"})
        self.assertEqual(self.ir.monitors, [])

    def test_frequency_domain_is_opt_in_and_invalid_solver_rejected(self) -> None:
        from prompt2cst.probe_fed_patch import probe_fed_patch_to_design_ir

        fd = probe_fed_patch_to_design_ir(self.inputs, "fd_variant", solver_type="frequency_domain")
        self.assertEqual(fd.solver.type, "frequency_domain")
        self.assertTrue(any("tetrahedral" in w for w in fd.warnings))
        self.assertFalse(validate_design(fd).blocking)
        with self.assertRaisesRegex(ValueError, "solver_type"):
            probe_fed_patch_to_design_ir(self.inputs, "bad", solver_type="eigenmode")

    def test_compiled_history_contains_parameterised_discrete_port(self) -> None:
        compiled = compile_design(self.ir)
        port_ops = [op for op in compiled.operations if op.category == "port"]
        self.assertEqual(len(port_ops), 1)
        history = port_ops[0].history
        self.assertIn("With DiscretePort", history)
        self.assertIn('.Impedance "50"', history)
        self.assertIn('.SetP1 "False", "-patch_length_mm / 2 + feed_offset_mm", "0", "0"', history)
        self.assertIn(
            '.SetP2 "False", "-patch_length_mm / 2 + feed_offset_mm", "0", "substrate_height_mm"', history
        )
        normalized = compiled.normalized_history
        self.assertIn('ChangeSolverType "HF Time Domain"', normalized)
        self.assertNotIn("Solver.Start", normalized)
        self.assertIn(".Epsilon \"4.3\"", normalized)
        self.assertIn(".TanD \"0.02\"", normalized)

    def test_compilation_is_deterministic(self) -> None:
        again = probe_fed_patch_to_design_ir(
            self.inputs, "cst_validation_cand_005", source_reference=f"openems:cand_005:{CAND_005_SHA256}"
        )
        self.assertEqual(
            compile_design(self.ir).normalized_history, compile_design(again).normalized_history
        )

    def test_equivalence_notes_are_recorded(self) -> None:
        joined = " ".join(self.ir.warnings).lower()
        for phrase in ("zero-thickness", "coaxial", "expanded open", "mesh"):
            self.assertIn(phrase, joined)


class TestProbeFedPatchInputValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.inputs = probe_fed_patch_inputs_from_openems_project(_load_cand_005())

    def test_rejects_feed_beyond_patch_centre(self) -> None:
        with self.assertRaisesRegex(ValueError, "feed_offset_mm"):
            probe_fed_patch_to_design_ir(replace(self.inputs, feed_offset_mm=15.0))

    def test_rejects_ground_smaller_than_patch(self) -> None:
        with self.assertRaisesRegex(ValueError, "ground plane"):
            replace(self.inputs, ground_length_mm=20.0).validate()

    def test_rejects_frequency_outside_sweep(self) -> None:
        with self.assertRaisesRegex(ValueError, "sweep"):
            replace(self.inputs, sweep_start_ghz=2.5).validate()

    def test_rejects_non_positive_dimension(self) -> None:
        with self.assertRaises(ValueError):
            ProbeFedPatchInputs(
                frequency_ghz=2.45, patch_length_mm=0, patch_width_mm=37.0, feed_offset_mm=5.0,
                ground_length_mm=40.0, ground_width_mm=49.0, substrate_height_mm=1.6,
                relative_permittivity=4.3, loss_tangent=0.02,
            ).validate()


if __name__ == "__main__":
    unittest.main()
