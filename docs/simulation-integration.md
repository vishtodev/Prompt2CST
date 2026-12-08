# Electromagnetic Simulation Integrations

Prompt2CST integrates with two external electromagnetic solvers while keeping core planning, validation, and testing runnable offline.

## 1. openEMS FDTD Backend (`src/prompt2cst/openems_backend.py`)

- **Implemented**:
  - Deterministic PIFA mesh/domain generation (`pifa_dimensions`, `build_project`, `write_project`).
  - Stale-result hygiene: unlinks stale `results.json` prior to solver execution (`0429b48`) so failed runs never return cached outputs.
  - S11 sweep extraction, resonant frequency detection, complex `Zin`, and `-10 dB` bandwidth calculation (`sampled_s11_band`).
  - CLI utilities: `openems-build-pifa`, `openems-run`, `openems-search-pifa`, `openems-verify-mesh`, and `openems-verify-domain`.
- **Baseline**:
  - The frozen probe-fed patch baseline `cand_005` is documented in [validated_baseline_cand_005.md](validated_baseline_cand_005.md).
- **Host Requirement**:
  - Requires `openEMS` and `CSXCAD` Python bindings installed on the execution host (`prompt2cst doctor` checks availability).

## 2. CST Studio Suite 2026 COM Integration (`cst_compiler.py`, `cst_bridge.py`)

- **Implemented**:
  - Deterministic History List VBA generation compiled strictly from canonical `DesignIR`.
  - Read-only preview vs. immutable SHA-256 plan approval gate (`PlanService`).
  - Windows `pywin32` COM automation bridge creating new projects and halting immediately at the exact failing step without claiming partial success.
  - Bounded live CST commands: `cst-dipole-link`, `cst-pifa-impedance-link`, `cst-pifa-frequency-optimize`, and `cst-pifa-impedance-optimize`.
- **Host Requirement**:
  - Windows OS + licensed **CST Studio Suite 2026** + active local COM registration.

## 3. Verified EM Results & Future Plots Placeholder

*(No synthetic CST or fabricated S11 plots are bundled in this repository. Genuine CST / openEMS convergence charts and return-loss plots from future live solver verification runs will be linked in this section with raw metadata and project provenance.)*

- Recorded GUI workspace view: [screenshots/prompt2cst-workspace.png](screenshots/prompt2cst-workspace.png)
- First CST run of cand_005: [cst_validation_cand_005.md](cst_validation_cand_005.md)
- CST mesh-convergence study: [cst_mesh_convergence_cand_005.md](cst_mesh_convergence_cand_005.md)
