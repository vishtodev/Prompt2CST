# Optimization, Adaptive Stopping & Surrogate Modeling

Prompt2CST combines deterministic RF search heuristics, staged multi-parameter optimization (`src/prompt2cst/optimizer/`), adaptive improvement-based stopping (`src/prompt2cst/agent_runtime/policy.py`), and configuration-grouped surrogate modeling (`src/prompt2cst/surrogate.py`).

## Multi-Metric Normalized Objective

Both `src/prompt2cst/agent_runtime/objective.py` and `src/prompt2cst/optimizer/schema.py` avoid single-metric S11 gaming by normalizing each engineering error relative to tolerance scales:

- **Resonant frequency error**: `|f_res - f_target| / tol_ghz`
- **Reflection coefficient (`S11`) deficit**: penalized smoothly until `S11 <= target_s11_db`
- **Impedance matching error**: normalized distance between `Zin = R + jX` and `Z0` (typically `50 Ω`)
- **Bandwidth deficit**: penalized when `-10 dB` bandwidth falls below `target_bandwidth_mhz`
- **Gain / efficiency deficits**: evaluated when explicitly specified in requirements
- **Infeasible geometry / missing core metrics**: assigned `INFEASIBLE_SCORE = 1e9`, `feasible=False`, and `all_requirements_satisfied=False` so invalid or incomplete candidates never falsely trigger convergence or replace valid designs.

## Adaptive Optimization & Stopping Criteria

Configured via `OptimizationConfig`:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `max_iterations` | `10` | Maximum optimization-and-revision cycles. |
| `max_simulations` | `10` | Maximum EM simulation attempts for the task. |
| `patience` | `3` | Consecutive iterations allowed with improvement `< min_improvement`. |
| `min_improvement` | `0.01` | Minimum normalized objective decrease required to reset `consecutive_no_improvement`. |
| `max_strategy_switches` | `2` | Bounded strategy transitions before declaring plateau convergence. |

### Stopping Classifications (`StopClassification`)

1. `requirements_satisfied` — current candidate passes all mandatory spec constraints (`all_requirements_satisfied=True`).
2. `converged_insignificant_improvement` — consecutive insignificant improvements reach `patience` and allowed strategy switches (`heuristic_rf` → `surrogate_guided` → `staged_optimizer`) are exhausted.
3. `budget_exhausted` — `max_simulations` or `max_steps` limit reached.
4. `max_iterations_reached` — iteration counter reaches `max_iterations`.
5. `solver_unavailable` / `fatal_error` — no usable simulation backend (under `--mode auto` / `--mode none`) or unrecoverable schema/geometry failure.

## Staged Optimization Non-Regression & Caching

- **`StagedOptimizer` (`src/prompt2cst/optimizer/staged_optimizer.py`)**: Progresses across Stage A (`RESONANCE`), Stage B (`IMPEDANCE`), Stage C (`S11_BANDWIDTH`), and Stage D (`PERFORMANCE`), guarding previously satisfied stages against later regressions.
- **Deterministic Cache Identity (`src/prompt2cst/optimizer/pipeline.py`)**: Candidate cache hashes incorporate geometry parameters **plus** solver frequency range, mesh refinement, domain bounds, port excitation, and solver settings so changing simulation fidelity never reuses stale cache entries.

## Scikit-Learn Surrogate Framework (`src/prompt2cst/surrogate.py`)

`AntennaSurrogate` supports `RandomForestRegressor`, `GradientBoostingRegressor`, and `Ridge` targets (`resonance_ghz`, `s11_db`, `bandwidth_mhz`):

- Enforces `GroupShuffleSplit` grouped by `configuration_id` so multi-sample sweeps of the same geometry never leak between train and held-out test folds.
- Reports `MAE`, `RMSE`, and `R²` alongside `DummyRegressor` baselines and sets explicit status labels: `VALIDATED_METRICS`, `INSUFFICIENT_DATA`, or `NO_HELD_OUT_TEST`.
- **Current status**: Verified end-to-end on synthetic/regression test datasets; large multi-topology full-wave EM datasets are required before enabling surrogate-first optimization in production.
