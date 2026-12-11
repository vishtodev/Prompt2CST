# Systematic literature search: step 1

**Status: database search and abstract screening are done. Full text has
been read for 5 of the 6 priority papers.** Six sources were searched, and
citations were snowballed from 11 seed papers. On 2026-12-11 these papers
were read in full from PDFs the project owner supplied:

- Wei et al. TAP 2023;
- Zhang et al. AEU 2026;
- Peng, Chen & Xue TAP 2025;
- Wang et al. TAP 2026;
- Jin et al. TMTT 2026.

Cells marked **[FT]** were verified from the full text; §7 summarizes what
each paper showed. Quan et al. 2026 was read on 2026-12-11 from its
**SSRN preprint** (abstract 5417011, marked "not peer reviewed"); those
cells are marked **[FT-pre]**. The published *EAAI* version may differ.
Every other judgement rests on the title and abstract. Semantic Scholar is still missing for 8 of 12 queries; OpenAlex
replaced it. Read §2 before relying on any conclusion.

## 1. Search record

All searches ran on **2026-12-08**. Records are limited to publication
years 2019–2026, except the known prior work in §3f.

| Source | Access | When (UTC) | Queries | Per query | Result |
| --- | --- | --- | --- | --- | --- |
| Semantic Scholar | Graph API, no key | 14:53–15:18 | 12 | top 40 | 4 of 12 succeeded (121 records). 8 failed with HTTP 429. A re-run of the 8 from 15:12 to 15:40 was refused on every attempt and then stopped. |
| arXiv | export API | 14:53–15:18 | 12 (phrase form, Table Q) | top 40 | 157 records |
| Crossref | REST API | 14:53–15:18 | 12 | top 40 | 480 records (relevance-ranked; total counts are meaningless) |
| OpenAlex | REST API (`search=`) | about 15:20 | 12 | top 40 | 462 records |
| IEEE Xplore | site search endpoint in the browser | 15:25–15:40 | 12 literal and 12 Boolean (Table Q) | top 50 | Literal: 41 records; Boolean: 473; 434 unique |
| Snowballing | OpenAlex `referenced_works` and `cites:` | about 15:22 | 11 seeds | all | 377 backward and 351 forward records |

**Screening funnel:**

- **First pass** (Semantic Scholar, arXiv, Crossref): 677 unique titles;
  246 after the keyword screen; 125 after the design-context screen.
- **Second pass** (OpenAlex and snowballing): 1,021 unique records; 88 new
  after the keyword screen and removing records already in the first pass.
- **IEEE Xplore:** 434 unique; 164 after the keyword screen.
- **Hand screening** of the 125, 88 and 164 records produced the
  **65 papers tabulated in §3a–3d** (62 rows; three rows pair a conference and a journal version or two closely related papers), plus 11 papers of known prior work (§3f).

**Raw logs** are in the session scratchpad, not in the repository:

- `search_log.json`: Semantic Scholar, arXiv and Crossref;
- `openalex.jsonl`;
- `snowball.jsonl`;
- `xplore_summary.json`: IEEE Xplore query totals. The full Xplore record
  list was kept only in the browser session; see §2;
- `authors.json` and the `screened*.json` files.

### Table Q: queries and hit counts

IEEE Xplore and arXiv combine the words of a plain query with AND. Plain
queries therefore return almost nothing there, so each query also has a
Boolean form, used on arXiv and Xplore. The other sources received the
plain text. OpenAlex received query 12 with "OR" removed.

| # | Query (plain text) | Boolean form (Xplore; arXiv adds `abs:`) | S2 total | arXiv | OpenAlex | Xplore literal | Xplore Boolean |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | antenna design reinforcement learning full-wave simulation | antenna AND "reinforcement learning" AND (design OR optimization) | 3,847 | 152 | 8,672 | 18 | 1,644 |
| 2 | antenna design language model simulation feedback fine-tuning | antenna AND ("large language model" OR LLM) | 1,130 | 41 | 3,104 | 0 | 325 |
| 3 | antenna optimization learned optimizer meta-learning simulations | antenna AND ("meta-learning" OR "learned optimizer" OR "learning to optimize") | 429 | 54 | 3,121 | 1 | 151 |
| 4 | antenna design large language model CST HFSS agent | antenna AND (CST OR HFSS) AND (LLM OR "language model" OR agent) | 429 | 2 | 22 | 0 | 15 |
| 5 | microstrip patch antenna reinforcement learning design agent | "patch antenna" AND ("reinforcement learning" OR agent) | 429 | 1 | 249 | 4 | 42 |
| 6 | antenna inverse design imitation learning simulation trajectories | antenna AND "inverse design" AND (imitation OR trajectory OR sequential) | 429 | 1 | 268 | 1 | 6 |
| 7 | antenna optimization transfer learning across design tasks surrogate | antenna AND "transfer learning" AND optimization | 911 | 4 | 2,307 | 0 | 98 |
| 8 | antenna design number of EM simulations budget machine learning comparison | antenna AND "full-wave" AND ("machine learning" OR "deep learning") AND (simulations OR "computational cost") | 1 | 4 | 1,599 | 0 | 401 |
| 9 | electromagnetic design LLM agent simulator feedback optimization | electromagnetic AND ("large language model" OR LLM) AND (simulation OR simulator) | 429 | 13 | 433 | 0 | 56 |
| 10 | antenna surrogate-assisted optimization deep learning sample efficiency | antenna AND surrogate AND "deep learning" AND optimization | 429 | 6 | 2,591 | 3 | 111 |
| 11 | LLM antenna synthesis benchmark | antenna AND ("large language model" OR LLM) AND benchmark | 429 | 5 | 768 | 4 | 87 |
| 12 | antenna design decision transformer OR offline reinforcement learning | antenna AND ("decision transformer" OR "offline reinforcement learning") | 429 | 1 | 1,055 | 10 | 10 |

In the S2 column, "429" means the query failed with HTTP 429 (rate
limited). The other figures are the totals Semantic Scholar reported.
The arXiv Boolean form for query 8 used "full-wave" without the
"(simulations OR computational cost)" clause.

**Snowball seeds**, with backward and forward record counts (OpenAlex):

| Seed | Backward | Forward |
| --- | ---: | ---: |
| Wei et al. TAP 2023 | 39 | 55 |
| Wei et al. TAP 2022/23 | 55 | 75 |
| Chen et al. TAP 2025 | 53 | 12 |
| Chen et al. TAP 2026 | 49 | 0 |
| Guven et al. SMACD 2026 | 9 | 2 |
| Gupta & Khankhoje JMMCT 2025 | 44 | 10 |
| LADS (arXiv 2504.18271) | 15 | 3 |
| SkillPCF (arXiv 2605.29421) | 63 | 3 |
| Lizarraga & Herrera (arXiv 2011.12131) | 7 | 0 |
| Wu et al. TAP 2024 | 63 | 175 |
| Dou et al. AWPL 2025 | 24 | 16 |

## 2. Limitations

1. **Full text was read for 5 papers only:** Wei 2023, Zhang 2026, Peng
   2025, Wang 2026 and Jin 2026. Those cells are marked [FT]. Every other
   Y/N/Partial rests on the abstract.
   - Quan et al. 2026 was read only as its SSRN preprint; the published
     version was not available (its ScienceDirect page showed a CAPTCHA).
   - The pixel-PPO papers have not been read.
2. **Semantic Scholar** is missing for queries 3–6 and 9–12. It refused
   every request without an API key. OpenAlex was used as the substitute
   index for those queries, and its corpus overlaps heavily with Semantic
   Scholar's, but the two are not identical.
3. **Not searched:** Scopus, Web of Science and Google Scholar (no access).
4. **Only the top 40–50 per query.** Xplore query 1 has 1,644 hits, and
   OpenAlex query 1 has 8,672, so lower-ranked relevant papers can be
   missed.
5. **Keyword pre-screening:** regular expressions narrowed the records
   before hand screening. There was one screener and no second reviewer.
6. **Some abstracts are missing:**
   - Quan et al. 2026, Zhang et al. 2026 and Chen et al. (AWPL 2026) have
     no abstract in any API;
   - the Xplore search abstracts are truncated to about 300 characters;
   - full abstracts were obtained through OpenAlex for 9 key IEEE papers.
7. **Lost first-run log.** The second search run overwrote it on
   completion, before it could be recovered. Its data was weaker, and all
   its queries were repeated.
8. **Xplore record list not on disk.** The full list stayed in the
   browser. Totals and the screened records are recorded.
9. **Unchecked metadata.** Authors and years come from Crossref, arXiv,
   OpenAlex or Xplore, and were not checked against publisher PDFs.
10. **Recall check.** The first pass missed known papers. After
    snowballing and Xplore, RFBench and SAFTAC were found, but these known
    papers were still not retrieved by any database query:
    APF, SHA-PF, SLIC, TL-GRPO, OptFormer, MetaBO, FSBO, KBNN and
    space mapping.

    Most of them are LLM or Bayesian-optimization methods outside antenna
    vocabulary. §3f lists them separately as known prior work.

## 3. Screened papers and the four properties

**Columns:**

- **FW:** full-wave (EM solver) feedback in the design loop.
- **MS:** acts over, or learns from, multi-step simulate → revise
  trajectories.
- **HO:** generalization to specifications or tasks not used in training.
- **CO:** comparison against classical optimizers (EA, DE, PSO, GA, BO and
  similar).

**Values:**

- **Y:** stated in the abstract.
- **N:** the abstract indicates otherwise.
- **Partial:** qualified in the cell.
- **NV:** NOT VERIFIED; the abstract is silent or missing, so the full text
  is needed.

**Source tags:**

- **S2:** Semantic Scholar
- **AX:** arXiv
- **CR:** Crossref
- **OA:** OpenAlex
- **XP:** IEEE Xplore
- **SB:** snowballing

### 3a. Antenna design with RL or learned sequential policies

| Paper | Link | FW | MS | HO | CO | Source / note |
| --- | --- | --- | --- | --- | --- | --- |
| Y. Quan, Y. Tian, Z. Sun, Y. Zhang, "Automated antenna design via prior-guided goal-conditioned twin delayed deep deterministic policy gradient," *Eng. Appl. Artif. Intell.* 176, 2026 | [10.1016/j.engappai.2026.114713](https://doi.org/10.1016/j.engappai.2026.114713); read as SSRN preprint 5417011 | **N in the loop [FT-pre]:** 500 offline HFSS grid samples, about 50 k SVR-interpolated synthetic samples, and an XGBoost surrogate as the RL environment; HFSS checks only 4 final designs | **Y [FT-pre]** (goal-conditioned TD3; 5,000 episodes × 100 steps on the surrogate; target changed every 50 episodes) | **Partial [FT-pre]:** one policy for any target; 500 random test targets scored **on the surrogate**; whether they were held out is not stated; 4 targets verified in HFSS (error 3–11 %) | **N [FT-pre]:** compared only with an XGBoost inverse model and TD3 ablations; no GA, PSO or BO; one run | SB. Conical helix, 4 parameters. Prior = an XGBoost inverse model's starting design. **Closest paper to our idea; see §7.** |
| Z. Wei, Z. Zhou, P. Wang, J. Ren, Y. Yin, G. F. Pedersen, M. Shen, "Automated Antenna Design via Domain Knowledge-Informed RL and IL," IEEE TAP 71(7), 2023 | [10.1109/TAP.2023.3266051](https://doi.org/10.1109/TAP.2023.3266051) | **Y [FT]** (PyTorch–CST loop) | **Y [FT]** (500 CST state→action pairs for IL, then DDPG) | **Partial [FT]:** trained around 2.4 GHz; deployed at 3.5 and 6.0 GHz and at two bandwidths; scaling-law initialization; 4 targets, one run each | **N [FT]:** DDPG only (2–4 steps against 8–11 steps) | S2, CR, XP. See §4. |
| Z. Wei et al. (same 7 authors), "Fully Automated Design Method Based on RL and Surrogate Modeling for Antenna Array Decoupling," IEEE TAP, 2023 | [10.1109/TAP.2022.3221613](https://doi.org/10.1109/TAP.2022.3221613) | Y (agent drives EM software such as CST; DNN surrogate added later) | Y | NV (1×2 and 1×4 at 3.5 GHz) | NV | S2, XP |
| B. Zhang, Q. Chen, Y. Yin, H. Zhao, Q. Wang, P. Liu, X. Yin, S. Li, "Soft-constrained RL for antenna optimization with feasibility prescreening," *AEU Int. J. Electron. Commun.* 207, 2026 | [10.1016/j.aeue.2026.156235](https://doi.org/10.1016/j.aeue.2026.156235) | **Y [FT]** (full-wave on every feasible action; solver not named) | **Y [FT]** (online PPO; 80 × 40 and 60 × 40 steps) | **N [FT]** (one agent per antenna, trained from scratch) | **Y [FT]:** GA, PSO, DE and PPO; populations match steps per episode, same maximum iterations; one run per method | SB. Prescreening is a hand-written geometric rule check before simulation, not a learned failure model. |
| F. Peng, X. Chen, "An Antenna Optimization Framework Based on Deep RL," IEEE TAP, 2024 | [10.1109/TAP.2024.3443411](https://doi.org/10.1109/TAP.2024.3443411) | Y ("fewer simulation iterations") | Y (DE, then a decision-tree reward, then a DQN) | NV | Y (DE is part of the pipeline; better results with fewer simulations claimed) | XP |
| F. Peng, X. Chen, J. Xue, "AI-Assisted Antenna Optimization: Integrating Evolutionary and Inverse Cascade Neural Networks With DE," IEEE TAP, 2025 | [10.1109/tap.2025.3553761](https://doi.org/10.1109/tap.2025.3553761) | **Y [FT]** (2,000 full-wave calls) | **Partial [FT]:** ENN learns 674 old → better pairs from DE *within the same run* | **N [FT]** (one antenna and one requirement; the inverse network is trained in-run) | **Y [FT]:** GA and PSO at equal 2,000 full-wave calls; median of 6 runs | SB. Online learning from the run's own optimizer history; nothing transfers between tasks. |
| Y. Su, Y. Yin, S. Li, H. Zhao, X. Yin, "Bandwidth Improvement for Patch Antenna via Knowledge-Based Deep RL," IEEE AWPL, 2024 | [10.1109/LAWP.2024.3432182](https://doi.org/10.1109/LAWP.2024.3432182) | NV | Y | N (one 25 × 25 mm patch) | **Y** ("local, global and numerical optimization algorithms") | XP, SB |
| S. Wang, Q. Zhang, R. Pan, Y. Li, C. Wu, W. Che, Q. Xue, K. Kang, Y. Li, "Generalized Multi-Granularity Design of mmWave and THz On-Chip Antennas Based on Enhanced RL," IEEE TAP, 2026 | [10.1109/TAP.2026.3661765](https://doi.org/10.1109/TAP.2026.3661765) | **Y [FT]** (commercial EM solver; 4–7 min per run) | **Y [FT]** (SAC-derived; 20 + 450 and 486 episodes) | **N [FT]:** "generalizability" means the framework was re-run from scratch on two antennas; no policy reuse | **N [FT]:** compared only with SAC, DDPG and TD3 (printed antenna, HalfCheetah) | XP, SB. Sensitive regions picked by hand. |
| H. Chen, S. Li, Z. Wu, L. Wang et al., "Multihead Discrete Action Calibration PPO for Pixel Antennas," IEEE TAP, 2025 | [10.1109/TAP.2024.3521222](https://doi.org/10.1109/TAP.2024.3521222) | Partial | Y | NV | NV | S2, XP |
| H. Chen, Z.-M. Wu, Y. Wang, X.-C. Li et al., "Hybrid-Action-Space RL Optimization Algorithm for Pixel Antennas," IEEE TAP, 2026 | [10.1109/TAP.2026.3729879](https://doi.org/10.1109/TAP.2026.3729879) | NV | Y ("learning optimization policies") | NV | Y ("classical methods") | S2, XP |
| H. Chen, K. Huang, Z. Wu, Y. Wang, L. Wang, Y. Zhang, X.-C. Li, Q. H. Liu, "An Adaptive Gaussian Field RL Method for Antenna Optimization With High DoF," IEEE AWPL, 2026 | [10.1109/LAWP.2026.3760088](https://doi.org/10.1109/LAWP.2026.3760088) | NV | Y (PPO) | NV | NV | XP. Abstract truncated. |
| H. Chen, Z. Wu, S. Li, X. Li, Q. Liu, "PPO RL Assisted Patch Antenna Design," APCAP, 2024; H. Chen, Y. Wang, Z.-M. Wu, X.-C. Li, Q. H. Liu, "Multi-Objective Antenna Topology Optimization Based on PPO," APCAP, 2026 | [10.1109/APCAP62011.2024.10881019](https://doi.org/10.1109/APCAP62011.2024.10881019), [10.1109/APCAP70872.2026.11740264](https://doi.org/10.1109/APCAP70872.2026.11740264) | NV | Y | NV | NV | XP |
| J. Dou, H. Gong, H. Chen, Y. Chen, T. Shen, J. Song, "An RL-Based Image Mapping-Topology Optimization for Antenna Design," IEEE AWPL, 2025 | [10.1109/LAWP.2025.3546348](https://doi.org/10.1109/LAWP.2025.3546348) | Y | Y | NV | NV | S2, XP |
| J. Dou, H. Gong, S. Wei, H. Chen, Y. Chen, T. Shen, J. Song, "CNN Aided RL for Accelerated Optimization of Antenna Topology," ACES J., 2025 | [10.13052/2025.aces.j.400105](https://doi.org/10.13052/2025.aces.j.400105) | Partial (CNN surrogate replaces EM) | Y | N (one patch) | Partial ("other optimization methods") | OA, SB |
| J. Dou, C. Zhao, J. Song, T. Shen, "An RL-driven automated antenna topology optimization method by using enhanced hybrid MLP," IJMWT, 2025 | [10.1017/s1759078725102559](https://doi.org/10.1017/s1759078725102559) | Partial (MLP replaces EM) | Y | N (2.45 GHz patch) | NV | SB |
| J. Dou, D. Li, S. Wei, T. Shen et al., "Multiobjective Antenna Optimization Based on Surrogate Model-Assisted Deep RL," IEEE AWPL, 2026 | [10.1109/LAWP.2026.3653465](https://doi.org/10.1109/LAWP.2026.3653465) | Partial | Y (DQN) | N | NV | CR, S2, XP |
| H. Huang, X.-S. Yang, X.-W. Jiang, B.-Z. Wang, "Hybrid Self-Supervised Learning and RL for Efficient Transmitarray Antenna Optimization," IEEE AWPL, 2026 | [10.1109/LAWP.2025.3631891](https://doi.org/10.1109/LAWP.2025.3631891) | Partial (fewer EM samples) | Y | NV | NV | XP |
| B. Zhang, Y. Su, S. Li, X. Yin, H. Zhao, "A Three-Stage Evolutionary-Reinforced Framework for Antenna Optimization," APMC, 2025 | [10.1109/APMC65046.2025.11378353](https://doi.org/10.1109/APMC65046.2025.11378353) | NV | Y (GA and DE, then PPO) | NV | Y (GA and DE are stages) | XP, SB |
| S. Cao, Y. Shao, Z. Ye, J. Zhang, "Antenna Bandwidth Enhancement Integrating Swarm Intelligence and RL," APCAP, 2026 | [10.1109/APCAP70872.2026.11740341](https://doi.org/10.1109/APCAP70872.2026.11740341) | NV | Y (TD3) | NV | Partial (crayfish optimization stage) | XP |
| K. Kurskiy, X. Yang, G. Cheng, Y. Huang, "DRA Gain Enhancement via Deep RL-Controlled Surface Deformation," IEEE TAP, 2025 (EuCAP 2024 precursor) | [10.1109/TAP.2025.3597715](https://doi.org/10.1109/TAP.2025.3597715), [10.23919/EuCAP60739.2024.10500937](https://doi.org/10.23919/EuCAP60739.2024.10500937) | NV | Y | N | NV | XP |
| M. Challal, A. Mekircha, M. D. Bendref, "Antenna Topology Optimization using Image Mapping and Soft Actor–Critic RL," CISTEM, 2026 | [10.1109/CISTEM68888.2026.11807799](https://doi.org/10.1109/CISTEM68888.2026.11807799) | NV | Y | NV | NV | XP |
| Q. Wang, Z. Pang, D. Gao, P. Liu, X. Zhang, X. Pang, X. Yin, "Bandwidth Enhancement of Pixelated Patch Antennas Based on Localized RL," ISAPE, 2024 | [10.1109/ISAPE62431.2024.10840429](https://doi.org/10.1109/ISAPE62431.2024.10840429) | NV | Y (DDQN) | NV | NV | XP |
| M. Salmani Arani, R. Shahidi, L. Zhang: "Hybrid Quantum-Classical RL in Patch Antenna Design," APWC, 2024; "RL for Dual-Band Reconfigurable Antenna Optimization," AP-S, 2025 | [10.1109/apwc61918.2024.10701917](https://doi.org/10.1109/apwc61918.2024.10701917), [10.1109/AP-S/CNC-USNC-URSI55537.2025.11266694](https://doi.org/10.1109/AP-S/CNC-USNC-URSI55537.2025.11266694) | Partial (surrogate environment) | Y | N | NV | S2, XP |
| J. J. Blessy, M. D. Nareshkumar, M. Sivarathinabala, K. Sumithra et al., "Reinforcement based Optimization Method for Predicting Antenna Parameters," ICIMA, 2025 | [10.1109/ICIMA64861.2025.11073929](https://doi.org/10.1109/ICIMA64861.2025.11073929) | NV | Y | NV | NV | S2, XP |
| E. Lizarraga, W. Herrera, "A Reusable Framework Based on RL to Design Antennas for Curved Surfaces," arXiv, 2020 | [arXiv:2011.12131](https://arxiv.org/abs/2011.12131) | NV | Y | NV | NV | AX |
| I. Guven, M. Parlak, D. Lederer, "World Model-Based RL for Sample-Efficient Wideband Pixelated Passive RF Circuit Synthesis," SMACD, 2026 | [10.1109/SMACD70206.2026.11647844](https://doi.org/10.1109/SMACD70206.2026.11647844) | Y | Y (online model-based RL) | NV | Y (discrete BO and an evolutionary optimizer) | S2. RF circuit, not antenna. |

### 3b. Surrogate, transfer and multi-task learning (no sequential policy)

| Paper | Link | FW | MS | HO | CO | Source / note |
| --- | --- | --- | --- | --- | --- | --- |
| Z. Jin, J. Jia, P. Wang, Z. Li, G. F. Pedersen, M. Shen, T. Hong, W. Jiang, "From Fixed to Arbitrary Frequency: A Scalable LLM-Enhanced Framework for EM Device Design," IEEE TMTT, 2026 | [10.1109/TMTT.2026.3728789](https://doi.org/10.1109/TMTT.2026.3728789) | **Partial [FT]** (726 and 432 offline CST samples; CST checks the final design) | **N [FT]** (one-shot inverse model) | **Y [FT]:** trained on 2–4 GHz data, then designed at 10 GHz by geometric scaling; the LLM (LoRA-tuned LLaMA-3 8B) only parses requirements | **N [FT]** (compared only with a rule-based parser and raw-vector inputs) | XP. Filter and FSS. **Shows that material dispersion (frequency-dependent εr) breaks the scaling; a patch S11 scaling check passed.** |
| L. Sang, K. Gao, W. Shi, L. Li, H. Tu, W. Huang, S. S. Gao, "EM-Informed Multimodal Neural Networks for AI Design Agent of Planar Antennas," IEEE TAP, 2026 | [10.1109/tap.2026.3709412](https://doi.org/10.1109/tap.2026.3709412) | Partial | N (one-shot GAN generation) | Partial (target achievement 100 %, 100 % and 96 % across three scenarios) | NV | SB. "Agent" here means a predictor plus a generator. |
| A. Gupta, U. K. Khankhoje, "Transfer Learning Based Rapid Design of Frequency and Dielectric Agile Antennas," IEEE JMMCT, 2025 | [10.1109/jmmct.2024.3509773](https://doi.org/10.1109/jmmct.2024.3509773) | Partial | N | Partial (new dielectric and frequency) | NV | S2, XP |
| Z. Liu, A. Li, J. Wang, C. Zhang, F. Liu, "Antenna Design Method Based on Three-Stage Fine-Tuning Transfer Learning," ICMMT, 2025 | [10.1109/ICMMT65948.2025.11188532](https://doi.org/10.1109/ICMMT65948.2025.11188532) | NV | N | Partial (simple → complex designs) | NV | XP |
| L. Ji, Y. Chen, Z. Ren, H. Zeng, "Transfer Learning for RCS Reduction of Antenna Arrays Across Arbitrary Frequency Bands," IEEE TAP, 2025 | [10.1109/TAP.2025.3579149](https://doi.org/10.1109/TAP.2025.3579149) | NV | N | Partial (across bands) | NV | XP |
| Q. Wu, W. Chen, C. Yu, H. Wang et al., "ML-Assisted Optimization for Antenna Geometry Design," IEEE TAP, 2024 | [10.1109/TAP.2023.3346493](https://doi.org/10.1109/TAP.2023.3346493) | Y | N | N | Y (EA) | S2 |
| W. Chen, Q. Wu, B. Han, C. Yu et al., "Incremental Variable-Fidelity ML-Assisted Hybrid Optimization…," IEEE TAP, 2024 | [10.1109/TAP.2024.3481663](https://doi.org/10.1109/TAP.2024.3481663) | Y | N | N | NV | S2 |
| J. Xiang, Q. Wu, W. Gong, H. Wang et al., "Multi-Task ML-Assisted Optimization for Dual-Band SIW Antenna Design," APCAP, 2026 | [10.1109/APCAP70872.2026.11740460](https://doi.org/10.1109/APCAP70872.2026.11740460) | Y | N | N (tasks are objectives) | NV | S2 |
| P. Singh, R. S. Hegde, "Scalable Deep Bayesian Optimization for Antenna Design With High DoF," IEEE AWPL, 2025 | [10.1109/LAWP.2025.3598331](https://doi.org/10.1109/LAWP.2025.3598331) | NV | N (BO) | N | Y (versus GP-based BO) | XP, OA. Candidate baseline. |
| S. Koziel, A. Pietrenko-Dabrowska, S. Szczepanski, "Multi-objective AI-based parameter tuning of antennas using variable-fidelity ML," *Sci. Rep.*, 2025 | [10.1038/s41598-025-05657-y](https://doi.org/10.1038/s41598-025-05657-y) | Y | N | N | NV | S2 |
| Z. Li, B. Wu, R. Wang, H. Li et al., "Surrogate-Assisted Evolutionary Multi-Objective Antenna Design," *Electronics*, 2025 | [10.3390/electronics14193862](https://doi.org/10.3390/electronics14193862) | NV | N | NV | NV | CR |
| E. M. Miftah, M. Z. A. B. A. Aziz, "Closed-Loop Framework for Antenna Design Using a Hybrid ANN-GA Model Integrated with CST Studio," IEEE RFM, 2025 | [10.1109/RFM67034.2025.11284345](https://doi.org/10.1109/RFM67034.2025.11284345) | Y (CST) | Partial | NV | Partial (versus exhaustive search) | S2 |
| Y.-M. Yun, S.-W. Shin, J. Chung, K.-S. Choi, "Multi-Solution Inverse Design of Pixelated Patch Antennas Using an Autoregressive Transformer," arXiv, 2026 | [arXiv:2610.39300](https://arxiv.org/abs/2610.39300) | NV | N | NV | NV | AX, SB |
| C. Ge, Q. Chen, "LLM-Inspired Transformer Framework for Antenna Design," ISAP, 2025 | [10.23919/ISAP63122.2025.11362245](https://doi.org/10.23919/ISAP63122.2025.11362245) | Partial (dataset validated by full-wave) | N (pattern → parameters translation) | NV | NV | CR, XP. Two-element Yagi. |
| A. Agusriandi, E. Setijadi, A. Affandi, "Dataset of Rectangular Microstrip Antenna Design Parameters and Performance Metrics for ML-Based Prediction and Optimization," Figshare, 2026 | [10.6084/m9.figshare.31130032](https://doi.org/10.6084/m9.figshare.31130032) | Y (full-wave generated) | N (static samples) | n/a | n/a | OA. **A public microstrip-patch dataset; check it before generating our own.** |

### 3c. LLM and agent approaches in antenna and EM design

| Paper | Link | FW | MS | HO | CO | Source / note |
| --- | --- | --- | --- | --- | --- | --- |
| L. Cui, X. Wang, S. Cui, G. Kang, J. Liu, J. Zhu, "The LLM-Assisted Antenna Agent: … from intent to a simulation-validated design," IEEE AP Magazine, 2026 | [10.1109/MAP.2026.3721819](https://doi.org/10.1109/MAP.2026.3721819) | Y (EM engines through tools; Cadence Sigrity) | Y (agent, not trained) | Partial (re-bands an extracted design from 2.4 to 5 GHz; names "generalization" as an open challenge) | NV | XP. Industry article. |
| T. Wu, K. Fu, Q. Hua, X. Liu et al., "LLM-Based Intelligent Antenna Design System (LADS)," arXiv 2025 and EuCAP 2026 | [arXiv:2504.18271](https://arxiv.org/abs/2504.18271) | Y | Partial | NV | NV | AX, CR, XP |
| L. Wang, Y. Kuang, Y. Deng, Y. Kong et al., "An LLM-Embedded Evolutionary Framework for Wideband Pixelized Patch Antenna Design," iWAT, 2026 | [10.1109/iwat66946.2026.11501907](https://doi.org/10.1109/iwat66946.2026.11501907) | NV | Y (LLM inside GA) | NV | **Y** (versus baseline GA) | CR, XP |
| P. Wang, "LLM Driven Framework for Antenna Design," IEEE IWS, 2026 | [10.1109/iws69027.2026.11674625](https://doi.org/10.1109/iws69027.2026.11674625) | Partial (simulation checks the LLM-designed patch) | NV | N | NV | CR, XP |
| L. Fang, L. Pang, J. Li, Y. Zhang, S. Qiu, Z. Wei, "A Feedback-Enhanced Multi-Modal LLM Framework for Antenna 3D Parametric Modeling," ISEMC, 2026 | [10.1109/ISEMC70545.2026.11588672](https://doi.org/10.1109/ISEMC70545.2026.11588672) | NV | Partial (feedback loop for CAD modelling) | NV | NV | XP, SB |
| Z. Chen, Y. Wang, Y. Wu, H. C. Chen, "LLM-Driven Inverse Design of Antenna from Documents," IEEE IWS, 2026 | [10.1109/IWS69027.2026.11674690](https://doi.org/10.1109/IWS69027.2026.11674690) | NV | NV | NV | NV | XP |
| D. Xi, P. Li, Z.-H. Tan, Z.-G. Liu, G. F. Pedersen, M. Shen, "Hallucination Mitigation for Modelling EM Structures With LLMs Using Function Tool-Calling," IEEE JSTEAP, 2026 | [10.1109/JSTEAP.2026.3731537](https://doi.org/10.1109/JSTEAP.2026.3731537) | Y (CST VBA API) | NV | NV | NV | XP. Relevant to the Prompt2CST platform: tool calls instead of raw VBA. |
| M. Farashahi, B.-C. Seet, X. J. Li, "Generative AI-Powered Platform for Antenna Design," APCAP, 2025 | [10.1109/APCAP65837.2025.11210536](https://doi.org/10.1109/APCAP65837.2025.11210536) | Y (HFSS) | NV | NV | NV | S2, XP |
| M. Heinrichs, O. Moschner, S. Tewes, V. Wienstroer et al., "From Prompt to Prototype: Towards a Frontier LLM Driven RF Engineering Workflow," arXiv, 2026 | [arXiv:2608.31006](https://arxiv.org/abs/2608.31006) | Y (CST) | Y (not trained) | N | NV | AX, OA |
| D. Mair, D. Baumgarten, "Antenna Design at a Turning Point," arXiv, 2026 | [arXiv:2611.37276](https://arxiv.org/abs/2611.37276) | Y | Y (not trained) | NV | NV | AX. Position paper. |
| C. Liu, J. Long, J. Zhou, P. Jin et al., "D-Band Broadband Quadrature U2B Power Divider Network With LLM-Based Adaptive Optimization," IEEE TMTT, 2026 | [10.1109/TMTT.2026.3688016](https://doi.org/10.1109/TMTT.2026.3688016) | NV | Y (LLM multi-agent with a memory centre) | NV | NV | XP. Microwave device. |
| H. Molnar, T. Mandic, V. Ceperic, "Autonomous EM Simulation and Modeling of QFN Packages Using LLM Agents," IEEE Access, 2025 | [10.1109/ACCESS.2025.3605803](https://doi.org/10.1109/ACCESS.2025.3605803) | Y (HFSS) | Partial | NV | NV | XP. Packaging. |
| T. Liang, A. Nagulu, "TACS-RF," arXiv, 2026 | [arXiv:2610.31882](https://arxiv.org/abs/2610.31882) | Y | Y (not trained) | N | NV | AX |
| C. Sestito, P. Kontou, P. Verma, A. Dixit et al., "A flexible language model-assisted EDA framework," arXiv, 2026 | [arXiv:2601.14098](https://arxiv.org/abs/2601.14098) | Partial | NV | NV | NV | AX |
| H. Zhang, L. Kang, S. D. Campbell, D. H. Werner, "Chat to chip," Nanophotonics, 2025 | [10.1515/nanoph-2025-0343](https://doi.org/10.1515/nanoph-2025-0343) | N | N | NV | NV | S2, AX |
| K. A. Ibrahim, P. C.-K. Luk, Z. Luo, S. Y. Ng, L. Harrison, "Benchmarking the Engineering Reliability of LLM-Based Design for Resonant WPT Systems," IEEE TIE, 2026 | [10.1109/TIE.2026.3695234](https://doi.org/10.1109/TIE.2026.3695234) | NV | NV | NV | NV | XP. Compares general and fine-tuned LLM agents; not antenna. |

### 3d. Adjacent domains: closest method analogues

| Paper | Link | FW | MS | HO | CO | Source / note |
| --- | --- | --- | --- | --- | --- | --- |
| S. Chen, T. Shu, S. Ren, "Learning Design Skills as Memory Policies for Agentic Photonic Inverse Design (SkillPCF)," arXiv 2026; also *Knowledge-Based Systems* 2026 ([10.1016/j.knosys.2026.116726](https://doi.org/10.1016/j.knosys.2026.116726), title match only; same paper NV) | [arXiv:2605.29421](https://arxiv.org/abs/2605.29421) | Y | **Y** (479 expert interaction traces) | Partial | Y (simulation budgets) | AX, OA |
| L. Wen, F. Wu, Y. Lin, C. Yuan, R. Li, Z. Zhang, "When Every Simulation Counts: Value-Based RL for Accelerated Photonics Inverse Design," arXiv, 2026 | [arXiv:2607.23469](https://arxiv.org/abs/2607.23469) | Y | Y (DQN variants reuse transitions) | N | N (DQN variants only, 83-call budget) | OA. Shows that budget-matched evaluation is the expected norm. The third author's name was returned in Chinese characters; transliteration NV. |
| Z. Wang, Y. Ou, "Learning Human Strategies for Tuning Cavity Filters with Continuous RL," *Appl. Sci.*, 2022 | [10.3390/app12052409](https://doi.org/10.3390/app12052409) | Partial (simulation) | Y | Partial ("transfer of learning skills to new situations, to a certain extent") | NV | OA |
| R. C. Lupoiu, Y. Shao, T. Dai, C. Mao, K. Edée, J. A. Fan, "A multi-agentic framework for real-time, autonomous freeform metasurface design (MetaChat)," *Sci. Adv.*, 2025 | [10.1126/sciadv.adx8006](https://doi.org/10.1126/sciadv.adx8006) | Partial (conditioned surrogate Maxwell solver) | Y | Partial (multi-objective, multi-wavelength goals) | Partial ("orders of magnitude faster than conventional methods") | OA |
| F. Chong, Y. Wu, S. Li, A. Forbes et al., "VortexChat," arXiv, 2026 | [arXiv:2608.20688](https://arxiv.org/abs/2608.20688) | Y | Y | NV | NV | AX |

### 3e. Reviews to mine for references (not tabulated)

- *Applications of ML and DL in Antenna Design, Optimization, and Selection:
  A Review*, IEEE Access 2023:
  [10.1109/ACCESS.2023.3317371](https://doi.org/10.1109/ACCESS.2023.3317371).
- *A State-of-the-Art Survey on Advanced Electromagnetic Design: A
  Machine-Learning Perspective*, IEEE OJAP 2024:
  [10.1109/ojap.2024.3412609](https://doi.org/10.1109/ojap.2024.3412609).
- *A comprehensive review of AI and ML techniques in antenna design
  optimization and measurement*, 2025:
  [10.1007/s44291-025-00084-9](https://doi.org/10.1007/s44291-025-00084-9).
- *Graphic Antenna* review, IEEE JSTEAP 2026:
  [10.1109/jsteap.2026.3708095](https://doi.org/10.1109/jsteap.2026.3708095).

### 3f. Known prior work missed by the database queries

These were verified earlier in the project. Metadata was re-checked on
2026-12-08 through the arXiv API, or through Crossref for the IEEE papers.
The four properties were assessed in the earlier research report, not
re-screened here.

| Paper | Link | Relevance |
| --- | --- | --- |
| Y. Li, H. Wang, B. Xue, M. Zhang, Y. Jin, "Solver-Independent Automated Problem Formulation via LLMs for High-Cost Simulation-Driven Design (APF)," 2025 | [arXiv:2512.18682](https://arxiv.org/abs/2512.18682) | LLM fine-tuned with simulation feedback, including an antenna case |
| Y. Li, H. Wang, B. Xue, M. Zhang, "Search Hardness-Aware LLM-Based Problem Formulation for Expensive Simulation-Driven Design (SHA-PF)," 2026 | [arXiv:2607.21220](https://arxiv.org/abs/2607.21220) | Follow-up to APF |
| Y. Xu, Z. Gao, C.-Y. Ko, Z.-W. Hong, W. Lu et al., "SLIC: Reinforcement Fine-Tuning Small LMs for Multi-Turn Analog Circuit Optimization," 2026 | [arXiv:2611.13452](https://arxiv.org/abs/2611.13452) | Multi-turn simulator-feedback RL for small LMs; circuits |
| J. Huang, Y. Sun, Z. Zhang, N. Wei, Y. Liu et al., "SAFTAC," 2026 | [arXiv:2611.08543](https://arxiv.org/abs/2611.08543) | Simulation-augmented fine-tuning; circuits |
| P. Li, L. Li, H. Sun, W. Mai, Y. Chen et al., "TL-GRPO: Turn-Level RL for Reasoning-Guided Iterative Optimization," 2026 | [arXiv:2601.16480](https://arxiv.org/abs/2601.16480) | Turn-level RL for iterative optimization |
| J. Cui, B. Yan, "RFBench," 2026 | [arXiv:2611.23410](https://arxiv.org/abs/2611.23410) | Simulator-grounded RF layout benchmark (also found by OpenAlex) |
| Y. Chen, X. Song, C. Lee, Z. Wang, Q. Zhang et al., "Towards Learning Universal Hyperparameter Optimizers with Transformers (OptFormer)," 2022 | [arXiv:2205.13320](https://arxiv.org/abs/2205.13320) | Transformer trained on optimization trajectories; the methodological precedent |
| M. Volpp, L. P. Fröhlich, K. Fischer, A. Doerr, S. Falkner et al., "Meta-Learning Acquisition Functions for Transfer Learning in BO (MetaBO)," 2019 | [arXiv:1904.02642](https://arxiv.org/abs/1904.02642) | Meta-learned BO baseline |
| M. Wistuba, J. Grabocka, "Few-Shot BO with Deep Kernel Surrogates (FSBO)," 2021 | [arXiv:2101.07667](https://arxiv.org/abs/2101.07667) | Warm-started BO baseline |
| F. Wang, Q.-J. Zhang, "Knowledge-based neural models for microwave design (KBNN)," IEEE TMTT, 1997 | [10.1109/22.643839](https://doi.org/10.1109/22.643839) | Physics-knowledge-in-network precedent |
| J. W. Bandler, R. M. Biernacki, S. H. Chen, P. A. Grobelny et al., "Space mapping technique for electromagnetic optimization," IEEE TMTT, 1994 | [10.1109/22.339794](https://doi.org/10.1109/22.339794) | Coarse- and fine-model precedent |

### 3g. Redesign for a new specification by dimension scaling (found in Jin et al.'s references, 2026-12-11)

No database query found these papers. They solve the same practical
problem as our model: take a reference design and re-target it to a new
frequency with few EM simulations. They are therefore **essential
baselines**. Metadata was checked through Crossref.

| Paper | Link | Relevance |
| --- | --- | --- |
| S. Koziel, A. Bekasiewicz, L. Leifsson, "Rapid EM-Driven Antenna Dimension Scaling Through Inverse Modeling," IEEE AWPL 15, 2016 | [10.1109/lawp.2015.2470128](https://doi.org/10.1109/lawp.2015.2470128) | Inverse surrogate from a few reference designs maps operating frequency → geometry |
| A. Pietrenko-Dabrowska, S. Koziel, "Fast Redesign of Multiband Antennas by Means of Orthogonal-Direction Geometry Scaling and Local Parameter Tuning," IEEE TAP 72(7), 2024 | [10.1109/tap.2024.3369395](https://doi.org/10.1109/tap.2024.3369395) | Re-targets resonances with scaling and local tuning; a cost-efficient redesign baseline |
| A. Liu, Y. Wu, M. Leng, Y. Zeng, M. Yu, "Adaptive Homotopy-Based Inverse Model for the Geometry Scaling of Microwave Filters," IEEE TMTT 72(1), 2024 | [10.1109/tmtt.2023.3309391](https://doi.org/10.1109/tmtt.2023.3309391) | An ANN inverse model trained around a golden design for new centre frequencies and bandwidths |

## 4. Wei et al., IEEE TAP 2023

| Field | Value | Source |
| --- | --- | --- |
| Title | Automated Antenna Design via Domain Knowledge-Informed Reinforcement Learning and Imitation Learning | Crossref, Xplore |
| Authors | Zhaohui Wei, Zhao Zhou, Peng Wang, Jian Ren, Yingzeng Yin, Gert Frølund Pedersen, Ming Shen | Crossref, Xplore |
| Venue | IEEE Transactions on Antennas and Propagation, vol. 71, no. 7, pp. 5549–5557, July 2023 | Xplore |
| DOI | [10.1109/TAP.2023.3266051](https://doi.org/10.1109/TAP.2023.3266051) (Xplore article 10102809) | Xplore |
| Citations | 52 (Xplore) and 56 (OpenAlex), on 2026-12-08 | Xplore, OpenAlex |
| Method | RL agent; antenna parameters initialized from domain knowledge (scaling property); imitation learning pre-trains the RL decision network | Full abstract (OpenAlex) |
| Case study | Slot filtering antenna | Abstract |
| Specifications | Designs achieved "for different frequencies and bandwidth metrics" | Abstract |
| Reported result | At least 50 % fewer adjusting steps than DDPG; RL plus IL beats pure IL and pure RL | Abstract |
| Environment is a full-wave solver or a surrogate | **Full-wave CST**, through a PyTorch–CST platform. No surrogate in this paper. | Full text, §III |
| Source and number of IL demonstrations | **500 state → next-parameter pairs** from CST simulations of the antenna at **2.4 GHz**, chosen to span bad-to-good S11, roll-off and bandwidth. They are "expert experiences" generated from simulation, not recorded human sessions. | Full text, §II-B and §III |
| Training budget | DDPG, at most **800 episodes × 25 steps**: at most 20,000 CST calls, but the actual number used is **not reported**. Replay buffer 400, batch 32. | Full text, Table II |
| State, action and reward | State is S11, realized gain and parameters. The action is the next full parameter vector. The reward is −1, −0.1 or +1 from a band-mask loss (N = 51 points, threshold 0.5). | Full text, §II-C |
| Were test specifications held out from training? | **Partly.** IL data was at 2.4 GHz only. The trained agent was deployed at **3.5 GHz and 6.0 GHz**, and for bandwidths of 3.2–3.8 (the table says 3.2–3.4) and 3.0–5.0 GHz at 3.5 GHz. Each started from a scaling-law initialization. That is 4 targets on one topology, one run each, with no error bars. The targets used during RL training are not stated. | Full text, §III-A/B, Tables IV–V |
| Design cost at test time | Adjustment steps (one CST call each): 3.5 GHz: **3** against DDPG 10; 6.0 GHz: **2** against 8; bandwidth A: **3** against 9; bandwidth B: **4** against 11. | Full text, Tables IV–V |
| Classical optimizer (EA, PSO or BO) baseline | **None.** Compared only with plain DDPG (steps) and pure IL or RL (reward curves). | Full text |
| Full text | Read 2026-12-11 (owner-supplied PDF). | — |

**What this means for us:** Wei et al. is the closest antenna precedent. It
is a policy pre-trained on simulated tuning steps that re-targets one
topology to new frequencies in 2–4 CST calls. It does **not** include:

- a classical or BO baseline;
- repeated runs or statistics;
- an accounting of training cost;
- a frozen held-out specification set;
- failure data.

Our protocol has to beat its 2–4-call figure on comparable re-targeting,
and has to count training simulations.

Several closely related later papers come from the same group (Aalborg
University with Xidian): Jin et al. TMTT 2026, Xi et al. JSTEAP 2026 and
Fang et al. ISEMC 2026 (§3b, §3c). They should be followed to see whether
the cross-specification policy line continued.

## 5. Gap assessment

Updated on 2026-12-11. These were read in full: Wei 2023, Zhang 2026, Peng
2025, Wang 2026, Jin 2026, and Quan 2026 (as its SSRN preprint).
Everything else is at abstract level.

**Target contribution:**

- a model trained **offline** on a logged corpus of multi-step
  **full-wave (CST)** design trajectories, **including failed designs**,
  across many specifications;
- evaluated **closed-loop on frozen held-out specifications**;
- compared with classical and Bayesian optimizers (TuRBO, warm-started
  multi-task BO, DE and CMA-ES) on **simulations to target**, with the
  training-simulation cost counted.

**Finding: the gap survives full-text checking of all six highest-risk
papers, but in a narrower form than originally stated. Confidence is
medium-high, limited by the remaining coverage gaps in §2.**

**What Quan et al. 2026 changes:** "one learned model that designs for any
target specification" is now prior art. Quan trains a single
goal-conditioned TD3 policy across target vectors (frequency, bandwidth
and gain) for a conical helix. That claim cannot be ours. However:

- Quan's policy never sees a full-wave result during design. It is
  trained and run entirely on an XGBoost surrogate. The surrogate is fit
  to 500 HFSS grid samples, expanded to about 50,000 synthetic samples by
  SVR-labelled interpolation.
- Its accuracy figures (about 6 % "overall error" on 500 targets) are
  measured against the **surrogate**, not against HFSS.
- Only 4 designs were checked in HFSS, with errors of 3–11 % and no
  correction loop.
- It has no optimizer baseline, no statistics, no held-out-specification
  protocol, and no failure data.

**This sharpens our contribution rather than removing it:** closing the
loop with real CST feedback to drive the surrogate-style residual error
to zero within k simulations.

What the full texts established:

1. **Per-task online RL dominates the antenna literature:** Zhang 2026,
   Wang 2026, and the Chen and Dou lines. Each new antenna or target trains
   from scratch with thousands of full-wave calls:
   - Zhang: 2,400–3,200 steps;
   - Wang: hundreds of episodes at 4–7 minutes per simulation.

   Nothing is reused across specifications. Wang's "generalizability"
   means re-running the framework, not transferring a policy.
2. **Only Wei 2023 reuses a learned policy on new targets.** It does so
   for one topology and 4 targets, at 2–4 CST calls each, with no
   classical or BO baseline, no statistics and no training-cost
   accounting. Its pre-training data is 500 simulated tuning pairs, not
   logged multi-spec trajectories, and contains no failures.
3. **Learning from optimizer history exists only within a run:** Peng
   2025's network learns DE's improving moves during the same
   2,000-simulation optimization. It is the closest antecedent of
   "learning from histories", but it is per task, so our *cross-task,
   offline* version is distinct.
4. **Budget-matched comparisons with EAs are already standard:** Zhang
   (equal steps; one run) and Peng (equal 2,000 calls; median of 6). Ours
   must be at least that rigorous: several seeds, BO baselines and
   success@k. Neither paper uses BO, TuRBO or multi-task BO.
5. **Offline, multi-target learned design exists, but open-loop only:**
   - Quan 2026: goal-conditioned RL on a surrogate trained offline;
   - Jin 2026: an offline inverse model plus scaling.

   Neither uses full-wave feedback at design time. Both report residual
   errors that need either an unreported manual refinement step or
   further simulation.
6. **Feasibility handling exists only as hand-written geometric rules
   checked before simulation** (Zhang 2026). A *learned* failure or outcome
   head trained on real failed CST runs (mesh, solver, edge-resonance and
   no-match) was not found.
7. **Re-targeting to a new frequency by scaling** is well established:
   - Jin 2026 (offline inverse model plus geometric scaling, filter and
     FSS);
   - Koziel 2016 and Pietrenko-Dabrowska & Koziel 2024 (antenna dimension
     scaling and redesign);
   - Liu et al. 2024 (filters).

   **Our physics-normalized coordinates are not novel** and must be
   credited to this line. Jin also shows that frequency-dependent εr breaks
   ideal scaling, which our unseen-substrate test split should probe.
   These redesign methods are also **baselines we must beat**: "scale the
   nearest training design, then tune locally" is a strong and cheap
   competitor.

**What still appears not to exist:**

- An antenna design model trained offline on **logged multi-step
  full-wave trajectories (simulate → revise) across many specifications,
  including failed runs as labelled data**. Quan trains on static grid
  samples plus synthetic interpolations, and has no trajectories and no
  failures.
- **Closed-loop** design with that model, where each step is a real CST
  simulation, reported as **success@k against a full-wave pass/fail
  criterion**, not surrogate error.
- Evaluation of such a model on a **frozen, pre-registered held-out
  specification set** covering interpolation, extrapolation and an unseen
  substrate, with **success@k and simulations to target** against
  **TuRBO, multi-task BO, CMA-ES and DE**, plus **scaling-based redesign
  (Koziel-style)**, **Wei-style pre-trained RL**, and a **Quan-style
  open-loop goal-conditioned surrogate policy**. The Quan-style baseline
  shows what CST feedback adds over an open-loop learned designer.
- A **training-cost break-even**: how many design tasks are needed before
  the up-front CST data cost is repaid.

**Framing to use:** "closed-loop, failure-aware antenna design from logged
full-wave trajectories, evaluated on held-out specifications against
optimizer, redesign and open-loop learned baselines under a CST budget".

Avoid all of these claims:

- "first learned antenna designer";
- "one model for many specifications" (Quan; Wei);
- "novel normalized coordinates" (Jin; Koziel).

**Remaining risks:**

1. The published *EAAI* version of Quan may add HFSS-in-the-loop tests or
   baselines that the preprint lacks. Check it once accessible.
2. Coverage gaps (§2): Semantic Scholar is still missing for 8 queries,
   and Scopus and Scholar were not searched.
3. Abstract-only papers may hide similar work, for example Su et al.
   2024 and Peng & Chen 2024.

## 6. What is still outstanding

1. **The published version of Quan et al. 2026**
   ([10.1016/j.engappai.2026.114713](https://doi.org/10.1016/j.engappai.2026.114713)),
   to confirm whether it differs from the SSRN preprint that was read.
2. **Full text, lower priority:**
   - Pietrenko-Dabrowska & Koziel TAP 2024 and Koziel AWPL 2016: needed to
     specify the scaling-redesign baseline exactly;
   - Peng & Chen TAP 2024;
   - Su et al. AWPL 2024.
3. **The Semantic Scholar re-run** for queries 3–6 and 9–12, which needs a
   free API key. OpenAlex currently substitutes for it.
4. **Scopus or Google Scholar**, if access is available.
5. **Snowballing from Quan et al. 2026 and the Koziel redesign line.**
6. **A second screener** for the inclusion decisions.
7. **The Agusriandi et al. dataset:** check its licence, design space and
   solver settings.

## 7. Full-text findings (2026-12-11)

| Paper | Learning setup | Full-wave cost reported | Test on new specs | Baselines and statistics | Relevance to us |
| --- | --- | --- | --- | --- | --- |
| Wei et al. TAP 2023 | IL on 500 simulated tuning pairs (2.4 GHz), then DDPG with CST in the loop | Training: up to 800 × 25 steps, actual count not reported. Design: 2–4 calls per target. | 3.5 and 6 GHz plus two bandwidths; one topology; scaling-law start | DDPG only; one run per target | Closest precedent; our numbers must be compared with its 2–4-call re-targeting |
| Zhang et al. AEU 2026 | Online PPO per antenna, with a rule-based feasibility prescreen | 80 × 40 and 60 × 40 steps; invalid designs skipped before simulation | None | GA, PSO, DE and PPO at equal budget; one run each | Budget-matching precedent; rule-based failure handling only |
| Peng, Chen & Xue TAP 2025 | DE plus an in-run network learning DE's improving moves, an in-run inverse network, and a surrogate | 2,000 full-wave calls per method | None | GA and PSO at equal calls; median of 6 runs | Learning from optimizer history, but within one run |
| Wang et al. TAP 2026 | Per-design SAC variant; coarse then fine regions picked by hand | 470 and more than 486 episodes; 4–7 min per simulation | None (framework re-run) | SAC, DDPG and TD3 only | Per-task RL at high cost; no reuse |
| Quan et al. *EAAI* 2026 (SSRN preprint) | Goal-conditioned TD3 trained on an XGBoost surrogate. The surrogate is fit to 500 HFSS grid samples plus about 50 k SVR-interpolated samples. An XGBoost inverse model gives the starting design. | 500 HFSS samples offline (several minutes to tens of minutes each); 0 at design time; 4 final HFSS checks | One policy for any target. 500 random targets scored on the surrogate (held out or not, not stated). 4 HFSS-checked designs at 1.5, 2.5 and 3.5 GHz plus one "special" target; error 3–11 %. | Only an XGBoost inverse model and TD3 ablations; one run; no optimizer baselines | **Closest to our idea, but open-loop on a surrogate.** Our CST-in-the-loop success@k directly addresses its residual error |
| Jin et al. TMTT 2026 | Offline inverse surrogate plus geometric frequency scaling; LLM used only to parse requirements | 726 and 432 offline samples; CST checks the final design | Yes, by scaling, trained 2–4 GHz and designed at 10 GHz (filter and FSS) | Parser comparison only; RMSE over 10 seeds | Prior art for normalized coordinates; dispersion caveat |

PDFs were supplied by the project owner and are not stored in the
repository. Only factual summaries appear here.
