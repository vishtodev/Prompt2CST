# CST run of the frozen `cand_005` patch (first result, not an agreement study)

**Status:** one completed CST 2026 Learning Edition time-domain run of the
cand_005 geometry, executed by Prompt2CST through `CSTBridge` and the
approval-gated `PlanService`. The comparison with the openEMS baseline reports
raw differences only; **agreement between the solvers has not been
established.** The openEMS baseline itself is documented in
[validated_baseline_cand_005.md](validated_baseline_cand_005.md) and was not
modified.

## Run record

| Item | Value |
| --- | --- |
| Date (UTC) | 2026-12-08, plan approved 04:47:09, run completed ~04:48:15 |
| Software | CST Studio Suite 2026 Learning Edition (build 2026.4), Prompt2CST 0.5.0b1, Python 3.11.17 |
| COM ProgID | `CST DESIGN ENVIRONMENT_AMD64.Application.2026` (per-user registration, `registered_fallback`) |
| Source design | `outputs/agent_patch_openems/candidates/cand_005/openems_plan.json`, canonical SHA-256 `5a2cabae127a66e184f8f4fd008eaca6a054f83b4d8cbcbfdbd7aed0c193be42` (read-only, unchanged) |
| Plan | `b80d54ce53884de1bf63d187bdac416a`, approval/content hash `44a830b343270706ee4002943083299b3977902b52e34da7c1b4f08f0ee48075` |
| DesignIR SHA-256 | `7ea1091e009d0bcd8d373517984b31f5efd068a7a5ea9b366c1216f135606152` |
| Approval | explicit, recorded as `user (chat approval, 2026-12-08)`; single-use, consumed by execution `0a2c4c2f609443b6bd9495cd53f64be5` |
| Command | `python -m prompt2cst.cli cst-probe-patch-run --plan-id b80d54ce… --approval-hash 44a830b3… --approve` |
| Solver | CST HF time domain, `Solver().Start()` returned `1`, 35.95 s |
| Sweep | 2.2–2.7 GHz, 1,001 samples, 0.50 MHz spacing |
| Boundaries | expanded open on all faces; CST default mesh (no mesh settings in the plan) |
| Exports | ASCII `S1,1/abs,dB` (SHA-256 `f26e4b27…d02a`) and Touchstone MA, 50 Ω (SHA-256 `936a023f…f8f0`); consistent to 2.1e-6 dB |

The CST Touchstone header records the simulated parameters:
`patch_length_mm=28.1781`, `patch_width_mm=37.234`, `feed_offset_mm=8.6687`,
`ground_length_mm=40.1781`, `ground_width_mm=49.234`,
`substrate_height_mm=1.6`, `metal_thickness_mm=0.035`. These match cand_005.

## Results and raw differences

Both columns use the same sampled definitions from `prompt2cst.rf_metrics`:
resonance and S11 at the nearest sample, and the −10 dB band containing
f0 = 2.45 GHz.

| Metric | openEMS cand_005 | CST (this run) | Δ (CST − openEMS) |
| --- | ---: | ---: | ---: |
| Resonant frequency | 2.45294 GHz | 2.42600 GHz | −26.9 MHz (−1.10 %) |
| S11 at resonance | −13.0733 dB | −13.4182 dB | −0.34 dB |
| S11 at 2.45 GHz | −12.9661 dB | −9.0273 dB | +3.94 dB |
| −10 dB bandwidth containing 2.45 GHz | 38.71 MHz | unavailable (S11 at 2.45 GHz is above −10 dB) | — |
| Zin at resonance | 33.4765 + j8.6033 Ω | 34.4301 + j9.2715 Ω | +0.95 / +0.67 Ω |
| VSWR at resonance | 1.5707 | 1.5424 | −0.03 |
| Zin at 2.45 GHz | 34.0932 + j10.4746 Ω | 23.8722 − j0.2040 Ω | −10.22 / −10.68 Ω |
| VSWR at 2.45 GHz | — | 2.0945 | — |

For context only (not one of the defined metrics): the CST sampled −10 dB band
around its own resonance is 2.4070–2.4455 GHz, 38.5 MHz wide, compared with
openEMS's 2.433585–2.472295 GHz (38.71 MHz).

## Interpretation and limits

- At resonance the two solvers are close: S11 depth within 0.34 dB, input
  impedance within about 1 Ω. CST resonates about 27 MHz (1.1 %) lower. Most of
  the difference at 2.45 GHz follows from that shift, which moves 2.45 GHz just
  outside the CST −10 dB band.
- This is **one unconverged CST run**. No CST mesh-convergence or
  boundary-distance study has been done, so the shift cannot yet be attributed
  to modelling differences or to discretisation.
- Known modelling differences: 0.035 mm PEC bricks in CST against zero-thickness
  sheets in openEMS; an ideal discrete port in both, with no coaxial probe;
  CST expanded-open boundaries against openEMS PML_8 with a quarter-wave airbox;
  different meshes (CST FIT hexahedral, openEMS FDTD).
- No far-field, gain or efficiency was computed. No hardware was measured.

## Follow-up

A CST mesh-convergence study (8 December 2026) is recorded in
[cst_mesh_convergence_cand_005.md](cst_mesh_convergence_cand_005.md). At 96,624
cells CST resonates at 2.43950 GHz, halving the offset to openEMS to −13.4 MHz.
The run above is unchanged.

## Next steps

1. Run a CST mesh-convergence study (for example, increasing lines per
   wavelength) within the Learning Edition's 100,000-cell limit.
2. Vary the CST open-boundary added space to separate boundary effects.
3. If the shift persists, test the metal-thickness difference by matching the
   openEMS sheet model as closely as CST allows.

Raw artifacts (gitignored) are in `outputs/cst_validation_cand_005/`:
`validation_report.md`, `validation_summary.json`, `cst_metrics.json`, the
ASCII and Touchstone exports, and the CST project `cst_validation_cand_005.cst`.
