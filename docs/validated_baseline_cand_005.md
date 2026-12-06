# Validated openEMS Simulation Baseline — `cand_005`

**Status:** Frozen, validated **openEMS FDTD port-only simulation baseline** (`cand_005`, agent task `task-7061b2ebbec2`, `verification_status: VERIFIED_SIMULATION`, `evidence_kind: openems_fdtd`).

> **Scope Notice:** All values below come strictly from saved openEMS FDTD solver runs and artifacts on disk. These results are **not** CST-validated and **not** physically measured. Far-field (`nf2ff`) analysis was disabled, so gain, radiation pattern, and radiation efficiency remain **unavailable / not established**.

---

## 1. Milestone Git Commits

| Milestone | Commit | Summary |
| --- | --- | --- |
| Patch FDTD builder & experiment CLI | `22f22b8` | Added microstrip patch FDTD project builder, `OpenEMSRunner`, agent openEMS mode, and patch experiment workflow |
| Docker openEMS v0.37.0 backend & first real runs | `6d677f6` | Added Docker `prompt2cst/openems:v0.37.0` execution path and ran first real patch optimization (`cand_005`) |
| Multi-resolution mesh convergence | `81f1d74` | Added coarse/medium/fine mesh verification, solver log parsing, and reporting (`CONVERGED` on `cand_005`) |
| Multi-factor air-domain / PML convergence | `1fff940` | Added multi-factor air-padding verification with invariant mesh step (`CONVERGED` on `cand_005`) |

---

## 2. Candidate Geometry & Material Parameters (`cand_005`)

Source plan: `outputs/agent_patch_openems/candidates/cand_005/openems_plan.json` (canonical SHA-256 `5a2cabae127a66e184f8f4fd008eaca6a054f83b4d8cbcbfdbd7aed0c193be42`) and `outputs/agent_patch_openems/evaluation_summary.json`.

| Parameter | Value | Notes |
| --- | --- | --- |
| Topology / family | `patch` | Probe-fed rectangular microstrip patch (`openems-fdtd-v4`) |
| Patch length (`patch_length_mm`) | `28.1781 mm` | PEC plane `x in [-14.08905, 14.08905]` at `z = 1.6 mm` |
| Patch width (`patch_width_mm`) | `37.234 mm` | PEC plane `y in [-18.617, 18.617]` at `z = 1.6 mm` |
| Ground plane (`ground_length_mm x ground_width_mm`) | `40.1781 x 49.234 mm` | PEC plane at `z = 0.0 mm` |
| Substrate height (`substrate_height_mm`) | `1.6 mm` | Dielectric box `z in [0.0, 1.6]` |
| Substrate permittivity (`relative_permittivity`) | `4.3` | Analytical `er_eff = 4.0809` |
| Dielectric loss tangent (`loss_tangent`) | `0.02` | FR4-like lossy substrate |
| Feed offset (`feed_offset_mm`) | `8.6687 mm` | Vertical 50 Ω lumped port at `x = -5.42035 mm, y = 0.0 mm, z in [0.0, 1.6]` |
| Analytical feed microstrip width (`feed_width_mm`) | `3.1118 mm` | Recorded in `best_parameters`; FDTD excitation uses vertical lumped port |

---

## 3. Solver Configuration & Baseline EM Metrics (`cand_005`)

- **Solver / container:** `openEMS 64bit -- version v0.37.0`, `CSXCAD -- Version: v0.7.0` (`prompt2cst/openems:v0.37.0`).
- **Excitation & boundaries:** Gaussian pulse (`F0 = 2.45 GHz`), frequency sweep `2388.75–2511.25 MHz` (`501` points), `NrTS = 30000`, `EndCriteria = 1e-4` (`-40 dB`), `PML_8` on all 6 faces, `nf2ff = false`.
- **Baseline domain & mesh:** `simulation_box_mm = [102.9290, 111.9849, 65.9509]` mm (`~31.3755 mm` air padding per axis), `mesh_max_mm = 2.420894 mm`, `mesh_refinement_factor = 1.0`, grid `55 x 59 x 35` (`113,575` FDTD cells).
- **Baseline run convergence (`cand_005/solver.log`):** Reached `-42.42 dB` in `9,330` timesteps (`28.30 s`, `37.44 MCells/s`).

| Metric | Value | Requirement / Reference |
| --- | --- | --- |
| Target band / center frequency | `2.42–2.48 GHz` (`2.4500 GHz`) | Passed (`target_frequency`) |
| Resonant frequency (`f_res_ghz`) | `2.45294 GHz` | Within `2.4500 ± 0.030 GHz` |
| `S11` at resonance (`best_s11_db`) | `-13.0733 dB` | `<= -10.00 dB` (Passed) |
| `S11` at `2.45 GHz` (`target_s11_db_at_center`) | `-12.9661 dB` | `<= -10.00 dB` (Passed) |
| `-10 dB` impedance bandwidth | `38.71 MHz` | `2.433585–2.472295 GHz` (`1.58%`) |
| Input impedance at `2.45 GHz` | `34.0932 + 10.4746j Ω` | `VSWR = 1.5707` (Passed) |
| Input impedance at resonance | `33.4765 + 8.6033j Ω` | At `2.45294 GHz` |
| Gain / Radiation efficiency / Pattern | `Unavailable` | `nf2ff = false` (port-only) |

---

## 4. Mesh Convergence Evidence

Source: `outputs/mesh_convergence_cand_005/mesh_convergence.json` and `outputs/mesh_convergence_cand_005/mesh_convergence_report.md`.  
**Verdict:** `CONVERGED` (`geometry_invariant: true`; assessed on finest adjacent transition `medium -> fine`).

| Mesh | Factor | Step (mm) | Grid (`Cells`) | Timesteps (`Decay`) | Solver / Wall (s) | `f_res` (GHz) | `S11@res` (dB) | `S11@2.45` (dB) | BW (MHz) | `Zin@2.45` (Ω) | VSWR |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `coarse` | `0.75` | `3.2279` | `42x45x30` (`56,700`) | `9,367` (`-42.24 dB`) | `20.15` / `22.42` | `2.44804` | `-12.8998` | `-12.8502` | `37.24` | `32.39+6.65j` | `1.5855` |
| `medium` | `1.00` | `2.4209` | `55x59x35` (`113,575`) | `10,020` (`-46.44 dB`) | `106.00` / `108.16` | `2.45294` | `-13.1710` | `-13.0641` | `38.71` | `34.26+10.41j` | `1.5625` |
| `fine` | `1.50` | `1.6139` | `76x81x47` (`289,332`) | `11,310` (`-41.21 dB`) | `96.92` / `99.98` | `2.45343` | `-12.9112` | `-12.7813` | `38.71` | `34.45+11.90j` | `1.5846` |

- **`coarse -> medium`:** `|Δf_res| = 4.900 MHz`, `|ΔS11@res| = 0.2712 dB`, `|ΔS11@2.45| = 0.2139 dB`, `ΔBW = 1.47 MHz`, `|ΔZ@2.45| = 4.2032 Ω`, `ΔVSWR = 0.0230`.
- **`medium -> fine`:** `|Δf_res| = 0.490 MHz`, `|ΔS11@res| = 0.2598 dB`, `|ΔS11@2.45| = 0.2828 dB`, `ΔBW = 0.00 MHz`, `|ΔZ@2.45| = 1.4984 Ω`, `ΔVSWR = 0.0221` — all within configured tolerances (`|Δf_res| <= 10.0 MHz`, `|ΔS11@res| <= 1.5 dB`, `|ΔS11@2.45| <= 1.0 dB`, `|ΔZ| <= 10.0 Ω`, `|ΔVSWR| <= 0.25`, `|ΔBW| <= 10.0 MHz`).

---

## 5. Air-Domain / PML Convergence Evidence

Source: `outputs/domain_convergence_cand_005/domain_convergence.json` and `outputs/domain_convergence_cand_005/domain_convergence_report.md`.  
**Verdict:** `CONVERGED` (`geometry_invariant: true`, `mesh_step_invariant: true` at `2.420894 mm` / `factor = 1.0`, `cell_count_changed_due_to_domain_expansion: true`; assessed on `expanded_1.25 -> expanded_1.50` and `baseline -> expanded_1.50`).

| Domain | Factor | Padding / Axis (mm) | Box (mm) | Grid (`Cells`, `ΔCells`) | Timesteps (`Decay`) | Solver / Wall (s) | `f_res` (GHz) | `S11@res` (dB) | `S11@2.45` (dB) | BW (MHz) | `Zin@2.45` (Ω) | VSWR |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `baseline` | `1.00` | `31.38` | `102.9x112.0x66.0` | `55x59x35` (`113,575`, `+0`) | `8,220` (`-40.80 dB`) | `40.76` / `44.42` | `2.453185` | `-12.8009` | `-12.6931` | `38.71` | `33.61+10.66j` | `1.5942` |
| `expanded_1.25` | `1.25` | `39.22` | `118.6x127.7x81.6` | `61x65x42` (`166,530`, `+52,955`) | `10,050` (`-48.05 dB`) | `65.99` / `68.59` | `2.45294` | `-13.1847` | `-13.0759` | `38.71` | `34.29+10.42j` | `1.5613` |
| `expanded_1.50` | `1.50` | `47.06` | `134.3x143.4x97.3` | `67x71x49` (`233,093`, `+119,518`) | `9,840` (`-47.54 dB`) | `82.81` / `85.86` | `2.45294` | `-13.1501` | `-13.0428` | `38.71` | `34.23+10.43j` | `1.5642` |

- **`expanded_1.25 -> expanded_1.50`:** `|Δf_res| = 0.000 MHz`, `|ΔS11@res| = 0.0346 dB`, `|ΔS11@2.45| = 0.0331 dB`, `ΔBW = 0.00 MHz`, `|ΔZ@2.45| = 0.0647 Ω`, `ΔVSWR = 0.0029`.
- **`baseline -> expanded_1.50`:** `|Δf_res| = 0.245 MHz`, `|ΔS11@res| = 0.3492 dB`, `|ΔS11@2.45| = 0.3497 dB`, `ΔBW = 0.00 MHz`, `|ΔZ@2.45| = 0.6575 Ω`, `ΔVSWR = 0.0300`.

---

## 6. Explicit Scope & Limitations

1. **openEMS FDTD results only:** All electromagnetic quantities above are simulated results from `openEMS v0.37.0`; they are **not** CST Studio Suite validated and **not** physically measured on fabricated hardware.
2. **No far-field `nf2ff` evaluation:** Far-field post-processing was disabled (`nf2ff: false`) for all optimization, mesh-convergence, and domain-convergence runs.
3. **Unestablished radiation metrics:** Realized gain, directivity, 3D radiation pattern, front-to-back ratio, and radiation/total efficiency are **not established**.
4. **Physical & modeling assumptions:** Ideal PEC conductors, constant dispersive-free FR4 `εr = 4.3` / `tanδ = 0.02`, idealized single-cell vertical lumped probe feed (no SMA connector or solder transition), and zero PCB etching/thickness tolerances.

---

## 7. Local Raw Artifact Locations

- **Agent optimization run & frozen baseline (`cand_005`):**
  - `outputs/agent_patch_openems/evaluation_summary.json`
  - `outputs/agent_patch_openems/final_report.md`
  - `outputs/agent_patch_openems/agent_trace.jsonl`
  - `outputs/agent_patch_openems/candidates/cand_005/` (`openems_plan.json`, `run_openems.py`, `results.json`, `solver.log`)
- **Mesh convergence study:**
  - `outputs/mesh_convergence_cand_005/mesh_convergence.json`
  - `outputs/mesh_convergence_cand_005/mesh_convergence_report.md`
  - Raw runs: `outputs/mesh_convergence_cand_005/01_coarse_factor_0.75/`, `02_medium_factor_1.00/`, `03_fine_factor_1.50/`
- **Air-domain / PML convergence study:**
  - `outputs/domain_convergence_cand_005/domain_convergence.json`
  - `outputs/domain_convergence_cand_005/domain_convergence_report.md`
  - Raw runs: `outputs/domain_convergence_cand_005/01_baseline_factor_1.00/`, `02_expanded_1.25_factor_1.25/`, `03_expanded_1.50_factor_1.50/`
