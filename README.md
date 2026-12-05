# Prompt2CST

**An engineering-first autonomous antenna design runtime, strict deterministic electromagnetics compiler, and safe MCP/GUI workspace for CST Studio Suite 2026 and openEMS.**

[![CI Tests](https://github.com/vishtodev/Prompt2CST/actions/workflows/tests.yml/badge.svg)](https://github.com/vishtodev/Prompt2CST/actions/workflows/tests.yml)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)
![Stage](https://img.shields.io/badge/stage-v0.5.0b1%20%28active%20development%29-informational.svg)
![License](https://img.shields.io/badge/license-Notice%20%28no%20OSI%20grant%29-lightgrey.svg)

---

## 1. Overview & Vision

Prompt2CST is evolving from a prompt-to-CST desktop workspace (`PySide6`/QML + FastMCP) into an **autonomous AI engineering agent for antenna design**. Rather than asking an LLM to emit brittle CAD scripts or execute unverified VBA macros, Prompt2CST constrains every step through deterministic RF equations, strict Pydantic v2 geometry schemas (`DesignIR`), an observation-driven agent runtime (`AntennaAgentRuntime`), adaptive improvement-based optimization, honest simulation-evidence separation, and explicit human-approval gates for live CST writes.

**Long-term vision** (explicitly under active development, **not** claimed complete):
- Interpret natural-language antenna briefs into validated engineering specifications.
- Synthesize initial geometry from analytical transmission-line and resonant physics.
- Run and parse genuine full-wave electromagnetic simulations (**openEMS FDTD** and **CST Studio Suite 2026**).
- Diagnose impedance, resonance, and bandwidth failure modes from observed S-parameters.
- Adaptively optimize geometry, train data-backed surrogate models across simulated configurations, and independently verify the final candidate with a reproducible engineering report.

### What Makes This an Agentic AI System

Unlike a single-pass LLM prompt wrapper, `AntennaAgentRuntime` runs a **closed-loop stateful decision process**:
- **State & Memory**: Maintains `AntennaTaskState` (structured requirements, candidate genealogy, tool history, optimization metrics, host capability truth) with atomic checkpoint/resume (`agent_checkpoint.json`).
- **Dynamic Tool Selection**: `DeterministicEngineeringPolicy` selects from **14 typed tools** in `ToolRegistry` per step based on runtime observations (spec errors, geometry warnings, off-resonance detuning, impedance mismatch, or stalled convergence).
- **Bounded Strategy Adaptation**: Tracks improvement vs. `min_improvement` and `patience`, executes observation-driven geometry updates (`inspect_or_modify_geometry`), and switches strategies (`run_optimizer`) within strict simulation budgets.
- **Independent Self-Verification & Safety Guardrails**: Verifies candidates independently (`verify_candidate`) and enforces strict provenance separation (`VERIFIED_SIMULATION` vs. `MOCK_SIMULATED_ONLY` vs. `ESTIMATED_ONLY`).

### AI Engineering Concepts Demonstrated

- **Typed Tool Calling & Schema Enforcement**: Strict Pydantic v2 `StrictRuntimeModel` (`extra="forbid"`) input/output contracts across all 14 tools, preventing silent schema drift.
- **Persistent Checkpointing & Resumable Execution**: Atomic temp-file checkpoint swaps (`schema_version`-validated) plus append-only `agent_trace.jsonl` observability and `evaluation_summary.json` scorecards.
- **Multi-Metric Objective Design & Feasibility Gating**: Normalized constraint-aware scoring (`INFEASIBLE_SCORE = 1e9` for broken geometries) prevents single-metric reward hacking.
- **Adaptive Stopping & Budget Guards**: `OptimizationConfig`/`OptimizationTracker` and `_BudgetBoundedRunner` enforce hard simulation caps even across nested optimization loops.
- **Leakage-Safe Surrogate Evaluation**: `AntennaSurrogate` (`scikit-learn`) uses `GroupShuffleSplit` by `configuration_id` against a `DummyRegressor` baseline so repeated geometry sweeps cannot leak across splits.
- **Deterministic Compiler Trust Boundary**: Separates untrusted natural-language parsing from deterministic EM CAD generation (`DesignIR` + SHA-256 plan approval).

Technical overview for AI engineers: [docs/ai-agent-project-brief.md](docs/ai-agent-project-brief.md)

---

## 2. Current Implementation Status

Prompt2CST separates what is **implemented and offline-verified**, what is **wired but host-solver-dependent**, and what remains **planned research work**:

| Subsystem | Status | Implementation & Verification Notes |
| --- | --- | --- |
| **Core Schemas & Deterministic Compiler** | **Implemented** | `DesignIR`, capability registry, strict Pydantic v2 validation (`extra="forbid"`), deterministic CST History List compiler (`cst_compiler.py`), SHA-256 plan approval (`plans.py`). |
| **Antenna Agent Runtime (Milestones 1 & 2)** | **Implemented** | `src/prompt2cst/agent_runtime/` — `AntennaAgentRuntime`, `AntennaTaskState`, `AgentBudget`, atomic `agent_checkpoint.json`, `DeterministicEngineeringPolicy`, 14 wrapped tools in `ToolRegistry`. |
| **Adaptive Optimization & Stopping** | **Implemented** | `OptimizationConfig` / `OptimizationTracker` with `min_improvement`, `patience`, bounded strategy switching (`max_strategy_switches`), normalized multi-objective cost, and 5 explicit stop classifications. |
| **User-Facing Agent CLI & Resume** | **Implemented** | `prompt2cst agent "<prompt>"` supporting `--mode auto|openems|cst|mock|none`, `--spec`, `--resume`, budget overrides (`--add-simulations`, `--add-iterations`, `--add-steps`), and `--json`. |
| **Independent Verification & Evidence Separation** | **Implemented** | `verifier.py` checks dimensions, manufacturing bounds, resonance, S11, impedance matching, and bandwidth; distinguishes `VERIFIED_SIMULATION` (openEMS/CST) from `MOCK_SIMULATED_ONLY` and `ESTIMATED_ONLY`. |
| **Staged Parameter Optimizer & Cache Integrity** | **Implemented** | `src/prompt2cst/optimizer/` — normalized multi-metric evaluation, stage non-regression checks, deterministic `INFEASIBLE_GEOMETRY` handling, solver/mesh-aware cache keys. Tested with `MockCSTRunner`. |
| **ML Surrogate Framework (`scikit-learn`)** | **Implemented (framework)** | `src/prompt2cst/surrogate.py` — `AntennaSurrogate` (`RandomForestRegressor`, `GradientBoostingRegressor`, `Ridge`) with `GroupShuffleSplit` configuration-level held-out evaluation (`MAE`, `RMSE`, `R²` vs `DummyRegressor`). **Requires real simulated datasets to be predictive.** |
| **Desktop GUI & Local FastMCP Server** | **Implemented** | PySide6/QML liquid-glass workspace (`Prompt2CSTController`), 3D/spec workflows, and FastMCP read-only preview + approval-gated execution tools (`server.py`). |
| **openEMS FDTD Backend** | **Host-dependent** | Parameterized PIFA script builder, stale-`results.json` cleanup, and S11/Zin parser (`openems_backend.py`); historical 868 MHz pilot recorded in [docs/openems-pifa-868-pilot.md](docs/openems-pifa-868-pilot.md). Requires external openEMS + CSXCAD runtime. |
| **CST Studio Suite 2026 COM Bridge** | **Host-dependent** | Real Windows COM History List bridge (`cst_bridge.py`) and Stage A/B PIFA CLI sweeps; requires Windows with licensed CST Studio Suite 2026 installed locally. |
| **Learned LLM/RL Agent Policy** | **Planned** | Decision logic currently uses `DeterministicEngineeringPolicy`; the `DecisionPolicy` ABC is ready for future learned antenna-specific decision policies once sufficient multi-family EM datasets exist. |

---

## 3. System Architecture

### Observe-Decide-Execute-Checkpoint Flow

```mermaid
flowchart LR
    U["User Prompt / CLI / Spec"] --> R["Requirement Extraction & Validation"]
    R --> A["Agent Runtime (State & Budget)"]
    A --> P["Decision Policy (DeterministicEngineeringPolicy)"]
    P --> T["Tool Registry (14 Engineering Tools)"]
    T --> G["Geometry / Analytical Sizing"]
    T --> S["EM Simulation (openEMS / CST / Mock)"]
    T --> O["S11, Impedance & Surrogate Analysis"]
    T --> V["Independent Verification"]
    G --> A
    S --> A
    O --> A
    A -->|"Optimization Loop & Adaptive Stopping"| P
    V --> REP["Verified Status & Engineering Report"]
```

### Detailed Component Diagram

![Prompt2CST Antenna Agent Runtime Architecture](assets/architecture/agent_runtime_architecture.svg)

Source file: [assets/architecture/agent_runtime_architecture.svg](assets/architecture/agent_runtime_architecture.svg) · Architecture deep-dive: [docs/architecture.md](docs/architecture.md)

### Desktop Workspace Preview

![Prompt2CST Desktop GUI Workspace](docs/screenshots/prompt2cst-workspace.png)

*(Existing PySide6/QML desktop interface screenshot captured in [docs/screenshots/](docs/screenshots/README.md); offline tests do not fabricate synthetic S11 plots or CST results.)*

---

## 4. Repository Layout

```text
Prompt2CST/
├── assets/
│   └── architecture/
│       └── agent_runtime_architecture.svg  # Editable vector system diagram
├── docs/                                   # Architecture, runtime, optimization, setup, and empirical pilot docs
│   ├── screenshots/                        # Verified desktop GUI screenshot + notes
│   ├── agent-runtime.md                    # State schema, 14 tools, policy & resume mechanics
│   ├── architecture.md                     # End-to-end layered architecture & safety boundaries
│   ├── development.md                      # Contributor workflow, linting, type checks, style rules
│   ├── installation.md                     # Python 3.11 setup, Windows AppControl notes, openEMS & CST
│   ├── openems-pifa-868-pilot.md           # Recorded real openEMS PIFA 868 MHz pilot logs & metrics
│   ├── optimization.md                     # Normalized objective, stage non-regression & adaptive stopping
│   ├── roadmap.md                          # Current milestones and planned research phases
│   ├── simulation-integration.md           # CST Studio Suite 2026 COM & openEMS FDTD integration contracts
│   └── verification.md                     # VerificationStatus, EvidenceKind & acceptance checks
├── examples/
│   └── smart_glasses_2.45ghz.yaml          # Sample constrained wearable PIFA specification
├── scripts/                                # Helper utilities (e.g., local parser dataset builders)
├── src/prompt2cst/
│   ├── agent_runtime/                      # Observation-driven autonomous task runtime
│   │   ├── state.py                        # AntennaTaskState, AgentBudget, OptimizationConfig/Tracker
│   │   ├── objective.py                    # Normalized constraint-aware multi-metric objective
│   │   ├── policy.py                       # DecisionPolicy ABC & DeterministicEngineeringPolicy
│   │   ├── tools.py                        # ToolRegistry wrapping 14 Prompt2CST engineering tools
│   │   ├── verifier.py                     # Independent candidate verification & evidence grading
│   │   └── runtime.py                      # Loop runner, atomic checkpointing & Markdown/JSON reports
│   ├── optimizer/                          # Staged EM parameter optimizer, runners & cache keys
│   ├── knowledge/                          # Grounded antenna family specs (PIFA, patch, dipole, monopole)
│   ├── qml/                                # PySide6 QML liquid-glass desktop frontend
│   ├── cli.py                              # `prompt2cst` CLI (`agent`, `design`, `doctor`, solver tools)
│   ├── server.py                           # FastMCP server (read-only preview & approval-gated CST execution)
│   ├── surrogate.py                        # scikit-learn AntennaSurrogate + GroupShuffleSplit evaluation
│   ├── cst_compiler.py & cst_bridge.py     # Deterministic DesignIR -> CST VBA compiler & Windows COM bridge
│   └── openems_backend.py                  # openEMS FDTD PIFA builder, runner & S11/Zin extractor
├── tests/                                  # Offline unittest/pytest suites (mocking only COM/external solvers)
├── .github/                                # CI workflow, issue templates & PR template
├── AGENTS.md                               # Architectural & safety invariants for contributors/agents
├── CITATION.cff                            # Software citation metadata
├── CODE_OF_CONDUCT.md                      # Community conduct policy
├── CONTRIBUTING.md                         # Contribution guidelines
├── LICENSE                                 # Copyright & upstream licensing status notice
└── pyproject.toml                          # Packaging metadata (prompt2cst-mcp v0.5.0b1, Python 3.11)
```

---

## 5. Quickstart & Installation

Prompt2CST targets **Python 3.11** (`>=3.11,<3.12`) across core planning, optimization, surrogate evaluation, and CLI runtime workflows. Windows 10/11 is required only for live CST Studio Suite 2026 COM automation.

### Option A — Standard Editable Install (Windows / Linux / macOS)

```bash
git clone https://github.com/vishtodev/Prompt2CST.git
cd Prompt2CST
python -m venv .venv
```

Activate the virtual environment and install with development dependencies:

- **Windows PowerShell**:
  ```powershell
  .\.venv\Scripts\Activate.ps1
  python -m pip install --upgrade pip
  python -m pip install -e ".[dev]"
  ```
- **Linux / macOS**:
  ```bash
  source .venv/bin/activate
  python -m pip install --upgrade pip
  python -m pip install -e ".[dev]"
  ```

### Option B — Helper Setup Scripts

- **Windows**: `.\setup.bat` or `.\setup.ps1`
- **Linux / macOS**: `./setup.sh`

Verify installation and see which optional external solvers are available on your host:

```bash
python -m prompt2cst doctor
```

For Windows openEMS/CSXCAD setup details and Windows Application Control considerations, see [docs/installation.md](docs/installation.md).

---

## 6. Running the Reproducible Agent Demo & CLI

### One-Command Agent Showcase (`prompt2cst demo`)

Run the self-contained deterministic demo (no API keys or external EM solvers needed; uses explicit `MOCK_SIMULATION` synthetic physics and demonstrates **two-phase checkpoint save + resume**):

```bash
python -m prompt2cst demo
```

This writes `agent_trace.jsonl`, `evaluation_summary.json`, `agent_checkpoint.json`, and `final_report.md` into `outputs/agent_demo/` (pass `--no-resume` for a single pass, or `--json` for structured JSON).

<details>
<summary>Sample captured output from <code>python -m prompt2cst demo</code> (abbreviated trace + evaluation summary)</summary>

```text
Prompt2CST — Autonomous Antenna Agent Runtime Demo
WARNING: MOCK SIMULATION MODE (SYNTHETIC CLOSED-FORM PHYSICS — NOT REAL EM)
Goal: Design a 2.45 GHz rectangular patch antenna with S11 <= -10 dB

--- Phase A (Bounded Initial Run -> Checkpoint Pause) ---
Paused at checkpoint v11: status=stopped_budget (budget_exhausted), iter=1, best=cand_001 (score=2.627428)
--- Phase B (Resumed From agent_checkpoint.json with +5 simulations) ---

[Step 06] run_em_simulation [success] cand=cand_001
          Observation: evidence=mock_simulation, f_res=2.5809 GHz, s11=-6.94 dB, Zin=48.16+49.40j ohm
[Step 08] analyze_impedance_bandwidth [success] cand=cand_001 | score=2.6274
          Observation: Z_err=49.4343 ohm, vswr=2.6349, bw=221.2 MHz, diagnoses=['frequency_mismatch', 'reactive_mismatch'], score=2.627428
[Stop @ 09] STOP (budget_exhausted) [stopped] cand=cand_001 | score=2.6274
[Step 10] inspect_or_modify_geometry [success] cand=cand_003
          Decision:    Resonance (2.581 GHz) is above target (2.450 GHz); increase patch_length_mm from 28.81 to 30.35 mm.
[Step 12] run_em_simulation [success] cand=cand_003
          Observation: evidence=mock_simulation, f_res=2.4983 GHz, s11=-15.91 dB, Zin=68.84-2.80j ohm
[Step 15] verify_design [success] cand=cand_003 | score=0.2124
          Observation: status=MOCK_SIMULATED_ONLY, simulated_verified=False
[Stop @ 15] STOP (requirements_satisfied) [stopped] cand=cand_003 | score=0.2124

--- Compact Evaluation Summary ---
  Task Completed:          True (status=completed)
  Constraints Satisfied:   ['valid_geometry', 'target_frequency', 's11', 'impedance_matching']
  Tool Calls:              15 | Simulations: 2/2 succeeded | Iterations: 2
  Best Candidate / Score:  cand_003 / 0.212433
  Stopping Classification: requirements_satisfied
  Verification Status:     MOCK_SIMULATED_ONLY (independently_verified=False)
```

</details>

### Full Agent CLI (`prompt2cst agent`)

The `prompt2cst agent` command runs the observe-decide-execute-checkpoint loop, writing `agent_checkpoint.json`, `agent_trace.jsonl`, `evaluation_summary.json`, and `final_report.md` inside `--output-dir` (and printing JSON diagnostics when `--json` is passed):

### Run in Auto Mode (uses real openEMS/CST if configured, otherwise stops cleanly without fabricating results)

```bash
python -m prompt2cst agent "Design a 2.45 GHz microstrip patch antenna" --output-dir outputs/agent_patch_245 --mode auto
```

### Run an Offline Closed-Loop Adaptive Optimization Demo (`--mode mock`)

Explicitly uses closed-form synthetic physics (`EvidenceKind.MOCK_SIMULATION`), and labels verification as `MOCK_SIMULATED_ONLY` (`simulated_verified=False`) so synthetic metrics can never masquerade as full-wave verification:

```bash
python -m prompt2cst agent "Design a compact 868 MHz PIFA with bandwidth >= 20 MHz" \
  --output-dir outputs/agent_pifa_demo \
  --mode mock \
  --max-simulations 8 \
  --max-iterations 8 \
  --patience 3 \
  --min-improvement 0.01
```

### Run with Real openEMS or CST Studio Suite 2026

```bash
# Requires openEMS + CSXCAD installed and discoverable
python -m prompt2cst agent "Design a 868 MHz PIFA" --output-dir outputs/agent_openems --mode openems --max-simulations 6

# Requires Windows + licensed CST Studio Suite 2026 + parameterized template project
python -m prompt2cst agent "Optimize 2.45 GHz patch antenna" --output-dir outputs/agent_cst --mode cst --project-path path/to/template.cst
```

### Resume an Interrupted or Budget-Limited Task

```bash
python -m prompt2cst agent --resume --output-dir outputs/agent_pifa_demo --add-simulations 4 --add-iterations 4
```

### Other Entry Points

```bash
python -m prompt2cst design "Design a 2.45 GHz rectangular patch antenna" --json
python -m prompt2cst capabilities
python -m prompt2cst gui     # Launch PySide6/QML desktop workspace
python -m prompt2cst-mcp     # Start local FastMCP server
```

---

## 7. Optimization, Adaptive Stopping & ML Surrogates

### Adaptive Stopping (`OptimizationConfig` & `OptimizationTracker`)

Instead of executing a fixed number of sweeps blindly, `DeterministicEngineeringPolicy` tracks iteration-by-iteration progress and stops under five explicit classifications (`StopClassification`):

1. **`requirements_satisfied`**: Best feasible candidate passes resonance, S11, impedance, bandwidth, and any requested gain/efficiency targets.
2. **`converged_insignificant_improvement`**: Objective score fails to improve by at least `min_improvement` (default `0.01`) for `patience` (default `3`) consecutive iterations — first triggering bounded strategy switches (up to `max_strategy_switches=2`, e.g., `heuristic_rf` → `surrogate_guided` → `staged_optimizer`) before stopping.
3. **`budget_exhausted`**: Hard `max_simulations` or `max_steps` limit reached.
4. **`max_iterations_reached`**: `max_iterations` optimization cycles completed.
5. **`solver_unavailable` / `fatal_error`**: No valid simulation backend is installed (in `auto` mode) or repeated invalid geometry/requirement errors block execution.

### Surrogate Modeling (`src/prompt2cst/surrogate.py`)

`AntennaSurrogate` builds tabular `scikit-learn` pipelines (`RandomForestRegressor`, `GradientBoostingRegressor`, or `Ridge`) predicting physical RF metrics from parameterized geometry vectors. Evaluation enforces **`GroupShuffleSplit` grouped by `configuration_id`** so near-identical candidate repeats cannot leak across train/test splits, reporting held-out **MAE**, **RMSE**, and **R²** compared directly against a `DummyRegressor` baseline.

> **Important limitation**: Because large multi-family full-wave simulation datasets are not yet bundled in the repository, surrogate accuracy depends entirely on genuine simulation datasets supplied by the user's local solver runs.

See [docs/optimization.md](docs/optimization.md) for mathematical details.

---

## 8. Independent Verification & Evidence Separation

Every final candidate passes through `verify_candidate()` (`src/prompt2cst/agent_runtime/verifier.py`) independently of the optimizer:

- Validates positive physical dimensions, maximum envelope bounds (`max_dimension_mm`), minimum manufacturable feature widths (`min_feature_mm`), feed placement, and inset sanity.
- Re-computes resonance error, peak S11, impedance error (`|Zin - Z0|` and VSWR), and -10 dB impedance bandwidth.
- Separates evidence strictly via `EvidenceKind` and `VerificationStatus`:
  - `VERIFIED_SIMULATION` (`simulated_verified=True`): Issued **only** for `openems_fdtd` or `cst_simulation` runs where all mandatory checks pass.
  - `MOCK_SIMULATED_ONLY` (`simulated_verified=False`): Issued whenever `--mode mock` / `MockCSTRunner` produced the metrics.
  - `ESTIMATED_ONLY` / `NOT_VERIFIED` / `REJECTED`: Analytic or incomplete outputs are never promoted to simulated pass.

See [docs/verification.md](docs/verification.md).

---

## 9. Testing & Quality Checks

Run the offline verification suite locally (no CST license or openEMS runtime required; mocks only the COM/external solver boundary):

```bash
# Unittest discovery across the full test suite
python -m unittest discover -s tests -v

# Pytest suite (recommended when dev dependencies are installed)
python -m pytest -q

# Syntax & bytecode compilation check
python -m compileall -q src tests

# Dependency consistency & QML syntax lint (Windows / desktop Qt installed)
python -m pip check
pyside6-qmllint -I src/prompt2cst/qml src/prompt2cst/qml/*.qml
```

Note: `tests/test_readiness.py` asserts `sys.version_info[:2] == (3, 11)` because Python 3.11 is the official project target; running under Python 3.12+ will fail those version-check assertions while pure-logic runtime/optimizer/surrogate suites pass.

---

## 10. Security & Deterministic Compilation Invariants

Per [AGENTS.md](AGENTS.md) and [SECURITY.md](SECURITY.md):
- **No LLM-executed code**: Model outputs are parsed into strict `DesignIR` Pydantic models (`extra="forbid"`) and never executed as shell commands, Python, JavaScript, paths, or raw CST VBA macros.
- **Deterministic Compiler Only**: Only `cst_compiler.py` and `openems_backend.py` generate executable solver operations.
- **Read-Only Preview & Approval Gate**: Preview operations never invoke `Solver.Start`. Execution against CST requires an immutable saved plan, explicit human approval, and an exact SHA-256 content-hash match.
- **No Secrets in Code or Plans**: API keys (e.g., `OPENROUTER_API_KEY`) must stay in local `.env` environment variables and are redacted from logs, reports, and tracked files.

---

## 11. Known Limitations

- **Host solver dependencies**: Full-wave electromagnetic verification requires external installation of openEMS/CSXCAD or licensed CST Studio Suite 2026 on Windows.
- **Current decision policy is deterministic**: `DeterministicEngineeringPolicy` implements explicit RF engineering heuristics and adaptive stopping rather than a trained neural/RL decision policy.
- **Limited supported antenna topologies**: Production adapters focus on center-fed dipoles, wire monopoles, rectangular patches, and temple/planar PIFAs; unsupported requests fail explicitly rather than silently substituting another topology.
- **Port-only default in fast sweeps**: Far-field gain and total efficiency require explicit far-field simulation passes and are marked unavailable (`passed=None`) unless simulated.

---

## 12. Roadmap, Contributing, Citation & License

- **Roadmap**: [docs/roadmap.md](docs/roadmap.md)
- **Contributing**: See [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- **Citation**: See [CITATION.cff](CITATION.cff)

### License Notice

See [LICENSE](LICENSE). Prompt2CST currently carries **no open-source license grant**: the upstream project author removed the prior MIT license in Git commit `db5e8d9`, so all rights remain reserved by the respective copyright holders pending explicit licensing by the repository owner.
