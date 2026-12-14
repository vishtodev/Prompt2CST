# Handover: simulator-independent adapter layer

Status: open for a second contributor. Independent of the step-3b study.

## Why

The long-term goal is an antenna-design model that is not tied to one
simulator. Today every simulation goes DesignIR → `cst_compiler` →
`CSTBridge`, and results come back as CST-specific dictionaries. This work
adds a thin, typed layer between "what the model wants simulated" and "which
simulator runs it", so that a later HFSS or FEKO backend plugs in without
touching the model, and the model never talks to CST directly.

## Scope

Build a new package `src/prompt2cst/solvers/` (the name `adapters.py` is
already taken by the legacy antenna-family converters, so do not reuse it).

1. **Canonical result** (`solvers/result.py`)
   - Strict Pydantic v2 model (`extra="forbid"`), e.g. `CanonicalResult`.
   - One-port S11 as complex samples on an explicit frequency grid in GHz,
     with a helper that resamples onto a normalized `f/f0` grid.
   - Optional scalar outputs: realized gain, total efficiency, input impedance.
   - Fidelity context: solver name and version, solver type, mesh cell count
     or mesh-refinement level, convergence or energy criterion reached.
   - Provenance using the existing `ResultProvenance` values in
     `src/prompt2cst/results.py` (add values there only if strictly needed).
   - A converter from today's `SimulationResult` / `CSTBridge.extract_results`
     output into `CanonicalResult`.

2. **Adapter interface** (`solvers/base.py`)
   - A `SolverAdapter` protocol or ABC with four operations:
     - `capabilities()` → which DesignIR features this solver supports
       (reuse the IDs from `src/prompt2cst/capabilities.py`);
     - `check(design_ir)` → explicit unsupported-capability errors, never a
       silent substitution;
     - `submit(...)` → runs an **approved** plan (see rules below);
     - `extract(...)` → `CanonicalResult`.

3. **CST adapter** (`solvers/cst.py`)
   - Wraps the existing path: `PlanService` (approval + SHA-256 hash) →
     `cst_compiler.compile_design` → `CSTBridge.execute_compiled_design` /
     `run_solver` / `extract_results`.
   - Must not duplicate compiler logic or open a second execution path.
     Execution goes through `PlanService.execute_approved_plan`, never
     around it.

4. **Mock adapter** (`solvers/mock.py`)
   - Deterministic, offline. Returns a `CanonicalResult` from a closed-form
     model (for example `learning/analytic_patch.py`'s patch model) so the whole
     interface can be tested without CST.

5. **Conformance suite** (`tests/test_solver_conformance.py`)
   - A reusable test mixin that any adapter must pass: capability report is
     well-formed; unsupported features raise explicit errors; extraction
     returns a valid `CanonicalResult`; grid is sorted and finite; identical
     input gives identical output; no execution without an approved plan
     hash.
   - Run it against the mock adapter and against the CST adapter with the
     COM boundary mocked (as the existing CST tests do).

6. **Docs**: `docs/solver-adapters.md` describing the interface and how to
   add a new simulator; one line in `CHANGELOG.md`.

## Out of scope

- No openEMS adapter. openEMS must not become a feature or fallback of this
  project.
- No HFSS/FEKO implementation yet; the interface only has to make one possible.
- No changes to the learning code or the step-3b study.
- No live CST runs are required; if one is done, it goes through Prompt2CST's
  normal preview → approval → execution flow.

## Files

May create: `src/prompt2cst/solvers/**`, `tests/test_solver_*.py`,
`docs/solver-adapters.md`.

May edit, in a separate small commit with a clear reason:
`src/prompt2cst/results.py`, `src/prompt2cst/capabilities.py`,
`CHANGELOG.md`.

Do not edit:
- `src/prompt2cst/learning/**` (in particular `step3b*.py`, `neural.py`,
  `truths.py`, `benchmark.py`)
- `research/**`, `outputs/**`, `tests/test_step3b.py`,
  `tests/fixtures/step3a_regression_snapshot.json`
- `cst_compiler/**`, `cst_bridge.py`, `plan_service.py`, `design_ir.py`
  (call them; if a change seems necessary, raise it first)
- `pyproject.toml` (no new dependencies)

## Rules (from `AGENTS.md`)

- Python 3.11, Pydantic v2, strict schemas with unknown fields rejected.
- RF arithmetic in deterministic code, never in prompts.
- Model output is untrusted; never execute model-produced code, paths or
  macros. Only the deterministic compiler creates CST operations.
- Execution requires an immutable stored plan, explicit human approval and an
  exact SHA-256 hash match. Preview never calls `Solver.Start`.
- Mock only the external CST/COM boundary in offline tests.
- Every behaviour change comes with focused `unittest` coverage.

## Way of working

- Branch from `main`, e.g. `feat/solver-adapters`. Keep commits small.
- Before asking for a merge, run:

  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  .\.venv\Scripts\python.exe -m compileall -q src tests
  .\.venv\Scripts\python.exe -m pip check
  ```

## Done when

- `CanonicalResult`, `SolverAdapter`, the CST adapter and the mock adapter
  exist, with docstrings.
- The conformance suite passes for both adapters, offline.
- The full offline test suite still passes, with no change to existing
  behaviour.
- `docs/solver-adapters.md` explains how to add a new simulator.
- Anything not verified live (CST run, licence) is stated in the merge
  description.
