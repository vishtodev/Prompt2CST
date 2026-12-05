# System Architecture

Prompt2CST is a **Python 3.11 / PySide6** desktop application, CLI toolchain, FastMCP server, and observation-driven **Antenna Agent Runtime** with deterministic EM compilation for **CST Studio Suite 2026** and **openEMS FDTD**.

![Prompt2CST Antenna Agent Runtime Architecture](../assets/architecture/agent_runtime_architecture.svg)

## Architectural Layers

1. **User & Agent Entry Points**
   - **Desktop GUI (`prompt2cst-gui`)**: PySide6/QML liquid-glass workspace backed by `Prompt2CSTController` and persistent swarm sessions (`swarm_sessions/*.json`).
   - **CLI (`prompt2cst`)**: Exposes both deterministic design/diagnostic commands (`design`, `doctor`, `capabilities`, `openems-*`, `cst-*`) and the autonomous `prompt2cst agent` loop.
   - **Local FastMCP Server (`prompt2cst-mcp`)**: Exposes read-only design preview and approval-gated CST execution tools (`server.py`).

2. **Specification, RF Physics & Canonical DesignIR**
   - `autonomous.py` / `prompt_intent.py` extracts structured antenna requirements from natural-language prompts or YAML/JSON specs (`examples/smart_glasses_2.45ghz.yaml`).
   - `calculations.py` and `design.py` compute wavelength, effective permittivity, and first-pass antenna geometry for supported families (center-fed dipole, wire monopole, rectangular patch, temple/planar PIFA).
   - `adapters.py` and `design_ir.py` convert every family into one canonical `DesignIR` schema (`extra="forbid"`).
   - `validation.py` enforces deterministic frequency, physical dimension, feed, and envelope bounds.

3. **Antenna Agent Runtime (`src/prompt2cst/agent_runtime/`)**
   - Manages stateful, resumable execution (`AntennaTaskState`, `AgentBudget`, atomic `agent_checkpoint.json`).
   - `DeterministicEngineeringPolicy` selects one validated tool per step from the 14-tool `ToolRegistry` based on observed outputs.
   - See [agent-runtime.md](agent-runtime.md) for full details.

4. **Adaptive Optimization & Surrogate Layer**
   - `src/prompt2cst/agent_runtime/objective.py` provides constraint-aware multi-metric objective scoring (`INFEASIBLE_SCORE = 1e9` for invalid/unsimulated candidates).
   - `src/prompt2cst/optimizer/` provides staged parameter tuning (Resonance → Impedance → S11/Bandwidth → Performance), stage non-regression protection, and solver/mesh-aware cache keys (`runner.py`, `staged_optimizer.py`).
   - `src/prompt2cst/surrogate.py` trains `scikit-learn` regressors evaluated strictly with `GroupShuffleSplit` across design configurations.

5. **Execution & Trust Boundaries**
   - **No LLM-executed code**: LLM/agent planning outputs populate Pydantic schemas only — never shell commands, Python, JavaScript, paths, or raw VBA macros.
   - **Preview vs. Execution Separation**: Preview never invokes `Solver.Start`. Live CST execution requires an immutable plan, explicit human approval, and an exact SHA-256 content-hash match (`plans.py`).
   - **Independent Verification (`verifier.py`)**: Strictly separates `VERIFIED_SIMULATION` (`openems_fdtd` / `cst_simulation`) from `MOCK_SIMULATED_ONLY` and `ESTIMATED_ONLY`.
