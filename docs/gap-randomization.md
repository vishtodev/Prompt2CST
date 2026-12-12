# Gap randomization and build tolerances (research step 2)

**Status:** step 2 of [research-proposal.md](research-proposal.md), done on
12 December 2026 without any new CST run. The default prior `gap_prior_v1`
covers all 10 reference cases: 6 CST meshes of one design and 4 openEMS
designs. A deliberately narrow prior covers none, so the check can fail. **The
prior ranges were chosen after seeing these cases, so this is a calibration,
not an independent test.** Whether the prior covers other substrates,
frequencies and shapes is **not measured**.

Code: `src/prompt2cst/learning/randomization.py`. It builds on step 1,
[analytic-patch-model.md](analytic-patch-model.md).

## Gap prior (`GapPrior`, version `gap_prior_v1`)

Each synthetic pre-training task draws one `GapParameters` vector. The
parameters are independent, and sampling is seeded and deterministic.

| Parameter | Range | Basis |
| --- | --- | --- |
| εeff scale | 1.00–1.16, uniform | Step-1 first-order estimates 1.073–1.098; the identity is included |
| Fringing scale | 0.7–1.5, log-uniform | Not measured; wide guess |
| Q_rad scale | 0.7–1.4, log-uniform | Not measured directly; wide guess |
| Edge-resistance scale | 0.6–1.1, uniform | Step-1 estimates 0.78–0.85 |
| Feed-reactance offset | −5 to +15 Ω, uniform | Step-1 estimates +0.3 to +6.3 Ω; pinless reference ports |
| εr log-dispersion slope | −0.03 to 0, uniform | Not measured; FR4-like εr falls with frequency |

## Coverage check (`check_coverage`, CLI `gap-coverage`)

```powershell
.\.venv\Scripts\python.exe -m prompt2cst gap-coverage --cst-records outputs\datasets\cst_patch_v1_20261208\records.jsonl --openems-candidates outputs\agent_patch_openems\candidates --samples 400 --seed 0 --name gap_coverage_20261212_heldout
```

The command is read-only and never overwrites a report. The report is in
`outputs/gap_coverage/gap_coverage_20261212_heldout/coverage_report.json`,
which is gitignored. Each reference case gets three checks:

- **Reachable:** a bounded least-squares fit, from the prior centre plus four
  random starts, finds a gap vector inside the prior box. That vector must
  reproduce the reference resonance (±0.3 %), R_in (±2 Ω) and X_in (±2 Ω) at
  the model's continuous S11 minimum.
- **Typical:** each of those three reference values lies within the central
  95 % of the prior-predictive distribution, from 400 draws.
- **Held out:** with the fitted gap, the model is scored on the reference's
  own frequency samples. It is compared on S11 at f0 and the −10 dB bandwidth,
  neither of which was used in the fit.

### Results

| Reference | Reachable | Percentile of ref. (f_res, R, X) | S11 @ 2.45 GHz, ref. → fitted model | −10 dB BW, ref. → fitted model |
| --- | --- | --- | --- | --- |
| CST default mesh | yes | 33, 44, 46 | −9.03 → −8.79 dB | n/a (f0 not matched) |
| CST L1 | yes | 35, 44, 46 | −10.06 → −9.83 dB | 38.5 → n/a (model −9.83 dB at f0) |
| CST L2 | yes | 35, 44, 50 | −10.03 → −9.40 dB | 38.5 → n/a |
| CST L3 | yes | 38, 44, 52 | −10.90 → −10.61 dB | 37.0 → 34.5 MHz |
| CST L4 | yes | 40, 44, 55 | −11.81 → −11.67 dB | 36.5 → 35.0 MHz |
| CST L5 (finest) | yes | 40, 44, 57 | −11.66 → −11.52 dB | 35.5 → 34.0 MHz |
| openEMS cand_001 | yes | 49, 35, 26 | −2.32 → −2.10 dB | n/a |
| openEMS cand_003 | yes | 48, 31, 27 | −4.72 → −4.70 dB | n/a |
| openEMS cand_004 | yes | 47, 36, 32 | −8.22 → −8.21 dB | n/a |
| openEMS cand_005 | yes | 48, 38, 42 | −12.97 → −12.92 dB | 38.7 → 31.9 MHz |

The prior-predictive 95 % intervals for cand_005 are 2.349–2.574 GHz for
resonance, 24–49 Ω for R_in and 0.3–22 Ω for X_in.

**Power check.** A narrow prior around the uncorrected model (εeff
0.98–1.02, edge resistance 0.95–1.05, feed reactance ±2 Ω, other parameters
±10 %) reaches **0 of 10** cases. Every fit ends at the prior's bounds, with
residuals about 10× the tolerance. This shows two things: without correction
the analytic model cannot represent CST or openEMS, and the coverage test can
fail. It is the step-2 evidence behind hypothesis H2 at the level of the
simulator only. H2 itself is about the trained model and is **not tested
yet**.

### What this means

- **The gap can be closed inside the prior.** The references sit near the
  middle of the prior's predictions (26th–57th percentile), not at its edges.
- **Curve shape transfers mostly.** S11 at f0, which was not fitted, is
  reproduced within 0.05–0.63 dB. Bandwidth is 1.5–2.5 MHz (4–7 %) narrow for
  CST and 6.9 MHz (18 %) narrow for openEMS cand_005. That suggests the
  model's total Q is somewhat high. Q_rad scale is the parameter that absorbs
  this, and its range was not calibrated on bandwidth.
- **The fit is underdetermined.** Six parameters are fitted from three numbers.
  Reachability is therefore a weak condition. Typicality and the held-out
  metrics are the more informative checks. The fitted values are not
  identified physical corrections. For example, cand_005's openEMS fit uses
  fringing scale 1.46 while its CST fits use about 1.1.
- **The prior is broad.** Only 0–0.75 % of prior draws match a reference
  within tolerance, jointly on all three metrics. That is intended: the
  in-context model has to infer the gap from the CST results in each run, and
  the prior only has to contain it.

## Build tolerances for the robust mode (`ToleranceSpec`, `sample_build`, `analytic_yield`)

- Independent, truncated-normal (±3σ) variations of εr, substrate height,
  over-etch per edge, probe position and loss tangent. Over-etch shrinks L and
  W by twice the etch and moves the radiating edge toward the probe.
- The defaults are illustrative and **not vendor data**: εr 2 %, height 2 %,
  etch 0.02 mm, probe 0.05 mm, tanδ 10 %.
- `analytic_yield` reports the share of sampled builds that meet S11 ≤
  threshold at 21 points across the band, with a Wilson 95 % interval.

**Sanity check against CST.** cand_005 used the gap fitted to CST L5, 500
builds and seed 0:

- **2.42–2.48 GHz band (the real spec):** yield is 0 % (Wilson 0–0.8 %), and
  the nominal design also fails. This agrees with CST, which labels every
  cand_005 mesh `band_not_covered`: its −10 dB band is only 35.5 MHz wide.
- **±10 MHz around the fitted dip (2.4395 GHz):** the nominal design passes,
  but yield is 26.6 % (Wilson 22.9–30.6 %). With the default tolerances,
  εr and etch spread move a 36 MHz-wide match off a 20 MHz target band. That
  is the case the robust mode exists for.

Both numbers come from the analytic model. Verifying a yield in CST costs
8–16 runs per design (proposal F5) and has **not been done**.

## Next (step 3)

Generate a small batch of synthetic design runs with gaps drawn from
`gap_prior_v1` and train a tiny in-context model. The aim is to show that it
infers the gap from a few results within a run, on held-out simulated gaps,
before any CST time is spent. Separately, a small approval-gated CST batch of
about 10–20 designs across substrates and frequencies is still needed to test
the prior on cases that were not used to set it.
