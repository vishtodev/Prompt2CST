# Independent Verification & Evidence Integrity

Located in `src/prompt2cst/agent_runtime/verifier.py`, `verify_candidate()` ensures that neither an optimizer heuristic nor an LLM summary can mark an unsimulated or synthetic design as verified.

## Evidence Taxonomy (`EvidenceKind`)

| Evidence Kind | Source | Eligible for `VERIFIED_SIMULATION`? |
| --- | --- | --- |
| `openems_fdtd` | Executed `openEMS` FDTD solver | Yes (if all mandatory checks pass) |
| `cst_simulation` | Executed `CST Studio Suite 2026` COM run | Yes (if all mandatory checks pass) |
| `mock_simulation` | Closed-form synthetic demo physics (`--mode mock` / `MockCSTRunner`) | **No** -> `MOCK_SIMULATED_ONLY` |
| `surrogate_prediction` | `AntennaSurrogate` inference | **No** -> `ESTIMATED_ONLY` |
| `analytical_estimate` | Analytical equations in `design.py` / `calculations.py` | **No** -> `ESTIMATED_ONLY` |

## Verification Checks

`verify_candidate()` checks:

1. **`physical_dimensions`**: Confirms finite positive parameters inside `max_dimension_mm` and `geometry_valid != False`.
2. **`manufacturing_constraints`**: Flags non-PIFA dimensions smaller than `min_feature_mm` (default `0.2 mm`), invalid `feed_offset_mm` outside `(0, radiator_length_mm)`, and invalid inset depth.
3. **`target_frequency`**: Verifies `|f_res_ghz - f_target_ghz| <= tol_ghz`.
4. **`s11`**: Verifies peak/band reflection coefficient `S11 <= target_s11_db`.
5. **`impedance_matching`**: Confirms `|Zin - Z0| <= 25.0 Ω` or `S11 <= target` with `VSWR <= 2.0`.
6. **`bandwidth`**: Confirms `-10 dB` impedance bandwidth `>= target_bandwidth_mhz` when specified.
7. **`gain` / `efficiency`**: Optional checks evaluated when simulated far-field metrics are present (`passed=None` for port-only sweeps unless explicitly requested in requirements).

## Verification Statuses (`VerificationStatus`)

- `VERIFIED_SIMULATION` (`passed=True`, `simulated_verified=True`): All mandatory checks passed on genuine `openems_fdtd` or `cst_simulation` output.
- `MOCK_SIMULATED_ONLY` (`passed=False`, `simulated_verified=False`): Synthetic demo passed numerical checks but is explicitly blocked from EM verification status.
- `ESTIMATED_ONLY` / `NOT_VERIFIED` / `SIMULATION_FAILED` / `PARTIAL_VERIFIED` / `REJECTED`.
