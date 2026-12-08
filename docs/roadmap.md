# Roadmap

Goal: a small antenna-design model, trained on Prompt2CST's own CST design
history (successes and failures), that meets antenna specifications in fewer
CST simulations than standard optimizers. Research report:
<https://claude.ai/artifact/538mLfPWiF5ooEvUA6BaDn> (private link; ask the owner).

## Done

- **Platform:** strict `DesignIR`, deterministic CST History List compiler,
  SHA-256 plan approval (`PlanService`), desktop app, offline test suite.
- **CST automation on CST 2026 Learning Edition:** per-user COM registration,
  ProgID resolution with diagnostics, preflight, strict ASCII/Touchstone
  parsing, solver-log reading (mesh cells, solver time, steady state).
- **First CST run of the frozen cand_005 patch** and an approval-gated
  **CST mesh-convergence study** (resonance converged at 2.4395 GHz; S11
  depth and reactance still drifting at the Learning Edition cell limit).
- **Research direction chosen** from about 45 verified papers.
- **Training-data layer v1:** record schema, reversible physics-normalized
  coordinates, `dataset-export` (6 simulations of 1 design so far).

## Next, in order

1. **Batch data generation** (`dataset-plan` / `dataset-run`): approved
   manifests of many probe-fed patch designs across specifications, at the
   fixed L4 mesh. Spec stored with every run. See
   [data-preparation.md](data-preparation.md).
2. **Pilot dataset:** about 500 CST runs; check failure rates and label quality.
3. **Baselines:** analytic design, random search, differential evolution,
   TuRBO, BO with a feasibility classifier, warm-started multi-task BO.
4. **Model v1:** small transformer (proposal, outcome and failure heads,
   5-seed ensemble), trained from scratch on the dataset.
5. **Closed-loop CST evaluation** on frozen held-out specifications, with
   success@10 as the primary metric.
6. **Ablations:** raw against normalized coordinates, with and without the failure head, and an LLM backbone (QLoRA).

## Not planned now

RAG, new planners, extra antenna families before the patch works, diffusion
generators, online RL, gain and efficiency targets.
