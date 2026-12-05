# Antenna Agent Runtime

Located in `src/prompt2cst/agent_runtime/`, the Antenna Agent Runtime implements an **observe-decide-execute-checkpoint** loop for iterative antenna design and optimization.

## Modules

| Module | Responsibilities |
| --- | --- |
| `state.py` | `AntennaTaskState`, `AgentBudget`, `OptimizationConfig`, `OptimizationTracker`, `CapabilityStatus`, `ExecutionTraceEntry`, `EvaluationSummary`, atomic JSON checkpointing (`save_task_checkpoint`, `load_task_checkpoint`). |
| `tools.py` | `ToolRegistry` wrapping **14 engineering tools** and `probe_capabilities()` for honest host runtime detection. |
| `objective.py` | Normalized constraint-aware `evaluate_candidate_objective()` returning `ObjectiveEvaluation`. |
| `policy.py` | Abstract `DecisionPolicy` protocol and `DeterministicEngineeringPolicy` with 5 adaptive stopping rules and bounded strategy switching. |
| `verifier.py` | `verify_candidate()` independent requirement, physical, manufacturing, and evidence verification. |
| `runtime.py` | `AntennaAgentRuntime` loop orchestration, JSONL trace logging (`agent_trace.jsonl`), resume support, `agent_checkpoint.json`, `evaluation_summary.json`, and `final_report.md` generation. |

## Registered Engineering Tools (14)

`ToolRegistry` validates tool inputs before execution and returns structured `ToolResult` objects (`status: "success" | "error" | "blocked"`):

1. **`parse_requirements`**: Extracts RF frequency band, S11 target, bandwidth, impedance, wearable/envelope flags, and candidate topologies.
2. **`validate_spec`**: Checks specification consistency and supported family coverage.
3. **`analytical_calculations`**: Computes wavelength and first-pass physical geometry dimensions.
4. **`generate_geometry`**: Builds canonical `DesignIR` via `adapters.py` and computes deterministic geometry parameters.
5. **`validate_geometry`**: Runs `validate_design()` geometry & clearance checks before any simulation attempt.
6. **`inspect_or_modify_geometry`**: Applies directional engineering revisions (e.g., scaling radiator length to shift resonance down/up, shifting feed offset for input resistance matching, adjusting substrate/radiator bandwidth geometry).
7. **`run_em_simulation`**: Dispatches to real `openems`, real `cst`, `mock` synthetic physics (only when explicitly requested), or a custom runner; records `EvidenceKind`.
8. **`analyze_s11_resonance`**: Extracts resonant frequency, detuning offset, and reflection depth.
9. **`analyze_impedance_bandwidth`**: Evaluates complex `Zin`, VSWR, impedance error, and -10 dB fractional/absolute bandwidth.
10. **`analyze_gain_efficiency`**: Evaluates far-field gain and total efficiency when far-field results are present.
11. **`run_optimizer`**: Runs bounded multi-stage or surrogate-assisted optimization passes when heuristic steps plateau.
12. **`predict_surrogate`**: Queries a fitted `AntennaSurrogate` model (or reports cleanly when unfitted / out-of-distribution).
13. **`compare_candidates`**: Ranks evaluated `DesignCandidateRecord` entries while rejecting infeasible geometries.
14. **`verify_design`**: Runs `verify_candidate()` independently of the policy or optimizer.

## Budget & Checkpointing

`AgentBudget` enforces hard limits:
- `max_steps` (default: `30`) — total tool invocations across the task.
- `max_simulations` (default: `10`) — maximum EM simulation attempts (`--mode openems/cst/mock`).

Every step saves atomically to `<output_dir>/agent_checkpoint.json` via temporary write-and-replace so interrupted or budget-exhausted tasks can resume cleanly with additional budget:

```bash
python -m prompt2cst agent --resume --output-dir outputs/my_task --add-simulations 5 --add-iterations 5
```
