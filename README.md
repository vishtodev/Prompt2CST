# Prompt2CST

**Describe an antenna in plain language; Prompt2CST turns it into a validated design, simulates it in CST Studio Suite 2026 behind a human approval gate, and records every result so a small antenna-design model can learn from it.**

[![CI Tests](https://github.com/vishtodev/Prompt2CST/actions/workflows/tests.yml/badge.svg)](https://github.com/vishtodev/Prompt2CST/actions/workflows/tests.yml)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)
![Stage](https://img.shields.io/badge/stage-v0.5.0b1%20%28research%20prototype%29-informational.svg)
![License](https://img.shields.io/badge/license-Notice%20%28no%20OSI%20grant%29-lightgrey.svg)

---

## 1. Goal

Antenna design is a loop: propose dimensions, run an expensive electromagnetic
simulation, read the result, adjust, repeat. Prompt2CST automates that loop
safely. The research goal is a **small antenna-design model trained on
Prompt2CST's own CST design history**, failures included, that reaches a
specification in **fewer CST simulations** than standard optimizers.

```text
requirement ─► design proposal ─► deterministic validation ─► human approval
           ─► CST simulation ─► S11 / impedance extraction ─► training record ─► model learns
```

The model never writes CST scripts. It proposes design parameters; the
deterministic compiler, validator and approval-gated CST bridge do everything
executable.

## 2. Current status (December 2026)

| Area | Status |
| --- | --- |
| Strict `DesignIR` schema, deterministic CST History List compiler, SHA-256 approval gate (`PlanService`) | Working, tested |
| CST Studio Suite 2026 **Learning Edition** automation via COM (`cst_bridge.py`) | Working live (per-user COM registration, see §4) |
| Probe-fed rectangular patch builder (`probe_fed_patch.py`) | Working |
| First CST run of the frozen `cand_005` patch | Done: [docs/cst_validation_cand_005.md](docs/cst_validation_cand_005.md) |
| CST mesh-convergence study (5 levels) | Done: [docs/cst_mesh_convergence_cand_005.md](docs/cst_mesh_convergence_cand_005.md) |
| Solver-agnostic S11 / Zin / VSWR metrics (`rf_metrics.py`) | Working, tested against real CST exports |
| Training-record schema v1, physics normalizer, `dataset-export` (`learning/`) | Working; 6 CST simulations of 1 design exported |
| Analytic patch model and measured model–CST gap (`learning/analytic_patch.py`, `analytic-gap`) | Working; gap measured on 1 CST and 4 openEMS designs: [docs/analytic-patch-model.md](docs/analytic-patch-model.md) |
| Gap-randomization prior, coverage check and build-tolerance sampler (`learning/randomization.py`, `gap-coverage`) | Working; prior covers 10/10 existing cases: [docs/gap-randomization.md](docs/gap-randomization.md) |
| Batch CST data generation for training | **Not built yet**: see [docs/data-preparation.md](docs/data-preparation.md) |
| Antenna-design model | **Not trained yet** |
| openEMS FDTD backend | Working on hosts with openEMS; produced the frozen `cand_005` baseline |

Key measured result: with CST's default mesh, the `cand_005` patch resonated
26.9 MHz below the openEMS baseline (2.45294 GHz). With the finest mesh the
Learning Edition allows, the gap fell to 13.4 MHz. CST/openEMS agreement is
**not** claimed.

## 3. Quick start

```powershell
git clone https://github.com/vishtodev/Prompt2CST.git
cd Prompt2CST
.\setup.bat                                   # creates .venv (Python 3.11) and installs the package
.\.venv\Scripts\python.exe -m prompt2cst.gui  # desktop app (optional)
.\.venv\Scripts\python.exe -m unittest discover -s tests   # offline test suite, no CST needed
```

## 4. CST setup (Windows)

1. Install **CST Studio Suite 2026** (the Learning Edition works for the current family).
2. Register CST's COM server **once per user**, from a normal (non-Administrator) PowerShell:
   ```powershell
   & "C:\Program Files\CST Studio Suite 2026\AMD64\CST DESIGN ENVIRONMENT_AMD64.exe" -regserverperuser
   ```
   Prompt2CST then finds `CST DESIGN ENVIRONMENT_AMD64.Application.2026` automatically. Remove it with `-unregserverperuser`.
3. Check everything end to end (creates a small test project and runs one short solve):
   ```powershell
   .\.venv\Scripts\python.exe -m prompt2cst.cli cst-preflight --solver-test
   ```
   Always run from a non-elevated terminal: Windows hides per-user COM registrations from Administrator processes.

Learning Edition limits: at most 100,000 mesh cells, and history is stored scrambled.

## 5. Main commands

| Command | What it does | Touches CST? |
| --- | --- | --- |
| `cst-preflight [--solver-test]` | Connection, project save and optional test solve | Yes |
| `cst-probe-patch-plan` | Builds an approval-gated plan from the frozen `cand_005` design | No |
| `cst-probe-patch-run --plan-id … --approval-hash … --approve` | Runs one approved plan, extracts S11, compares with openEMS | Yes |
| `cst-mesh-study-plan` / `cst-mesh-study-run --manifest-sha256 … --approve` | Approval-gated batch of mesh levels | Run only |
| `cst-mesh-study-report --study-dir …` | Re-renders a finished study's report | No |
| `dataset-export` | Converts existing CST run records into versioned JSONL training records | No |
| `analytic-gap` | Compares the analytic patch model with exported CST records and openEMS runs | No |
| `gap-coverage` | Checks that the gap-randomization prior covers existing CST/openEMS results | No |

Run any command with `.\.venv\Scripts\python.exe -m prompt2cst.cli <command> --help`.

## 6. Repository map (current focus)

```text
src/prompt2cst/
  design_ir.py, validation.py, capabilities.py   # typed design schema and deterministic checks
  cst_compiler/                                   # DesignIR -> CST History List commands
  cst_bridge.py                                   # Windows COM bridge, export parsers, solver-log reader
  plan_service.py, workflow.py                    # immutable plans, approval, execution records
  probe_fed_patch.py                              # probe-fed patch DesignIR builder
  cst_validation.py, cst_mesh_study.py            # approval-gated CST runs and studies
  rf_metrics.py                                   # sampled S11 metrics shared by CST and openEMS
  learning/                                       # training-record schema, normalizer, converter,
                                                  # analytic patch model, gap measurement, gap prior
  openems_backend.py                              # openEMS FDTD backend (baseline)
  agent_runtime/, optimizer/, gui.py, qml/        # agent loop, optimizers, desktop app
docs/                                             # see the documentation index below
tests/                                            # offline tests; only the CST/COM boundary is mocked
```

## 7. Documentation index

- **Data preparation (start here for data work):** [docs/data-preparation.md](docs/data-preparation.md)
- CST compiler, workflows, mesh study, ProgID resolution: [docs/cst-compiler.md](docs/cst-compiler.md)
- First CST run of cand_005: [docs/cst_validation_cand_005.md](docs/cst_validation_cand_005.md)
- CST mesh-convergence study: [docs/cst_mesh_convergence_cand_005.md](docs/cst_mesh_convergence_cand_005.md)
- Frozen openEMS baseline: [docs/validated_baseline_cand_005.md](docs/validated_baseline_cand_005.md)
- Roadmap: [docs/roadmap.md](docs/roadmap.md)
- Architecture, DesignIR, security, testing: [docs/architecture.md](docs/architecture.md), [docs/design-ir.md](docs/design-ir.md), [docs/security.md](docs/security.md), [docs/testing.md](docs/testing.md)

## 8. Non-negotiable rules

- **`cand_005` is frozen.** Never modify `outputs/agent_patch_openems/` or the recorded CST run folders.
- **CST is driven only through Prompt2CST** (the bridge and PlanService). No separate scripts control CST.
- **Every CST write needs an approved plan** with an exact SHA-256 match; approvals are single-use.
- **Never invent results.** Failed or unrun simulations are recorded as such, never as performance data.
- Model output is untrusted: it is validated into `DesignIR` and never executed as code.
- Push to `vishtodev/Prompt2CST` only; `origin` is the upstream author's repository.

See [AGENTS.md](AGENTS.md) for the full contributor rules.

## 9. Testing

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m compileall -q src tests
.\.venv\Scripts\python.exe -m pip check
```

## 10. Citation and license

- Citation: [CITATION.cff](CITATION.cff) · Contributing: [CONTRIBUTING.md](CONTRIBUTING.md)
- See [LICENSE](LICENSE). Prompt2CST currently carries **no open-source license grant**: the upstream project author removed the prior MIT license in Git commit `db5e8d9`, so all rights remain reserved by the respective copyright holders pending explicit licensing by the repository owner.
