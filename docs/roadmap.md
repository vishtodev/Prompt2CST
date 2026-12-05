# Roadmap

Prompt2CST is being developed incrementally toward a reliable, autonomous antenna engineering agent.

## Completed / Verified Milestones

- **v0.5.0b1 Core Platform**: Canonical `DesignIR`, strict Pydantic v2 validation, deterministic CST History List compiler, SHA-256 plan approval gate, FastMCP server, and PySide6/QML desktop app.
- **Stage 2 & 3 Reliability Repairs**:
  - Unlink stale openEMS `results.json` prior to simulation runs (`openems_backend.py`).
  - Normalized multi-objective optimization scoring (`compute_normalized_metric`), stage non-regression protection, deterministic `INFEASIBLE_GEOMETRY` rejection, and solver/mesh-aware cache keys.
- **ML Surrogate Evaluation Framework**: `AntennaSurrogate` (`scikit-learn`) with configuration-grouped `GroupShuffleSplit` validation and dummy baseline comparisons.
- **Milestone 1 — Antenna Agent Runtime (`src/prompt2cst/agent_runtime/`)**: Stateful observe-decide-execute-checkpoint loop, 14 registered engineering tools, atomic JSON checkpointing, and independent `verify_candidate()` separation of mock vs. full-wave EM evidence.
- **Milestone 2 — Adaptive Optimization & CLI**: `OptimizationConfig` / `OptimizationTracker` with `min_improvement`, `patience`, bounded strategy switches, and user-facing `prompt2cst agent` + `--resume` CLI.

## Active & Planned Milestones

1. **Live Multi-Candidate openEMS & CST Dataset Generation**:
   - Run automated parametric sweeps on hosts with openEMS and CST Studio Suite 2026 to build genuine simulated training datasets (PIFA, rectangular patch, monopole, dipole).
2. **Data-Verified Surrogate Calibration**:
   - Benchmark surrogate prediction error across held-out geometry families on genuine full-wave datasets before enabling surrogate-guided pruning by default.
3. **Additional Supported Antenna Topologies**:
   - Extend `DesignIR`, deterministic sizing, and verification rules to dual-band patches, meandered monopoles, and slot/loop wearable antennas with explicit capability gates.
4. **LLM-Assisted Diagnostics Over Deterministic Tool Boundaries**:
   - Add an optional `DecisionPolicy` implementation backed by LLM failure reasoning over typed `ToolResult` observations while keeping all geometry edits, solver calls, and CST compilation strictly deterministic.
5. **Automated Mesh & Domain Convergence Gates Inside Agent Loop**:
   - Integrate `openems-verify-mesh` / `openems-verify-domain` convergence checks directly into final verification before returning `VERIFIED_SIMULATION`.
