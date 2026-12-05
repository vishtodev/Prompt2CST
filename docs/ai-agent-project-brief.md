# Technical Project Brief: Prompt2CST Autonomous Antenna Agent

**Audience**: AI Engineers, Agentic Systems Engineers, and Applied Research Teams  
**Repository**: https://github.com/vishtodev/Prompt2CST  
**Status**: Active engineering prototype (`v0.5.0b1`, deterministic policy + verified offline runtime; live full-wave solvers external/host-dependent)

---

## 1. Problem Statement

Physical engineering and CAE tools (electromagnetics, RF CAD, FDTD/FEM solvers) expose a brittle automation gap for generic coding agents:

- **Unconstrained LLM macro generation fails silently or dangerously**: Hallucinated CAD APIs, invalid mesh geometries, unit mismatches, or raw COM/VBA execution can corrupt solver state or produce unphysical numbers.
- **Naive single-metric optimization games the objective**: Optimizing only return loss magnitude (`|S11|`) often detunes center frequency, collapses impedance bandwidth, or accepts non-manufacturable dimensions.
- **No evidence separation**: Standard pipelines frequently blur closed-form approximations, ML surrogate predictions, and genuine full-wave electromagnetic simulations (`CST Studio Suite` / `openEMS`).

Prompt2CST addresses this by combining **typed intermediate representations (`DesignIR`)**, a **stateful observation-driven agent runtime**, **deterministic domain tools**, **adaptive optimization stopping**, and **explicit evidence provenance**.

---

## 2. Architecture & Control Loop

```text
Goal Prompt / Spec
       │
       ▼
AntennaAgentRuntime (AntennaTaskState + AgentBudget + atomic agent_checkpoint.json)
       │
       ├──► DecisionPolicy (DeterministicEngineeringPolicy; pluggable ABC for learned policies)
       │          │
       │          ▼  selects next tool + validated Pydantic inputs
       ├──► ToolRegistry (14 engineering tools: parse, calc, geometry, validate, sim, S11/Zin, optimize, surrogate, verify)
       │          │
       │          ▼  structured observation + JSONL trace (agent_trace.jsonl)
       ├──► Objective & OptimizationTracker (normalized score, improvement, patience, strategy switch)
       │
       └──► Independent Verifier (verify_candidate) ──► evaluation_summary.json + final_report.md
```

### Core Trust & Validation Boundaries
1. **Schema-First Tool Execution (`StrictRuntimeModel`, Pydantic v2 `extra="forbid"`)**: Every tool in `ToolRegistry` validates inputs before execution and outputs afterward; malformed calls return structured `ToolResult` errors without corrupting runtime state.
2. **Deterministic Solver Compilation**: Executable CST History List VBA (`cst_compiler.py`) and openEMS FDTD scripts (`openems_backend.py`) are compiled strictly from validated `DesignIR`, never synthesized by free-form code generation. Live CST writes require an immutable plan ID and exact SHA-256 content hash approval.
3. **Host-Honest Capability Probing (`probe_capabilities`)**: Runtime inspects whether Python `3.11`, `openEMS`/`CSXCAD`, or `CST Studio Suite 2026` COM is genuinely present instead of silently substituting fake simulation numbers (`--mode mock` must be requested explicitly).

---

## 3. Key AI & Systems Engineering Decisions

| Design Choice | Rationale |
| --- | --- |
| **State Machine + Checkpointing Over One-Shot Chains** | Electromagnetic evaluations are expensive. Every step atomically persists `agent_checkpoint.json` (temp-file swap + strict `schema_version` validation) and appends `agent_trace.jsonl` so long optimization runs can pause at budget boundaries and resume cleanly (`runtime.resume()`). |
| **Observation-Driven Policy Abstraction (`DecisionPolicy` ABC)** | Separates action selection (`DeterministicEngineeringPolicy`) from tool execution and state storage, enabling future learned/LLM reasoning policies without modifying solver safety invariants. |
| **Normalized Multi-Metric Objective & Non-Regression** | Combines normalized resonance error, S11 deficit, complex impedance error (`|Zin - Z0|`), and bandwidth deficits; assigns `INFEASIBLE_SCORE = 1e9` to invalid geometry or incomplete simulation results so infeasible candidates never outrank valid ones. |
| **Adaptive Stopping + Bounded Budget Enforcement** | Tracks `best_score`, step `improvement`, and `consecutive_no_improvement` against `min_improvement` and `patience`, triggering bounded strategy switches before stopping cleanly. Optimizer calls wrap runners in `_BudgetBoundedRunner` so `AgentBudget.max_simulations` cannot be exceeded inside inner sweeps. |
| **Leakage-Safe ML Surrogate Evaluation** | `AntennaSurrogate` (`scikit-learn` Random Forest / Gradient Boosting / Ridge) evaluates metrics via `GroupShuffleSplit` grouped by `configuration_id` against a `DummyRegressor` baseline, explicitly blocking inflated metrics from duplicate sweep points. |
| **Evidence Separation in Independent Verification** | `verify_candidate()` audits dimensions, manufacturing bounds, S-parameters, and `EvidenceKind`. Only genuine `openems_fdtd` or `cst_simulation` runs can earn `VERIFIED_SIMULATION`; closed-form mock runs are permanently gated to `MOCK_SIMULATED_ONLY`. |

---

## 4. Reproducible Evaluation & Observable Demo

A zero-dependency CLI demonstration executes a two-phase bounded run (`max_simulations=1` -> atomic checkpoint pause -> `resume()` from checkpoint -> S11/impedance diagnosis -> geometry length adaptation -> independent verification):

```bash
python -m prompt2cst demo
```

This writes machine-readable traces and evaluation outputs cleanly to `outputs/agent_demo/`:
- `agent_trace.jsonl`: Step-by-step decisions, tool names, status, duration, objective scores, and condensed observations.
- `evaluation_summary.json`: Compact scorecard (`task_completed`, `constraints_satisfied`, `tool_calls`, `simulations`, `iterations`, `stop_classification`, `verification_status`, `evidence_kind`).
- `agent_checkpoint.json` & `final_report.md`: Resumable task state and auditable Markdown report.

---

## 5. Current Limitations & Next Research Directions

### Honest Limitations
- **Deterministic heuristic policy today**: The current `DecisionPolicy` uses domain engineering rules rather than a trained foundation model or RL agent; no neural model weights were trained in this repository.
- **External EM solver dependency**: Full-wave verification requires locally installed `openEMS`/`CSXCAD` or licensed Windows `CST Studio Suite 2026`. Offline verification tests mock the solver/COM boundary or run explicit `MOCK_SIMULATION` physics.
- **Surrogate data scarcity**: While the `scikit-learn` training/evaluation pipeline and leakage guards are verified, large multi-topology full-wave training datasets are not yet bundled.

### Next Steps
1. Generate multi-topology full-wave EM sweep corpora (`openEMS` / `CST`) and calibrate surrogate error bounds vs. solver ground truth.
2. Add an optional LLM-backed diagnostic `DecisionPolicy` over structured `ToolResult` traces while retaining strict Pydantic/`DesignIR` execution guardrails.
3. Integrate automated mesh and domain convergence checks directly inside the agent verification gate prior to issuing `VERIFIED_SIMULATION`.
