"""Tests for CST ASCII / Touchstone export parsing and fresh-export detection.

No CST is used: the parsers read local files, and extract_results runs with
only the COM application boundary replaced.
"""

from __future__ import annotations

import math
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from prompt2cst import cst_bridge
from prompt2cst.cst_bridge import (
    CSTBridge,
    CSTExportError,
    parse_cst_ascii_curve,
    parse_touchstone_s1p,
    read_cst_ascii_curve,
)

CST_ASCII = (
    "        Frequency / GHz                S1,1/abs,dB\n"
    "----------------------------------------------------------------------\n"
    "                    2.40                      -8.2116532\n"
    "                    2.45                     -15.6200000\n"
    "                    2.50                      -3.1000000\n"
)


class _Files:
    def __init__(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def close(self) -> None:
        self._tmp.cleanup()


class TestAsciiExport(unittest.TestCase):
    def setUp(self) -> None:
        self.files = _Files()

    def tearDown(self) -> None:
        self.files.close()

    def test_cst_header_format(self) -> None:
        curve = read_cst_ascii_curve(self.files.write("a.txt", CST_ASCII))
        self.assertEqual(curve["frequency_unit"], "GHz")
        self.assertEqual(curve["value_label"], "S1,1/abs,dB")
        self.assertTrue(curve["value_is_db"])
        self.assertEqual([p["frequency_ghz"] for p in curve["points"]], [2.40, 2.45, 2.50])
        self.assertEqual(parse_cst_ascii_curve(self.files.write("b.txt", CST_ASCII)), curve["points"])

    def test_quoted_header_and_mhz_unit(self) -> None:
        text = '#"Frequency / MHz"\t"S1,1 [Magnitude in dB]"\n#----\n2400\t-8\n2450\t-15\n'
        curve = read_cst_ascii_curve(self.files.write("q.txt", text))
        self.assertAlmostEqual(curve["points"][1]["frequency_ghz"], 2.45)
        self.assertTrue(curve["value_is_db"])

    def test_linear_magnitude_is_not_db(self) -> None:
        text = "Frequency / GHz    S1,1/abs\n2.4 0.5\n2.5 0.4\n"
        self.assertFalse(read_cst_ascii_curve(self.files.write("lin.txt", text))["value_is_db"])

    def test_rejections(self) -> None:
        cases = {
            "nan": ("Frequency / GHz  S1,1/abs,dB\n2.4 -5\n2.45 nan\n", "non-finite"),
            "three_columns": ("Frequency / GHz  S1,1\n2.4 0.1 0.2\n", "numeric columns"),
            "decreasing": ("Frequency / GHz  S1,1/abs,dB\n2.5 -5\n2.4 -6\n", "strictly increasing"),
            "duplicate": ("Frequency / GHz  S1,1/abs,dB\n2.4 -5\n2.4 -6\n", "strictly increasing"),
            "no_header": ("2.4 -5\n2.5 -6\n", "header"),
            "two_blocks": (CST_ASCII + CST_ASCII, "multiple curve blocks"),
            "malformed": ("Frequency / GHz  S1,1/abs,dB\n2.4 abc\n", "malformed"),
            "bad_unit": ("Frequency / furlongs  S1,1/abs,dB\n2.4 -5\n", "Unsupported frequency unit"),
        }
        for name, (text, fragment) in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(ValueError, fragment):
                    read_cst_ascii_curve(self.files.write(f"{name}.txt", text))

    def test_export_error_is_a_value_error(self) -> None:
        self.assertTrue(issubclass(CSTExportError, ValueError))


class TestTouchstoneExport(unittest.TestCase):
    def setUp(self) -> None:
        self.files = _Files()

    def tearDown(self) -> None:
        self.files.close()

    def _gamma(self, point) -> complex:
        return complex(point["gamma_re"], point["gamma_im"])

    def test_complex_formats_agree(self) -> None:
        g = complex(0.3, -0.4)
        mag, ang = abs(g), math.degrees(math.atan2(g.imag, g.real))
        texts = {
            "ri": f"# GHz S RI R 50\n2.45 {g.real} {g.imag}\n",
            "ma": f"# GHz S MA R 50\n2.45 {mag} {ang}\n",
            "db": f"# GHz S DB R 50\n2.45 {20 * math.log10(mag)} {ang}\n",
        }
        for name, text in texts.items():
            with self.subTest(name):
                (point,) = parse_touchstone_s1p(self.files.write(f"{name}.s1p", text))
                self.assertAlmostEqual(self._gamma(point).real, g.real, places=12)
                self.assertAlmostEqual(self._gamma(point).imag, g.imag, places=12)
                self.assertEqual(point["reference_impedance_ohm"], 50.0)

    def test_option_order_units_reference_and_comments(self) -> None:
        text = "! CST export\n# R 75 RI S Hz\n2450000000 0.1 0.2 ! inline note\n2460000000 0.1 0.3\n"
        points = parse_touchstone_s1p(self.files.write("o.s1p", text))
        self.assertAlmostEqual(points[0]["frequency_ghz"], 2.45)
        self.assertEqual(points[0]["reference_impedance_ohm"], 75.0)
        self.assertEqual(len(points), 2)

    def test_defaults_when_option_tokens_missing(self) -> None:
        (point,) = parse_touchstone_s1p(self.files.write("d.s1p", "# GHz\n2.45 0.5 90\n"))
        self.assertAlmostEqual(self._gamma(point).imag, 0.5, places=12)  # MA default
        self.assertEqual(point["reference_impedance_ohm"], 50.0)

    def test_touchstone_v2_reference_keyword(self) -> None:
        text = ("[Version] 2.0\n# GHz S RI R 50\n[Number of Ports] 1\n[Reference] 75\n"
                "[Network Data]\n2.45 0.1 0.0\n[End]\n")
        (point,) = parse_touchstone_s1p(self.files.write("v2.s1p", text))
        self.assertEqual(point["reference_impedance_ohm"], 75.0)

    def test_rejections(self) -> None:
        cases = {
            "z_params": ("# GHz Z RI R 50\n2.45 10 5\n", "not S"),
            "two_port": ("[Number of Ports] 2\n# GHz S RI R 50\n2.45 0.1 0.1\n", "one-port"),
            "nan": ("# GHz S RI R 50\n2.45 nan 0.1\n", "non-finite"),
            "five_values": ("# GHz S RI R 50\n2.45 0.1 0.1 0.2 0.2\n", "needs 3"),
            "malformed": ("# GHz S RI R 50\n2.45 0.1 x\n", "malformed"),
            "decreasing": ("# GHz S RI R 50\n2.46 0.1 0.1\n2.45 0.1 0.1\n", "strictly increasing"),
            "zero_reference": ("# GHz S RI R 0\n2.45 0.1 0.1\n", "positive"),
            "bad_option": ("# GHz S RI Q 50\n2.45 0.1 0.1\n", "unsupported Touchstone option"),
        }
        for name, (text, fragment) in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(ValueError, fragment):
                    parse_touchstone_s1p(self.files.write(f"{name}.s1p", text))


REAL_EXPORT = Path(__file__).parent / "fixtures" / "cst2026_le_export"


class TestRealCst2026Exports(unittest.TestCase):
    """Formats written by CST Studio Suite 2026 Learning Edition (preflight dipole, 6 Dec 2026).

    The fixtures are an excerpt (every 10th of 1,001 samples, headers intact) of
    files exported through Prompt2CST's own RunScript macro.  They pin the real
    export format; they are not used as a design result.
    """

    def test_ascii_header_and_samples(self) -> None:
        curve = read_cst_ascii_curve(REAL_EXPORT / "dipole_s11.txt")
        self.assertEqual(curve["frequency_unit"], "GHz")
        self.assertEqual(curve["value_label"], "S1,1/abs,dB")
        self.assertTrue(curve["value_is_db"])
        points = curve["points"]
        self.assertEqual(len(points), 101)
        self.assertEqual((points[0]["frequency_ghz"], points[-1]["frequency_ghz"]), (2.0, 3.0))
        self.assertAlmostEqual(points[0]["value"], -8.2116532)

    def test_touchstone_header_comments_and_format(self) -> None:
        points = parse_touchstone_s1p(REAL_EXPORT / "dipole_s11.s1p")
        self.assertEqual(len(points), 101)
        self.assertEqual(points[0]["reference_impedance_ohm"], 50.0)
        # First row: 0.3885235 at -61.16452 degrees (MA format).
        g = complex(points[0]["gamma_re"], points[0]["gamma_im"])
        self.assertAlmostEqual(abs(g), 0.3885235, places=7)
        self.assertAlmostEqual(math.degrees(math.atan2(g.imag, g.real)), -61.16452, places=5)

    def test_ascii_and_touchstone_agree_and_metrics_are_valid(self) -> None:
        from prompt2cst.rf_metrics import sampled_s11_metrics

        curve = read_cst_ascii_curve(REAL_EXPORT / "dipole_s11.txt")
        touchstone = parse_touchstone_s1p(REAL_EXPORT / "dipole_s11.s1p")
        metrics = sampled_s11_metrics(curve["points"], touchstone, f0_ghz=2.45)
        self.assertTrue(metrics["data_valid"], metrics["data_errors"])
        self.assertEqual(metrics["consistency"]["status"], "consistent")
        self.assertLess(metrics["consistency"]["max_abs_delta_db"], 1e-4)
        self.assertIsNotNone(metrics["zin_at_resonance_real_ohm"])


class TestExtractResultsFreshness(unittest.TestCase):
    """Stale exports from an earlier run must never be read as new results."""

    def _run(self, root: Path, write_exports: bool):
        project = root / "proj.cst"
        project.write_bytes(b"x")
        txt = root / "proj_t_s11_extracted.txt"
        s1p = root / "proj_t_s11_extracted.s1p"
        txt.write_text(CST_ASCII, encoding="utf-8")  # stale leftovers
        s1p.write_text("# GHz S RI R 50\n2.45 0.1 0.1\n", encoding="utf-8")
        app = MagicMock()

        def run_script(_path):
            if write_exports:
                txt.write_text(CST_ASCII.replace("-15.62", "-16.62"), encoding="utf-8")
                s1p.write_text("# GHz S RI R 50\n2.40 0.2 0.1\n2.45 0.1 0.1\n2.50 0.2 0.1\n", encoding="utf-8")

        app.Active3D.return_value.RunScript.side_effect = run_script
        ctx = MagicMock()
        ctx.__enter__.return_value = app
        with patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv)), \
                patch.object(CSTBridge, "_application", return_value=ctx):
            return CSTBridge(output_dir=root).extract_results(project, artifact_tag="t")

    def test_stale_exports_are_ignored(self) -> None:
        with TemporaryDirectory() as tmp:
            result = self._run(Path(tmp), write_exports=False)
        raw = result["raw_extracted"]
        self.assertEqual(raw["ascii_s11_db"], [])
        self.assertEqual(raw["touchstone_s11"], [])
        self.assertEqual(len(raw["stale_exports_ignored"]), 2)
        self.assertIn("s11_db", result["unavailable"])

    def test_fresh_exports_are_parsed_with_label(self) -> None:
        with TemporaryDirectory() as tmp:
            result = self._run(Path(tmp), write_exports=True)
        raw = result["raw_extracted"]
        self.assertEqual(len(raw["ascii_s11_db"]), 3)
        self.assertAlmostEqual(raw["ascii_s11_db"][1]["value"], -16.62)
        self.assertEqual(len(raw["touchstone_s11"]), 3)
        self.assertTrue(raw["ascii_value_is_db"])
        self.assertEqual(raw["stale_exports_ignored"], [])

    def test_same_size_same_mtime_rewrite_is_still_fresh(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "proj.cst"
            project.write_bytes(b"x")
            txt = root / "proj_t_s11_extracted.txt"
            txt.write_text(CST_ASCII, encoding="utf-8")
            stamp = txt.stat().st_mtime_ns
            app = MagicMock()

            def rewrite(_path):
                txt.write_text(CST_ASCII.replace("-15.62", "-16.62"), encoding="utf-8")
                os.utime(txt, ns=(stamp, stamp))  # same size, same timestamp

            app.Active3D.return_value.RunScript.side_effect = rewrite
            ctx = MagicMock()
            ctx.__enter__.return_value = app
            with patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv)), \
                    patch.object(CSTBridge, "_application", return_value=ctx):
                result = CSTBridge(output_dir=root).extract_results(project, artifact_tag="t")
        self.assertEqual(result["raw_extracted"]["stale_exports_ignored"], [])
        self.assertAlmostEqual(result["raw_extracted"]["ascii_s11_db"][1]["value"], -16.62)

    def test_malformed_export_reports_error(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "proj.cst"
            project.write_bytes(b"x")
            txt = root / "proj_t_s11_extracted.txt"
            app = MagicMock()
            app.Active3D.return_value.RunScript.side_effect = lambda _p: txt.write_text(
                "Frequency / GHz  S1,1/abs,dB\n2.4 nan\n", encoding="utf-8")
            ctx = MagicMock()
            ctx.__enter__.return_value = app
            with patch.object(cst_bridge, "os", SimpleNamespace(name="nt", getenv=os.getenv)), \
                    patch.object(CSTBridge, "_application", return_value=ctx):
                result = CSTBridge(output_dir=root).extract_results(project, artifact_tag="t")
        self.assertEqual(result["status"], "error")
        self.assertIn("non-finite", result["error"])


if __name__ == "__main__":
    unittest.main()
