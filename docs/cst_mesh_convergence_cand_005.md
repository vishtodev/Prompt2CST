# CST mesh-convergence study of the frozen `cand_005` patch

**Status:** five CST 2026 Learning Edition time-domain runs completed on
8 December 2026, executed by Prompt2CST through `PlanService` and `CSTBridge`
(`cst-mesh-study-run`). The resonant frequency meets the pre-registered
convergence tolerance. S11 depth and input reactance meet it step by step but
are still drifting. **CST/openEMS agreement is not claimed.** The modelling
differences listed in [cst_validation_cand_005.md](cst_validation_cand_005.md)
have not been assessed. cand_005 and the original CST run folder were not
modified.

## Set-up

| Item | Value |
| --- | --- |
| Study folder | `outputs/cst_mesh_convergence_cand_005_20261208T051614Z/` (gitignored) |
| Manifest SHA-256 (approval binding) | `d3bcddca3117cf8d32bc4b75cb374603e76322dffe3d47d0bb0d56123a66a250` |
| Approval | explicit user approval of that manifest, 2026-12-08; one single-use PlanService approval per level |
| Source design | cand_005, canonical SHA-256 `5a2cabae…3be42`; every level identical apart from the mesh (checked by hash) |
| Solver / sweep | CST HF time domain, 2.2–2.7 GHz, 1,001 samples (0.5 MHz) |
| Controlled variable | CST hexahedral mesh: `StepsPerWaveNear/Far` (cells per wavelength) and `StepsPerBoxNear` (cells per max box edge) |
| Cell counts | read from each level's own CST `Result/Model.log` |
| Run time | 10:47–10:51 IST, every level reached the −40 dB steady-state criterion |

Tolerances were fixed in the manifest before any run. Between consecutive
levels: resonance 5 MHz; S11 at resonance 0.5 dB; S11 at 2.45 GHz 1.0 dB;
Re and Im Zin at resonance 2 Ω each. The verdict rule: "converged" means at
least three completed levels, strictly increasing cell counts, steady state
everywhere, and the finest adjacent pair within every tolerance.

## Results (actual CST output)

| Level | Cells/λ | Cells/box edge | Mesh cells | Solver time | f_res (sampled) | f_res (parabolic) | S11 @ res | S11 @ 2.45 GHz | Zin @ res | −10 dB BW containing 2.45 GHz |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| L1 | 10 | 13 | 27,132 | 21 s | 2.43050 GHz | 2.43048 GHz | −13.497 dB | −10.063 dB | 34.59 + j9.29 Ω | 38.5 MHz |
| L2 | 13 | 17 | 45,000 | 17 s | 2.43050 GHz | 2.43067 GHz | −13.357 dB | −10.035 dB | 34.58 + j9.85 Ω | 38.5 MHz |
| L3 | 16 | 21 | 64,064 | 35 s | 2.43500 GHz | 2.43500 GHz | −13.152 dB | −10.904 dB | 34.45 + j10.42 Ω | 37.0 MHz |
| L4 | 19 | 25 | 76,384 | 30 s | 2.43950 GHz | 2.43966 GHz | −13.006 dB | −11.812 dB | 34.47 + j11.05 Ω | 36.5 MHz |
| L5 | 22 | 29 | 96,624 | 26 s | 2.43950 GHz | 2.43960 GHz | −12.827 dB | −11.658 dB | 34.35 + j11.53 Ω | 35.5 MHz |

For reference, the first run with CST's default mesh (19,584 cells,
[cst_validation_cand_005.md](cst_validation_cand_005.md)) resonated at
2.4260 GHz, which fits the same trend.

| Pair | Δf_res | ΔS11 @ res | ΔS11 @ 2.45 GHz | ΔRe Zin | ΔIm Zin |
| --- | ---: | ---: | ---: | ---: | ---: |
| L1 → L2 | 0.0 MHz | +0.14 dB | +0.03 dB | −0.01 Ω | +0.56 Ω |
| L2 → L3 | +4.5 MHz | +0.21 dB | −0.87 dB | −0.14 Ω | +0.57 Ω |
| L3 → L4 | +4.5 MHz | +0.15 dB | −0.91 dB | +0.03 Ω | +0.63 Ω |
| L4 → L5 | 0.0 MHz (−0.06 MHz parabolic) | +0.18 dB | +0.15 dB | −0.13 Ω | +0.48 Ω |

## Verdict

**Pre-registered verdict: converged.** The finest pair, L4 → L5, is within
every tolerance.

Qualifications, which are diagnostics outside the pre-registered rule:

- **Resonance has plateaued.** The parabolic-vertex resonance changes by
  −0.06 MHz from L4 to L5, after +4.3 and +4.7 MHz in the two previous steps.
- **S11 depth and input reactance have not plateaued.** They change in the same
  direction at every step, by about +0.15–0.2 dB and +0.5–0.6 Ω, with no
  sign of decay. Each step passes only because it is smaller than the
  tolerance; Im Zin has moved 2.24 Ω in total. Asymptotic convergence of
  these quantities is not demonstrated.
- **No finer level is possible here.** L5 used 96,624 cells, 97 % of the
  Learning Edition's 100,000-cell limit, so the trend cannot be confirmed with
  this licence.

## What this says about the CST/openEMS difference

| | Resonance | Δ vs openEMS 2.45294 GHz |
| --- | ---: | ---: |
| CST default mesh (19,584 cells) | 2.42600 GHz | −26.9 MHz |
| CST L5 (96,624 cells) | 2.43950 GHz | −13.4 MHz |

About half of the original −26.9 MHz offset came from the coarse default CST
mesh. The remaining ~13 MHz (−0.55 %) is not explained by mesh density at the
resolutions reachable here. It is consistent with, but not yet attributed to,
the known modelling differences: 0.035 mm metal bricks against zero-thickness
sheets, CST expanded-open boundaries against openEMS PML, and the different
port models. The openEMS baseline has its own discretisation uncertainty
(about 0.5 MHz between its medium and fine meshes).

## Next steps

1. Assess the modelling differences one at a time in CST, each as a separate
   approved plan at the L4/L5 mesh: metal thickness (thin sheet against
   0.035 mm), open-boundary added space, and port type.
2. To confirm the impedance trend beyond the Learning Edition limit, use a
   full CST licence or local mesh refinement around the patch and feed.
3. Only then compare CST and openEMS for agreement.

Raw artifacts (gitignored, `outputs/cst_mesh_convergence_cand_005_20261208T051614Z/`):

- `manifest.json`;
- `study_summary.json`;
- `mesh_convergence_report.md`;
- the plots `resonance_vs_cells.png`, `s11_vs_cells.png` and `s11_curves.png`;
- one folder per level, holding the CST project, raw ASCII and Touchstone exports, `validation_summary.json` and `validation_report.md`.
