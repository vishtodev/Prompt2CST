# Data preparation guide (CST training data)

For whoever prepares the training data. Read this whole page before running
anything. It assumes no prior knowledge of the project.

## 1. What the data is for

We are training a small model that improves antenna designs from simulation
feedback. One family first: the **probe-fed rectangular microstrip patch**.
The model learns from many CST simulations:

- what was asked (the **specification**: target frequency, band, substrate);
- what was tried (the **design**: patch length, width, feed position, ground size);
- what CST returned (the **result**: resonance, S11, input impedance), or how the run **failed**.

Failed and off-target designs are **wanted**. The model must learn where
designs fail, so never drop them.

## 2. Ground rules

1. **Do not touch** `outputs/agent_patch_openems/` (the frozen `cand_005`
   baseline) or any existing run folder in `outputs/`. Write new data only to
   new, uniquely named folders.
2. **CST is driven only through Prompt2CST commands.** No hand-written VBA,
   no separate Python scripts calling CST, and no clicking through CST to
   "fix" a run.
3. **Every batch is approved first.** You plan a batch (no CST), the project
   owner reviews the manifest, then it runs with `--approve` and the exact
   manifest hash.
4. **Never edit results.** If something looks wrong, record it and report it.
5. **Git:** work on a branch, never commit `outputs/` (it is gitignored), push
   only to `vishtodev/Prompt2CST`, never to `origin`, and never force-push.

## 3. One-time setup

```powershell
git clone https://github.com/vishtodev/Prompt2CST.git
cd Prompt2CST
.\setup.bat
.\.venv\Scripts\python.exe -m unittest discover -s tests          # must pass before anything else
& "C:\Program Files\CST Studio Suite 2026\AMD64\CST DESIGN ENVIRONMENT_AMD64.exe" -regserverperuser
.\.venv\Scripts\python.exe -m prompt2cst.cli cst-preflight --solver-test
```

- Use a **normal PowerShell, not "Run as administrator"**. Elevated terminals
  can't see the per-user CST registration, and preflight then reports
  `blocked_elevated_process`.
- Preflight must end with `"status": "completed"` and about 1,001 S11 samples.
- CST 2026 **Learning Edition** is enough, but it caps meshes at 100,000
  cells. Check that its licence terms allow this volume of runs and their use
  in a publication.

## 4. What exists today, and what still has to be built

| Piece | Status |
| --- | --- |
| Build one probe-fed patch design → DesignIR (`probe_fed_patch.probe_fed_patch_to_design_ir`) | Ready |
| Approval-gated batch runner pattern (`cst_mesh_study.py`: manifest → plans → approved run) | Ready, use as the template |
| Fixed-mesh support (`MeshConfiguration`) and cell counts read from CST's log | Ready |
| Convert finished runs into training records (`dataset-export`) | Ready |
| **Batch generator for many designs and specs (`dataset-plan` / `dataset-run`)** | **To build** (section 6) |
| **Spec stored with every run** (the converter currently knows only cand_005's spec) | **To build** |

## 5. Sampling plan (version 1)

**Fixed for every run:**

- Family: probe-fed rectangular patch.
- Solver: CST time domain.
- Sweep: 0.75·f₀ to 1.25·f₀ with 1,001 samples.
- Boundaries: expanded open on all faces.
- Metal: 0.035 mm PEC.
- Port: 50 Ω.
- **Mesh: 19 cells per wavelength, 25 cells per max box edge** (level L4 from the mesh study, about 76k cells at 2.45 GHz).

**Specifications (what the antenna should do):**

| Field | Values |
| --- | --- |
| f₀ | 1.5–5.5 GHz |
| Target band | f₀ ± 1 % (about 2 % fractional bandwidth), S11 ≤ −10 dB |
| Substrate εr / tan δ | 2.2 / 0.0009 · 3.0 / 0.0010 · 3.55 / 0.0027 · 4.3 / 0.02 · 6.15 / 0.0027 (typical datasheet values; record what you use) |
| Substrate height | 0.8, 1.6, 3.2 mm |

**Designs (sampled in normalized coordinates, then converted to mm by `learning/normalize.py`):**

| Coordinate | Range | Meaning |
| --- | --- | --- |
| `length_ratio` | 0.85–1.10 | patch length ÷ closed-form length |
| `width_ratio` | 0.70–1.50 | patch width ÷ closed-form width |
| `feed_inset_ratio` | 0.05–0.95 | feed distance from the radiating edge ÷ (L/2); 0 = edge, 1 = centre |
| `ground_margin_x_h`, `ground_margin_y_h` | 2–8 | extra ground per side, in substrate heights |

Use Sobol or Latin-hypercube sampling with a recorded random seed. The ranges
are deliberately wide, so some designs will miss: that is intended.

**Test specifications, frozen BEFORE any training data is made:**

- Every spec with f₀ in **2.3–2.7 GHz** (interpolation test);
- every spec with f₀ in **4.8–5.5 GHz** (extrapolation test);
- every spec with **εr 6.15** (unseen substrate).

Write them to `data/specs/test_specs_v1.json`, record its SHA-256, and never
generate training runs for those specs.

## 6. What to build: `dataset-plan` / `dataset-run`

Copy the structure of `src/prompt2cst/cst_mesh_study.py`:

1. `dataset-plan --seed S --n N --specs train_specs.json` (no CST): for each
   sampled (spec, design), denormalize → `probe_fed_patch_to_design_ir(...,
   mesh=MeshConfiguration(lines_per_wavelength=19, cells_per_max_box_edge=25))`
   → store an approval-gated plan with `PlanService`. Then write
   `manifest.json` containing **the spec, the normalized and mm design, the
   seed, plan_id and approval_hash** for every entry. Print the manifest
   SHA-256.
2. `dataset-run --study-dir D --manifest-sha256 H --approve`: run each entry
   through `cst_validation.run_probe_patch_validation` in its own sub-folder.
   **Continue after a failed run** (unlike the mesh study): a failed design is
   data. Stop only on workflow problems (lost CST connection, licence error,
   locked files).
3. Extend `learning/convert.py` to read the spec from the manifest entry
   instead of `SPEC_REGISTRY`.
4. Add offline tests that mock only the CST boundary (see
   `tests/test_cst_mesh_study.py`).

Get a code review from the project owner before the first live batch.

## 7. Running batches

| Phase | Runs | ≈ Time |
| --- | ---: | ---: |
| Smoke test | 20 | 15 min |
| Pilot | 500 | 7–8 h (overnight) |
| Training set | 3,000 | ≈ 2 days |

Measured speed is about 45 seconds per run, or roughly 70 per hour. Before a long batch:

- close other programs (CST used about 90 % of 16 GB RAM);
- keep the PC awake and plugged in;
- pause OneDrive sync if possible, because it locks new files;
- run in a non-elevated PowerShell.

After every batch:

```powershell
.\.venv\Scripts\python.exe -m prompt2cst.cli dataset-export --source outputs\<batch-folder> --name <batch>_v1
```

## 8. What one record looks like

`dataset-export` writes `records.jsonl`, one JSON object per simulation, plus
`export_summary.json`. Each record holds:

- **Identity:**
  - `design_id`: the physical antenna. Mesh variants and repeats share it.
  - `simulation_id`: one per run.
  - `spec_id` and `simulation_config_id`.
- **Inputs:** the spec, raw millimetre geometry, substrate, the reference
  (closed-form) design and the normalized coordinates.
- **Result:** for `record_kind = simulation` only: resonance, S11 at f₀ and
  minimum, the band containing f₀, Zin, VSWR, mesh cells and solver time.
- **Label** (`outcome`, first matching rule wins): `edge_resonance` →
  `no_match` → `off_target` → `band_not_covered` → `spec_met`.
- **Failures:** `record_kind = workflow_failure` or `geometry_rejection`. They
  have no result, and record the failing stage and error instead.
- **Provenance:** run-record path, plan hash, DesignIR hash, and SHA-256 of
  the raw S11 files.

## 9. Quality checks for every batch (send these numbers)

- [ ] Planned, completed and failed counts, broken down by failure stage.
- [ ] ≥ 95 % of runs produce a record. Failed designs are fine; *workflow* failures should be rare.
- [ ] Every completed run has `steady_state_reached = true` and mesh cells below 100,000.
- [ ] `summary_metrics_mismatches` in `export_summary.json` is empty.
- [ ] No duplicate `simulation_id`. Repeated `design_id`s only where intended.
- [ ] No record belongs to a frozen test spec.
- [ ] The outcome mix isn't 100 % one label. If it is, the sampling ranges need adjusting.

## 10. Deliverables

1. The batch folders (kept locally or on a shared drive, **not in Git**).
2. The exported `records.jsonl` and `export_summary.json` for each batch.
3. A short note per batch covering the seed, counts, the quality checks
   above, and anything unusual.
4. Code changes (the batch generator and tests) as a pull request to `vishtodev/Prompt2CST`.

## 11. Common problems

| Symptom | Cause and fix |
| --- | --- |
| `com_not_registered` or `Invalid class string` | Run the `-regserverperuser` command above, in a normal terminal |
| `blocked_elevated_process` | You're in an Administrator terminal; open a normal one |
| `PermissionError` on `.tmp` → `.json` | OneDrive or antivirus held the file; writes retry automatically; pause OneDrive if it persists |
| Solver stage fails with a mesh or cell message | The design exceeds the Learning Edition limit. This is a valid `workflow_failure`; keep it and report the count. |
| Many `edge_resonance` labels | The resonance falls outside the sweep; check the sweep is 0.75–1.25·f₀ |
