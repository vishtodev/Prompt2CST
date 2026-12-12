# Analytic patch model and its measured gap (research step 1)

**Status:** step 1 of [research-proposal.md](research-proposal.md), done on
12 December 2026 without any new CST run. The analytic model was compared with
the 6 exported CST simulations (one design, cand_005, at six meshes) and 4
openEMS runs (four designs). **Only one independent CST design exists**, so
how the gap varies with substrate, frequency and patch shape is **not
measured yet**.

## The model (`src/prompt2cst/learning/analytic_patch.py`)

`simulate_patch(geometry, substrate, frequencies)` returns complex input
impedance and S11 over a sweep in about 1–3 ms. It is deterministic,
has no CST dependency, and is scored with the same sampled definitions as CST
and openEMS (`AnalyticPatchResult.metrics` → `rf_metrics.sampled_s11_metrics`).

| Part | Formula |
| --- | --- |
| εeff, ΔL | Hammerstad (same as `design.calculate_rectangular_patch`) |
| Resonance | f_r = c / (2 (L + 2ΔL) √εeff) |
| Q | Q_rad from Jackson & Alexopoulos; Q_d = 1/tanδ; Q_c = k0 η0 h / (2 R_s) |
| Edge resistance | Balanis slot G1 and G12, R_edge = 1/(2(G1+G12)) × Q_t/Q_rad |
| Feed | R(x0) = R_edge cos²(π x0 / L); parallel RLC with Q_t; series probe reactance with 0.5 mm equivalent radius |

Not modelled: finite ground, metal thickness, surface waves, higher-order
modes. `GapParameters` (εeff scale, fringing scale, Q_rad scale, edge-resistance
scale, feed-reactance offset, log-dispersion of εr) default to the identity;
step 2 randomizes them.

## How the gap was measured (`src/prompt2cst/learning/gap.py`)

```powershell
.\.venv\Scripts\python.exe -m prompt2cst analytic-gap --cst-records outputs\datasets\cst_patch_v1_20261208\records.jsonl --openems-candidates outputs\agent_patch_openems\candidates --name analytic_gap_20261212
```

The command is read-only with respect to every source. It writes
`outputs/analytic_gap/analytic_gap_20261212/gap_report.json`, which is
gitignored, and never overwrites an existing report. The model is evaluated on
the reference span widened by 20 % around f0. This matters because the openEMS
sweeps cover only 2.389–2.511 GHz, which would hide the model's resonance.

## Results (model minus reference)

| Reference | Design | Ref. f_res (GHz) | Model f_res (GHz) | f_res error | R_in @ res error | X_in @ res error | S11 min error |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| CST, default mesh | cand_005 | 2.4260 | 2.5417 | +4.77 % | +6.5 Ω | −4.0 Ω | −5.4 dB |
| CST, L1 (27k cells) | cand_005 | 2.4305 | 2.5417 | +4.58 % | +6.4 Ω | −4.0 Ω | −5.3 dB |
| CST, L5 (97k cells, finest) | cand_005 | 2.4395 | 2.5417 | +4.19 % | +6.6 Ω | −6.3 Ω | −6.0 dB |
| openEMS | cand_001 (L 28.81, feed 10.67) | 2.3963 | 2.4827 | +3.60 % | +4.3 Ω | −0.3 Ω | −1.6 dB |
| openEMS | cand_003 (L 28.18, feed 10.67) | 2.4461 | 2.5349 | +3.63 % | +4.0 Ω | −0.3 Ω | −1.4 dB |
| openEMS | cand_004 (L 28.18, feed 9.67) | 2.4480 | 2.5381 | +3.68 % | +5.7 Ω | −1.2 Ω | −2.5 dB |
| openEMS | cand_005 (L 28.18, feed 8.67) | 2.4529 | 2.5415 | +3.61 % | +7.6 Ω | −3.2 Ω | −5.7 dB |

L2–L4 lie between L1 and L5; all values are in the report. First-order implied
corrections (each estimated alone, not a joint fit):

| Correction | CST (6 meshes, 1 design) | openEMS (4 designs) |
| --- | --- | --- |
| εeff scale | 1.086–1.098 | 1.073–1.075 |
| Edge-resistance scale | 0.839–0.845 | 0.781–0.815 |
| Feed-reactance offset | +4.0 to +6.3 Ω | +0.3 to +3.2 Ω |

## What this means

- **The gap is large but systematic.** The model resonates 3.6–4.8 % high and
  overestimates feed resistance by about 15–22 %. Across the four openEMS
  designs the resonance error varies by only 0.08 percentage points. A
  constant correction would remove most of the gap for designs like these. That
  is what domain randomization needs: the real solver should sit inside a
  moderate range of corrections, not far outside it.
- **The model–solver gap is about 8× larger than the solver–solver gap.** On
  cand_005, CST (finest mesh) and openEMS differ by 0.55 % in resonance. The
  model differs from either by about 4 %. CST mesh refinement moves the
  resonance by 0.56 % (default mesh to L5).
- **The feed law looks right.** Across three feed positions the implied
  edge-resistance scale stays within 0.78–0.82. So the cos² dependence
  matches openEMS and only the level is off.
- **Feed reactance is the least certain part.** The reference ports have no
  pin, and the gap differs between CST and openEMS (about 5 Ω against about
  1 Ω). It needs the widest randomization range.

## Limits

- One CST design and four openEMS designs, all FR4 (εr 4.3, h 1.6 mm) near
  2.45 GHz with the same width. The gap's dependence on substrate, frequency,
  W/L and ground size is **not measured**.
- The model has no finite-ground term. The CST and openEMS grounds are only
  6 mm beyond the patch, which may explain part of the resonance error. This is
  **not tested**.
- Implied corrections are single-parameter estimates. The parameters interact,
  for example εeff scale and fringing scale both move the resonance.

## Consequence for step 2

Set the initial randomization ranges to cover these values with margin, for
example εeff scale 1.00–1.15, edge-resistance scale 0.6–1.1 and feed-reactance
offset −5 to +15 Ω. Then widen them where the gap is unmeasured. Before any
claim that the range covers CST in general, a small approval-gated CST batch
across substrates and frequencies (about 10–20 designs) is needed. That is the
first CST spend of the research plan and needs explicit approval.
