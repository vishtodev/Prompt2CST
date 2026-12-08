# Deterministic CST compiler

`prompt2cst.cst_compiler` converts validated DesignIR into an ordered tuple of
labelled CST History List operations. Identical DesignIR produces identical
normalized history.

Modules separate parameters, materials, primitives, booleans, transforms,
ports, boundaries, solvers, mesh, monitors, sweeps, optimization, and output
metadata. Verified legacy syntax is reused for units, materials, bricks,
cylinders, discrete ports, frequency ranges, boundaries, and monitors.

Boolean compilation uses `Solid.Add`, `Solid.Subtract`, and `Solid.Intersect`.
Transform compilation supports translate, rotate, mirror, scale, duplicate,
linear array, rename, and delete. CST 2026 inspection is still required for
the transform and sweep command variants on the target installation.

Unsupported primitives fail capability validation before compilation. The
compiler never accepts raw VBA, COM statements, Python, JavaScript, or shell
content and never emits `Solver.Start`.

## Adding a primitive or Boolean operation

1. Confirm exact CST 2026 History List syntax in a controlled project.
2. Add schema and deterministic geometry validation.
3. Add or enable the capability registry entry.
4. Add the compiler function and deterministic fixture/snapshot.
5. Run offline tests and inspect the generated History List in CST 2026.

## Probe-fed rectangular patch builder

`prompt2cst.probe_fed_patch` builds DesignIR for a probe-fed rectangular
microstrip patch. It is separate from the legacy `patch_to_design_ir`
adapter, which creates an inset microstrip-fed patch with no excitation and is
not equivalent.

- `probe_fed_patch_inputs_from_openems_project()` adapts an openEMS `patch`
  project (for example the frozen `cand_005` plan) and raises `ValueError` for
  any topology it cannot represent exactly: non-centred boxes, extra
  primitives, a non-vertical feed, a feed off `y = 0`, or a feed that does not
  run from ground to patch.
- `probe_fed_patch_to_design_ir()` emits parameterised substrate, ground and
  patch bricks plus one 50-ohm `discrete_port` from the ground top face
  (`z = 0`) to the patch underside (`z = substrate_height_mm`) at
  `x = -patch_length_mm / 2 + feed_offset_mm`, `y = 0`. The patch length is
  along `x` and the width along `y`, the same as in the openEMS builder.
- The solver is `time_domain` over `2.2–2.7 GHz` by default. The CST transient
  solver is the path proven live on CST 2026, including the Learning Edition
  (preflight on 6 December 2026), and it belongs to the same method family as the
  openEMS FDTD baseline. `solver_type="frequency_domain"` (CLI `--solver
  frequency_domain`) is available, but its `FDSolver().Start()` call is not
  live-verified. Changing the solver changes the plan content and therefore the
  approval hash. Boundaries are `expanded open` and no far-field monitor is
  added.

Known modelling differences from openEMS `cand_005` are recorded in the
DesignIR `warnings`:

- patch and ground are 0.035 mm PEC bricks rather than zero-thickness sheets;
- the feed is an ideal discrete port, not a physical coaxial probe;
- the boundaries are CST expanded open rather than PML_8 with a quarter-wave
  airbox;
- the solvers and meshes differ, and no CST mesh-convergence study has been run.

Offline tests in `tests/test_probe_fed_patch.py` check geometry, materials,
feed position, port history and determinism. They use
`tests/fixtures/cand_005_openems_plan.json`, a byte-identical copy of the frozen
plan (canonical SHA-256 `5a2cabae…3be42`). The tests do not establish physical
validity, which requires a real CST solve run through Prompt2CST's own bridge.

### CLI validation workflow

All CST access goes through Prompt2CST's `CSTBridge` and the approval-gated
`PlanService`. Nothing writes to CST without a stored plan, explicit approval
and an exact content-hash match.

```powershell
.\.venv\Scripts\python.exe -m prompt2cst.cli cst-preflight --solver-test
.\.venv\Scripts\python.exe -m prompt2cst.cli cst-probe-patch-plan
.\.venv\Scripts\python.exe -m prompt2cst.cli cst-probe-patch-run --plan-id <id> --approval-hash <hash> --approve
```

1. `cst-preflight` identifies the installed CST edition from the Windows
   uninstall registry (read-only). If the installed product is CST Studio Suite
   **Learning Edition**, the report lists the limitations recorded in
   `cst_bridge.LEARNING_EDITION_LIMITATIONS`. The Learning Edition installer
   registers no COM server, but the design environment can register itself per
   user (see below). Its installed help
   (`general/student/student_edition_-_limitations.htm`) excludes
   history-block editing, macros, command-line start and optimization, and
   caps the mesh at 100 000 hexahedral cells. Prompt2CST writes geometry and
   exports results through those features, so a full licence may still be
   required even when the COM connection works. If a Learning Edition is
   detected and COM is registered, the check continues with a warning.

   **COM ProgID resolution.** `CSTBridge` uses `CSTStudio.Application.2026`
   when it is registered. Otherwise it falls back to
   `CST DESIGN ENVIRONMENT_AMD64.Application.2026`, but only when that name's
   `CLSID` is CST's application class
   `{8EBCF4DB-32F7-4228-9EBD-5D080CB42026}`. That is the name CST's own
   per-user registration writes:

   ```powershell
   & "C:\Program Files\CST Studio Suite 2026\AMD64\CST DESIGN ENVIRONMENT_AMD64.exe" -regserverperuser
   ```

   `-unregserverperuser` removes it. An explicit `progid=` argument or
   `PROMPT2CST_CST_PROGID` always takes precedence. `status()` reports the
   choice in `progid_source` (`default`, `registered_fallback`, `argument` or
   `environment`). `progid_resolution` records what each candidate looked like
   (`registered`, `not_visible`, `clsid_mismatch`, `selected` or
   `resolution_error`). Both commands accept `--progid` to pin the name.

   Windows hides per-user COM registrations from elevated (Administrator)
   processes. When the name is missing, the process is elevated and a
   per-user registration exists under `HKCU\Software\Classes`, `status()`
   says so, and preflight stops with `status: blocked_elevated_process`. Run
   Prompt2CST from a non-elevated terminal in that case. A Learning Edition
   with no registration at all stops with `status: com_not_registered` and the
   registration command. On the Learning Edition the fallback restores only the
   COM connection. Whether that edition accepts History List writes and macro
   exports is still unverified. Otherwise, `cst-preflight`
   checks COM registration and connection, then creates and
   saves a test project. With `--solver-test` it also builds and solves the
   transient-solver dipole already proven on CST 2026, which is the only step
   that exercises solver licence checkout. It stops at the first failing step,
   records the exact error, and writes `outputs/cst_preflight/preflight_report.json`.
2. `cst-probe-patch-plan` never connects to CST. It verifies the frozen openEMS
   plan's canonical SHA-256 (`--expected-sha256`), adapts it to probe-fed
   DesignIR and stores an immutable preview plan under
   `<output-dir>/.prompt2cst-state/`.
3. `cst-probe-patch-run` checks the output directory, verifies the stored plan,
   records the approval and consumes it (an approval cannot be reused), then
   executes the plan in a new CST project. It starts the solver named in the
   plan, exports `S1,1` as ASCII and Touchstone, and writes these files:
   - `design_ir.json`
   - `simulation_config.json`
   - `cst_metrics.json` (only when valid)
   - `validation_summary.json`
   - `validation_report.md`

The run stops at the first failing stage and records it. These cases are
rejected before any CST call:

- an unsafe output directory (`unsafe_output_dir`, nothing written);
- a missing, tampered or malformed plan ID, or a plan that isn't a probe-fed
  patch plan (`plan_rejected`);
- an approval hash mismatch (`approval_hash_mismatch`);
- a stale, invalidated or already-consumed plan (the approval stage fails).

`status: completed` and `evidence_kind: CST_SIMULATION` are set only when all of
the following hold:

- the solver reported completion;
- fresh exports were parsed;
- the ASCII curve is labelled dB;
- the S11 samples are valid.

**Output protection.** All three commands refuse an output directory that equals,
lies inside or contains `outputs/agent_patch_openems` (the frozen `cand_005`
workspace) or the source plan's folder. They also refuse any directory with an
ancestor that holds `agent_checkpoint.json`, `results.json` or `solver.log`.

**Export parsing.** The parsers in `cst_bridge.py` reject the following rather
than skipping them:

- non-finite values;
- unexpected column counts;
- non-increasing frequencies;
- repeated curve blocks;
- unknown units;
- non-S Touchstone data;
- multi-port files;
- a non-positive reference impedance.

Touchstone v1 options are read in any order, and a v2 `[Reference]` keyword is
supported. `extract_results` ignores (and reports) any export file that was not
created or rewritten by the current export, so leftovers from an earlier run
are never read as new results.

**Metrics** (`prompt2cst.rf_metrics`) are solver-agnostic and reproduce the
openEMS backend's sampled definitions, so CST and openEMS are compared like for
like:

- resonance: the minimum-S11 sample;
- S11 at f0: the nearest sample;
- −10 dB bandwidth: the contiguous sampled band containing f0;
- VSWR at resonance: from |Γ|;
- Zin: `Z0 (1 + Γ) / (1 − Γ)` from complex Touchstone S11, never from
  magnitude-only dB.

Zin is withheld unless the complex data agree with the dB curve to within
0.05 dB. Interpolated values are reported separately. Any value the samples
cannot support (for example, resonance at a sweep edge or a band extending past
the sweep) is listed under `unavailable` with a reason.

The baseline report lists `VSWR = 1.5707` beside Zin at 2.45 GHz. That value is
the openEMS VSWR at resonance, so it is compared as `vswr_at_resonance`.

**Solver selection.** `cst_bridge.SOLVER_APIS` maps each DesignIR solver type
to its CST accessor and records whether the accessor is live-verified. A test
keeps it in step with the compiler's `ChangeSolverType` selection.
`time_domain` uses `Solver().Start()` (proven). `frequency_domain` uses
`FDSolver().Start()`, which has not been confirmed on a live CST 2026
installation; runs that use it carry a warning. There is no fallback to another
solver.

### Global mesh settings

`MeshConfiguration` compiles to a CST `MeshSettings` block for the hexahedral
(time-domain) mesh:

```text
With MeshSettings
    .SetMeshType "Hex"
    .Set "StepsPerWaveNear", "<lines_per_wavelength>"
    .Set "StepsPerWaveFar", "<lines_per_wavelength>"
    .Set "StepsPerBoxNear", "<cells_per_max_box_edge>"   (only when set)
End With
```

This replaces the legacy `With Mesh .LinesPerWavelength` call, which had never
run live. The `MeshSettings` object and its `.SetMeshType`/`.Set` pattern are
documented in the installed CST 2026 help; the hexahedral key names are not,
so every run confirms them from the mesh-cell count CST writes to
`<project>/Result/Model.log` (`cst_bridge.read_cst_solver_log`). Validation
rejects global mesh settings with the frequency-domain solver
(`mesh.solver_mismatch`), because they apply only to the hexahedral mesh.

### CST mesh-convergence study (`prompt2cst.cst_mesh_study`)

```powershell
.\.venv\Scripts\python.exe -m prompt2cst.cli cst-mesh-study-plan
.\.venv\Scripts\python.exe -m prompt2cst.cli cst-mesh-study-run --study-dir <dir> --manifest-sha256 <sha> --approve
```

- `cst-mesh-study-plan` never connects to CST. It creates a new, uniquely
  named folder `outputs/cst_mesh_convergence_cand_005_<UTC timestamp>/`
  (an existing folder is refused) with one PlanService plan per mesh level and
  a `manifest.json`. It refuses any folder overlapping cand_005, its source
  plan, or the original `outputs/cst_validation_cand_005` run.
- Every level uses the same cand_005 DesignIR except `mesh` and the project
  name. The planner hashes each DesignIR with those two fields removed and
  refuses to continue unless all hashes are identical.
- Levels (cells per wavelength / cells per max box edge): 10/13, 13/17,
  16/21, 19/25, 22/29. The default-mesh cand_005 run used 19,584 cells, so
  even cubic growth keeps the finest level below the Learning Edition's
  100,000-cell limit. The actual counts come from CST.
- Tolerances, fixed in the manifest before any run, compare consecutive
  levels: resonance 5 MHz; S11 at resonance 0.5 dB; S11 at 2.45 GHz 1.0 dB;
  Re and Im Zin at resonance 2 Ω each; sampled −10 dB band around resonance
  3 MHz (diagnostic only).
- `cst-mesh-study-run` needs `--approve` and the manifest's SHA-256. Each level
  then runs through `run_probe_patch_validation`, so PlanService's own hash
  check and single-use approval still apply. Levels run in their own CST
  project and folder. The first failing level stops the study, and later levels
  are recorded as `not_attempted`. Existing level folders are never
  overwritten.
- Verdicts: `converged` needs at least three completed levels, CST cell
  counts that increase strictly, steady state reached at every level, and the
  finest adjacent pair within every required tolerance. Otherwise the verdict is
  `not_converged`, `insufficient_levels`, `mesh_not_applied` (counts did not
  change) or `mesh_not_verified` (counts missing).
- Outputs: `study_summary.json`, `mesh_convergence_report.md`, PNG plots, and
  each level's validation files, raw ASCII/Touchstone exports and CST project.
- A converged CST mesh does not establish CST/openEMS agreement. The
  modelling differences listed above still have to be assessed.
- `cst-mesh-study-report --study-dir <dir>` re-renders the analysis and report
  from a finished study's saved files without contacting CST. It adds
  diagnostics (parabolic-vertex resonance, persistent-drift warnings,
  closeness to the cell limit) that never change the pre-registered verdict.
- The first study (8 December 2026) is recorded in
  [cst_mesh_convergence_cand_005.md](cst_mesh_convergence_cand_005.md).

### Open risks before live validation

The first completed CST run of cand_005 (8 December 2026, time domain, Learning
Edition) is recorded in [cst_validation_cand_005.md](cst_validation_cand_005.md).
It reports raw differences from the openEMS baseline, not agreement.

None of the following has been established yet. Each must be resolved, or
explicitly accepted, before CST results are used as evidence:

- **Frequency-domain solver API.** `FDSolver().Start()` has not been run on a
  live CST 2026 installation; the default cand_005 plan therefore uses the
  time-domain solver. The value returned by `Start()` is recorded but not
  interpreted.
- **Real export formats.** Partly retired. The ASCII and Touchstone exports
  written by CST 2026 Learning Edition for the preflight dipole parse cleanly and
  agree to within 1e-4 dB. An excerpt is pinned as a regression fixture in
  `tests/fixtures/cst2026_le_export/`. The cand_005 patch export from the
  first live run (8 December 2026) also parsed cleanly.
- **Learning Edition mesh cap.** The Learning Edition allows at most 100,000
  hexahedral cells. The cand_005 plan declares no mesh estimate, so an oversized
  mesh would appear as a recorded solver-stage failure, not a validation block.
- **Geometry differs from `cand_005`.** The CST model uses 0.035 mm PEC bricks
  and expanded-open boundaries. The openEMS baseline uses zero-thickness
  sheets and PML_8 with a quarter-wave airbox.
- **Feed model differs.** The CST feed is an ideal discrete port, not a
  coaxial probe, so the input reactance is expected to differ.
- **No CST mesh convergence.** No CST mesh-convergence study has been done, so
  a single CST result cannot separate modelling differences from
  discretisation error.
- **No dataset yet.** Do not generate a training dataset until the CST/openEMS
  comparison is understood and the differences above are explained.
