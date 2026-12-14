# Handover: real-CST validation set for the step-3b patch tasks

Status: open for a contributor with CST access. Independent of the step-3b
evaluation code; the exact design list is supplied later (see "Design list").

## Why

Step 3b tests design methods against analytic "truths" (T0 analytic, T1
multimode cavity, T2 transmission line, T3 geometry gap). None of them is a
real full-wave simulator. This work produces a small, carefully recorded set
of real CST simulations of the same probe-fed patch designs, so we can measure
how far each truth is from CST and whether the step-3b conclusions are likely
to carry over to a real simulator.

## Requirements

- Windows PC with CST Studio Suite 2026 and a working licence (the Learning
  Edition works; it limits the mesh to 100,000 cells).
- The repository set up with `.\setup.bat`.
- No Kaggle: CST is licensed local software.

## What already exists (reuse, do not copy)

| Piece | Where |
| --- | --- |
| Step-3b design → physical geometry | `learning/benchmark.py` `DesignSpace.geometry(spec, x)` → `learning/schema.py` `PatchGeometryMM` |
| Probe-fed patch → DesignIR | `probe_fed_patch.py` `ProbeFedPatchInputs`, `probe_fed_patch_to_design_ir` |
| Preview, approval, execution | `plan_service.py` `PlanService` (SHA-256 approval hash) |
| CST execution and S11 export | `cst_bridge.py` `CSTBridge` (`execute_compiled_design`, `run_solver`, `extract_results`) |
| One reference run, end to end | `cst_validation.py` and `docs/cst_validation_cand_005.md` |
| Mesh convergence study | `cst_mesh_study.py` and `docs/cst_mesh_convergence_cand_005.md` |

`PatchGeometryMM` maps field-for-field onto `ProbeFedPatchInputs`
(`feed_offset_from_radiating_edge_mm` → `feed_offset_mm`); permittivity, loss
tangent and height come from the task's substrate.

Note: the existing `cst-probe-patch-plan` command starts from a frozen openEMS
plan. The new path must **not** use openEMS at all; it starts from the design
list below.

## Scope

1. **Builder** (`src/prompt2cst/cst_validation_set.py`, new)
   - Input: a design-list JSON (schema below). For each entry, build
     `PatchGeometryMM` → `ProbeFedPatchInputs` → DesignIR, with the sweep set
     per design (e.g. 0.8·f0 to 1.2·f0, at least 1,001 samples).
   - Reject anything `ProbeFedPatchInputs.validate()` rejects, with an explicit
     error; never adjust a design to make it fit.
   - Record the DesignIR SHA-256 for every entry.

2. **CLI commands** (in `cli.py`, following the `cst-probe-patch-*` pattern)
   - `cst-valset-plan`: previews every design and writes one stored plan per
     design (plan id + approval hash). Read-only: no CST writes, no solver.
   - `cst-valset-run`: executes only plans that have an explicit human
     approval matching their hash, one new CST project per design; stops at
     the exact failed operation and never reports a partial project as
     successful. Resumable: skips designs that already have a completed
     result.

3. **Mesh check first**
   - Before the full set, run the existing mesh-study approach on 3 designs
     (smallest, typical, largest electrical size) and pick one mesh setting
     that is converged within the study's tolerances and stays under the
     licence's cell limit. Use that single setting for the whole set.

4. **Results**
   - Output root: `outputs/cst_valset/<run_id>/` (one folder per design).
   - Per design: the Touchstone S11 export, the ASCII export, solver log,
     DesignIR, plan id, approval hash, CST version, solver type, mesh setting
     and cell count, run time.
   - One `summary.json` per run: list of designs with status and file hashes.
   - If the adapter work (`docs/handover-solver-adapter.md`) has landed, also
     write each result as a `CanonicalResult`; otherwise keep the raw exports,
     which can be converted later.

5. **Tests** (`tests/test_cst_valset.py`): builder mapping, rejection of
   invalid designs, preview is read-only, run refuses without approval or with
   a wrong hash, resume skips completed designs. Mock only the CST/COM
   boundary.

6. **Docs**: `docs/cst-validation-set.md` with the run record (dates, CST
   build, mesh setting, how many designs ran/failed), plus one line in
   `CHANGELOG.md`.

## Design list

The final list will be chosen from the step-3b test tasks after the Kaggle
evaluation finishes (roughly 40–60 designs across D2/D4 and the
in-distribution, substrate-shift and spec-shift splits). It is supplied as
`research/cst_valset/design_list.json`:

```json
{
  "version": 1,
  "designs": [
    {
      "id": "test_id_T1_D2_0007_x0",
      "f0_ghz": 2.45,
      "substrate": {"eps_r": 4.3, "tan_delta": 0.02, "height_mm": 1.6},
      "geometry_mm": {
        "patch_length_mm": 28.9, "patch_width_mm": 37.2,
        "feed_offset_from_radiating_edge_mm": 8.7,
        "ground_length_mm": 41.7, "ground_width_mm": 50.0,
        "substrate_height_mm": 1.6, "metal_thickness_mm": 0.035
      }
    }
  ]
}
```

(Values above are illustrative only.) Until then, build and test the pipeline
with a pilot list of 3–5 designs; the frozen `cand_005` geometry may be used
as one pilot entry by copying its numbers, not by editing its files.

## Rules

- Every CST run goes through preview → explicit human approval → execution.
  Approval is per plan; no batch command may skip or auto-grant it.
- No hand-built CST projects, no raw VBA or macros outside the compiler.
- Do not modify `cand_005`, its baselines, or anything under
  `outputs/agent_patch_openems/`, `outputs/step3b/`, `research/step3b_kaggle/`
  or `src/prompt2cst/learning/`.
- No openEMS in this pipeline.
- No new dependencies (`pyproject.toml` unchanged).
- Follow `AGENTS.md`: strict schemas, deterministic arithmetic, secrets never
  logged, outputs confined to `outputs/cst_valset/`.

## Way of working

- Branch from your fork's `main`, e.g. `feat/cst-valset`. Small commits.
- Before asking for a merge:

  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  .\.venv\Scripts\python.exe -m compileall -q src tests
  .\.venv\Scripts\python.exe -m pip check
  ```

- Large CST output folders are not committed; share them as a zip.

## Done when

- The builder, both CLI commands and the tests exist; the full offline suite
  passes.
- The mesh check is documented and one mesh setting is fixed.
- Every design in the final list has either a completed, recorded CST result
  or an explicit, recorded failure reason.
- `docs/cst-validation-set.md` records the run and states anything not
  verified.
