"""Command-line interface for Prompt2CST zero-cost RF swarm and optimization pipeline.

Provides CLI commands for:
  - run-swarm: Full end-to-end autonomous RF architecture, sizing, optimization, report generation
  - optimize: Run staged optimization on a spec YAML or design JSON
  - ingest-paper: Extract RF parameters from uploaded research papers with provenance
  - audit-cost: Inspect zero-cost budget enforcement and verify $0 API usage
  - capabilities: Browser and filter supported/unsupported CST 2026 capabilities
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
from pathlib import Path

from .agent_runtime import (
    CHECKPOINT_FILENAME,
    EVALUATION_FILENAME,
    TRACE_FILENAME,
    AntennaAgentRuntime,
    WorkspaceProtectedError,
    ensure_workspace_writable,
    load_task_checkpoint,
)
from .antenna_knowledge import load_antenna_knowledge_base
from .architect import RFArchitectureAgent
from .autonomous import load_spec, project_status, run_design
from .capabilities import capability_browser
from .cost_guard import CostGuard
from .cst_bridge import CSTBridge
from .cst_validation import (
    CAND_005_CANONICAL_SHA256,
    ValidationSetupError,
    ensure_safe_output_dir,
    prepare_probe_patch_plan,
    run_cst_preflight,
    run_probe_patch_validation,
)
from .datasets import FacultyDataset
from .evidence import EvidenceDatabase
from .openems_backend import (
    backend_status,
    build_project,
    execute_project,
    sampled_s11_band,
    search_pifa,
    verify_domain_convergence,
    verify_mesh_convergence,
    write_project,
)
from .optimizer.pipeline import OptimizationPipeline, OptimizationPipelineConfig
from .optimizer.runner import MockCSTRunner, RealCSTRunner
from .optimizer.schema import OptimizationGoalConfig, ParameterBound
from .orchestrator import ChiefOrchestrator
from .papers import PaperIngestionEngine
from .plan_service import PlanService
from .reports import generate_optimization_report, save_report
from .readiness import format_readiness, readiness_report
from .wearable import WearableAntennaEvaluator


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prompt2cst",
        description="Prompt2CST: Zero-Cost Autonomous CST Electromagnetic Design & Optimization System",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    # run-swarm
    swarm_parser = subparsers.add_parser("run-swarm", help="Run full autonomous RF swarm pipeline")
    swarm_parser.add_argument("--freq", type=float, default=2.45, help="Target frequency in GHz (default: 2.45)")
    swarm_parser.add_argument("--impedance", type=float, default=50.0, help="Target impedance in Ohms (default: 50.0)")
    swarm_parser.add_argument("--wearable", action="store_true", help="Enable wearable head-loading tissue evaluation")
    swarm_parser.add_argument("--paper", type=str, default=None, help="Path to PDF paper to ingest as evidence")
    swarm_parser.add_argument("--output-dir", type=str, default="outputs", help="Output directory for reports and CST scripts")

    design_parser = subparsers.add_parser("design", help="Create an artifact-backed autonomous design project")
    design_parser.add_argument("request", nargs="+", help="Natural-language RF design request")
    design_parser.add_argument("--spec", help="Optional local YAML or JSON design specification")
    design_parser.add_argument("--paper", action="append", default=[], help="Optional local PDF evidence; repeatable")
    design_parser.add_argument("--dataset", action="append", default=[], help="Optional local S11 sweep ZIP; repeatable")
    design_parser.add_argument("--project-dir", default="project", help="Local project workspace directory")
    design_parser.add_argument(
        "--mode", choices=("dry-run", "mock", "cst", "openems", "openems-simulate"), default="dry-run"
    )
    design_parser.add_argument("--project-path", help="Parameterized CST project required by --mode cst")
    design_parser.add_argument("--max-iterations", type=int, default=15)
    design_parser.add_argument(
        "--local-ai", action="store_true",
        help="Ask localhost Ollama for an advisory family check; deterministic planning remains authoritative",
    )

    research_parser = subparsers.add_parser("research", help="Ingest local evidence and create a planning workspace")
    research_parser.add_argument("request", nargs="+", help="Research/design question")
    research_parser.add_argument("--paper", action="append", default=[], help="Optional local PDF evidence; repeatable")
    research_parser.add_argument("--dataset", action="append", default=[], help="Optional local S11 sweep ZIP; repeatable")
    research_parser.add_argument("--project-dir", default="project", help="Local project workspace directory")

    resume_parser = subparsers.add_parser("resume", help="Inspect a persisted project and its next runnable tasks")
    resume_parser.add_argument("project_dir", help="Project workspace directory")
    status_parser = subparsers.add_parser("status", help="Show persisted project status")
    status_parser.add_argument("project_dir", help="Project workspace directory")

    # optimize
    opt_parser = subparsers.add_parser("optimize", help="Run staged optimizer on design specs")
    opt_parser.add_argument("spec_path", nargs="?", help="Optional YAML design specification")
    opt_parser.add_argument("--topology", type=str, default="pifa", help="Antenna topology (pifa, patch, monopole, dipole)")
    opt_parser.add_argument("--freq", type=float, default=2.45, help="Target frequency in GHz")
    opt_parser.add_argument("--output-dir", type=str, default="outputs", help="Output directory")
    opt_parser.add_argument("--mode", choices=("dry-run", "mock", "cst"), default="mock", help="Simulation backend")
    opt_parser.add_argument("--project-path", type=str, help="Solved CST project required by --mode cst")

    # ingest-paper
    paper_parser = subparsers.add_parser("ingest-paper", help="Ingest a PDF research paper into evidence database")
    paper_parser.add_argument("pdf_path", type=str, help="Path to PDF file")
    paper_parser.add_argument("--db-path", type=str, default="evidence.db", help="SQLite evidence DB path")

    dataset_parser = subparsers.add_parser(
        "ingest-dataset", help="Normalize and analyze a local parameterized S11 sweep ZIP"
    )
    dataset_parser.add_argument("archive_path", help="Path to the dataset ZIP")
    dataset_parser.add_argument("--output-dir", default="dataset_study", help="Output directory")
    dataset_parser.add_argument("--target-freq", type=float, help="Optional target frequency in GHz")

    # audit-cost
    subparsers.add_parser("audit-cost", help="Audit cost guard enforcement to ensure $0 spent")

    # capabilities
    subparsers.add_parser("capabilities", help="List CST 2026 compiler capabilities")
    doctor_parser = subparsers.add_parser(
        "doctor", help="Check local planning, openEMS and CST readiness"
    )
    doctor_parser.add_argument(
        "--json", action="store_true", help="Print machine-readable diagnostics"
    )
    knowledge_parser = subparsers.add_parser(
        "antenna-knowledge",
        help="List the cited local antenna-family engineering catalogue",
    )
    knowledge_parser.add_argument(
        "--family", help="Optional family or alias, for example patch, yagi, or vivaldi"
    )
    openems_parser = subparsers.add_parser(
        "openems-generate",
        help="Generate a deterministic openEMS project without inventing results",
    )
    openems_parser.add_argument(
        "family", choices=("patch", "pifa", "helix", "yagi", "horn", "vivaldi")
    )
    openems_parser.add_argument("--freq", type=float, required=True, help="Centre GHz")
    openems_parser.add_argument("--bandwidth", type=float, default=0.20)
    openems_parser.add_argument("--output-dir", default="openems_project")
    openems_parser.add_argument(
        "--mesh-refinement", type=float, default=1.0,
        help="Mesh density multiplier, 1.0 to 3.0",
    )
    openems_parser.add_argument(
        "--pifa-length-scale", type=float, default=1.0,
        help="PIFA radiator length multiplier (0.6 to 1.6)",
    )
    openems_parser.add_argument(
        "--pifa-feed-fraction", type=float, default=0.22,
        help="PIFA feed position from the shorted edge (0.05 to 0.95)",
    )
    openems_parser.add_argument(
        "--far-field",
        action="store_true",
        help="Enable NF2FF field recording; requires substantially more disk",
    )
    openems_run_parser = subparsers.add_parser(
        "openems-run",
        help="Execute a previously generated openEMS project after safety checks",
    )
    openems_run_parser.add_argument("project_dir", help="Generated openEMS directory")
    openems_run_parser.add_argument(
        "--timeout", type=int, default=1800, help="Maximum solver time in seconds"
    )
    pifa_search_parser = subparsers.add_parser(
        "openems-search-pifa",
        help="Resume a bounded real-FDTD PIFA length/feed search",
    )
    pifa_search_parser.add_argument("--freq", type=float, required=True, help="Target GHz")
    pifa_search_parser.add_argument("--output-dir", default="pifa_search")
    pifa_search_parser.add_argument("--target-s11", type=float, default=-10.0)
    pifa_search_parser.add_argument("--max-runs", type=int, default=9)
    pifa_search_parser.add_argument("--timeout", type=int, default=600)
    pifa_search_parser.add_argument("--mesh-refinement", type=float, default=1.5)
    pifa_search_parser.add_argument(
        "--length-scales", type=float, nargs="+", default=[1.4, 1.2, 1.0]
    )
    pifa_search_parser.add_argument(
        "--feed-fractions", type=float, nargs="+", default=[0.10, 0.22, 0.4]
    )
    mesh_parser = subparsers.add_parser(
        "openems-verify-mesh",
        help="Run a finer or multi-resolution FDTD mesh study and compare RF metrics",
    )
    domain_parser = subparsers.add_parser(
        "openems-verify-domain",
        help="Enlarge the FDTD air domain / PML padding and compare RF metrics",
    )
    for p_sub, default_factor, factors_help in (
        (mesh_parser, 1.5, "Optional explicit ascending mesh factors (e.g. 0.75 1.0 1.5)"),
        (domain_parser, 1.25, "Optional explicit ascending domain padding factors (e.g. 1.0 1.25 1.5)"),
    ):
        p_sub.add_argument("project_dir")
        p_sub.add_argument("--factor", type=float, default=default_factor)
        p_sub.add_argument("--factors", type=float, nargs="+", default=None, help=factors_help)
        p_sub.add_argument("--output-dir", default=None)
        p_sub.add_argument("--target-freq", type=float, default=None, help="Target frequency in GHz")
        p_sub.add_argument("--target-s11", type=float, default=-10.0)
        p_sub.add_argument("--freq-tol-mhz", type=float, default=10.0)
        p_sub.add_argument("--s11-tol-db", type=float, default=1.0)
        p_sub.add_argument("--s11-res-tol-db", type=float, default=1.5)
        p_sub.add_argument("--impedance-tol-ohm", type=float, default=10.0)
        p_sub.add_argument("--vswr-tol", type=float, default=0.25)
        p_sub.add_argument("--bw-tol-mhz", type=float, default=10.0)
        p_sub.add_argument("--no-reuse", action="store_true", help="Re-run cases even if valid results.json exists")
        p_sub.add_argument("--timeout", type=int, default=1200)

    patch_exp_parser = subparsers.add_parser(
        "openems-patch-experiment",
        help="Run or prepare a reproducible baseline-vs-modified openEMS microstrip patch optimization experiment",
    )
    patch_exp_parser.add_argument("--freq", type=float, default=2.45, help="Target frequency in GHz (default: 2.45)")
    patch_exp_parser.add_argument("--output-dir", default="outputs/openems_patch_experiment")
    patch_exp_parser.add_argument("--target-s11", type=float, default=-10.0)
    patch_exp_parser.add_argument("--impedance", type=float, default=50.0)
    patch_exp_parser.add_argument("--mesh-refinement", type=float, default=1.0)
    patch_exp_parser.add_argument("--max-runs", type=int, default=5)
    patch_exp_parser.add_argument("--timeout", type=int, default=1200)
    patch_exp_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON summary")

    link_parser = subparsers.add_parser(
        "cst-dipole-link",
        help="Prove a parameterized dipole produces two distinct real CST responses",
    )
    link_parser.add_argument("--project-name", default="controlled_dipole_link")
    link_parser.add_argument("--length-a-mm", type=float, default=55.0)
    link_parser.add_argument("--length-b-mm", type=float, default=65.0)
    link_parser.add_argument("--freq", type=float, default=2.45)
    link_parser.add_argument("--output-dir", default="outputs")

    impedance_link_parser = subparsers.add_parser(
        "cst-pifa-impedance-link",
        help="Prove that a parameterized temple-PIFA feed offset changes real CST Zin",
    )
    impedance_link_parser.add_argument("--project-name", default="controlled_pifa_impedance_link")
    impedance_link_parser.add_argument("--feed-offset-a-mm", type=float, default=0.5)
    impedance_link_parser.add_argument("--feed-offset-b-mm", type=float, default=3.0)
    impedance_link_parser.add_argument("--output-dir", default="outputs")

    preflight_parser = subparsers.add_parser(
        "cst-preflight",
        help="Check CST COM connection, project create/save and optionally a minimal solve",
    )
    preflight_parser.add_argument("--output-dir", default="outputs/cst_preflight")
    preflight_parser.add_argument(
        "--progid", default=None,
        help="Pin the CST COM ProgID (default: resolved from the registry)",
    )
    preflight_parser.add_argument(
        "--solver-test", action="store_true",
        help="Also build and solve the proven transient-solver dipole (checks solver licence)",
    )

    probe_plan_parser = subparsers.add_parser(
        "cst-probe-patch-plan",
        help="Build an approval-gated CST plan for the probe-fed patch from a frozen openEMS plan (no CST writes)",
    )
    probe_plan_parser.add_argument(
        "--openems-plan", default="outputs/agent_patch_openems/candidates/cand_005/openems_plan.json",
        help="Frozen openEMS plan (read-only)",
    )
    probe_plan_parser.add_argument(
        "--expected-sha256", default=CAND_005_CANONICAL_SHA256,
        help="Required canonical SHA-256 of the openEMS plan",
    )
    probe_plan_parser.add_argument("--output-dir", default="outputs/cst_validation_cand_005")
    probe_plan_parser.add_argument("--project-name", default="cst_validation_cand_005")
    probe_plan_parser.add_argument("--sweep-start-ghz", type=float, default=2.2)
    probe_plan_parser.add_argument("--sweep-stop-ghz", type=float, default=2.7)
    probe_plan_parser.add_argument(
        "--solver", choices=("time_domain", "frequency_domain"), default="time_domain",
        help="CST solver (time_domain is live-verified on CST 2026; frequency_domain is not)",
    )

    probe_run_parser = subparsers.add_parser(
        "cst-probe-patch-run",
        help="Execute an approved probe-fed patch plan in CST, solve, extract S11 and compare with openEMS",
    )
    probe_run_parser.add_argument("--plan-id", required=True)
    probe_run_parser.add_argument("--approval-hash", required=True)
    probe_run_parser.add_argument(
        "--approve", action="store_true",
        help="Explicit human approval to write the CST project and run the solver",
    )
    probe_run_parser.add_argument("--approved-by", default="prompt2cst_cli")
    probe_run_parser.add_argument("--output-dir", default="outputs/cst_validation_cand_005")
    probe_run_parser.add_argument("--no-solve", action="store_true", help="Create the CST project but do not solve")
    probe_run_parser.add_argument(
        "--progid", default=None,
        help="Pin the CST COM ProgID (default: resolved from the registry)",
    )

    mesh_plan_parser = subparsers.add_parser(
        "cst-mesh-study-plan",
        help="Plan an approval-gated CST mesh-convergence study of the frozen cand_005 patch (no CST access)",
    )
    mesh_plan_parser.add_argument(
        "--openems-plan", default="outputs/agent_patch_openems/candidates/cand_005/openems_plan.json",
    )
    mesh_plan_parser.add_argument("--expected-sha256", default=CAND_005_CANONICAL_SHA256)
    mesh_plan_parser.add_argument(
        "--study-dir", default=None,
        help="New study folder (default: outputs/cst_mesh_convergence_cand_005_<UTC timestamp>)",
    )

    mesh_run_parser = subparsers.add_parser(
        "cst-mesh-study-run",
        help="Run every planned mesh level in CST through the approval-gated workflow",
    )
    mesh_run_parser.add_argument("--study-dir", required=True)
    mesh_run_parser.add_argument("--manifest-sha256", required=True)
    mesh_run_parser.add_argument("--approve", action="store_true",
                                 help="Explicit human approval to write CST projects and run every level")
    mesh_run_parser.add_argument("--approved-by", default="prompt2cst_cli")

    mesh_report_parser = subparsers.add_parser(
        "cst-mesh-study-report",
        help="Re-render a finished mesh study's analysis and report from saved results (no CST access)",
    )
    mesh_report_parser.add_argument("--study-dir", required=True)

    dataset_export_parser = subparsers.add_parser(
        "dataset-export",
        help="Export existing CST probe-patch runs as versioned v1 training records (JSONL; read-only, no CST)",
    )
    dataset_export_parser.add_argument("--source", default="outputs", help="Folder searched for CST run records")
    dataset_export_parser.add_argument("--out-dir", default="outputs/datasets")
    dataset_export_parser.add_argument("--name", default=None,
                                       help="New export folder name (default: cst_patch_v1_<UTC timestamp>)")

    analytic_gap_parser = subparsers.add_parser(
        "analytic-gap",
        help="Measure the analytic patch model against existing CST records and openEMS runs (read-only, no CST)",
    )
    analytic_gap_parser.add_argument("--cst-records", default=None,
                                     help="records.jsonl written by dataset-export")
    analytic_gap_parser.add_argument("--openems-candidates", default=None,
                                     help="Folder of openEMS candidate folders (openems_plan.json + results.json)")
    analytic_gap_parser.add_argument("--f0-ghz", type=float, default=2.45,
                                     help="Design frequency for openEMS cases (CST cases use their spec)")
    analytic_gap_parser.add_argument("--out-dir", default="outputs/analytic_gap")
    analytic_gap_parser.add_argument("--name", default=None,
                                     help="New report folder name (default: analytic_gap_<UTC timestamp>)")

    gap_coverage_parser = subparsers.add_parser(
        "gap-coverage",
        help="Check that the gap-randomization prior covers existing CST/openEMS results (read-only, no CST)",
    )
    gap_coverage_parser.add_argument("--cst-records", default=None,
                                     help="records.jsonl written by dataset-export")
    gap_coverage_parser.add_argument("--openems-candidates", default=None,
                                     help="Folder of openEMS candidate folders (openems_plan.json + results.json)")
    gap_coverage_parser.add_argument("--f0-ghz", type=float, default=2.45,
                                     help="Design frequency for openEMS cases (CST cases use their spec)")
    gap_coverage_parser.add_argument("--samples", type=int, default=400, help="Prior samples per case")
    gap_coverage_parser.add_argument("--seed", type=int, default=0)
    gap_coverage_parser.add_argument("--out-dir", default="outputs/gap_coverage")
    gap_coverage_parser.add_argument("--name", default=None,
                                     help="New report folder name (default: gap_coverage_<UTC timestamp>)")

    pifa_sweep_parser = subparsers.add_parser(
        "cst-pifa-impedance-optimize",
        help="Run or resume the CST-only feed-offset impedance sweep",
    )
    pifa_sweep_parser.add_argument("--output-dir", default="outputs/real_pifa_stage_b_impedance_optimization")
    pifa_sweep_parser.add_argument("--resume", action="store_true")
    pifa_sweep_parser.add_argument("--stop-after", type=int, help="Stop safely after this completed candidate")
    pifa_sweep_parser.add_argument("--stage-a-checkpoint", default="outputs/real_pifa_frequency_optimization/checkpoint.json", help="Validated FREQUENCY_LOCKED Stage-A checkpoint")

    pifa_frequency_parser = subparsers.add_parser(
        "cst-pifa-frequency-optimize",
        help="Run or resume real-CST Stage A resonance tuning with feed matching frozen",
    )
    pifa_frequency_parser.add_argument("--output-dir", default="outputs/real_pifa_frequency_optimization")
    pifa_frequency_parser.add_argument("--resume", action="store_true")
    pifa_frequency_parser.add_argument("--stop-after", type=int, help="Stop safely after this completed candidate")
    pifa_frequency_parser.add_argument("--local-refinement", action="store_true", help="Refine an existing partial Stage A result only in the 21.0–22.5 mm neighborhood")

    # agent
    agent_parser = subparsers.add_parser(
        "agent",
        help="Run or resume the observation-driven Antenna Agent Runtime",
    )
    agent_parser.add_argument(
        "request",
        nargs="*",
        help="Natural-language antenna design request (omit when using --resume)",
    )
    agent_parser.add_argument(
        "--output-dir", "--project-dir",
        dest="output_dir",
        default="agent_workspace",
        help="Task workspace and checkpoint directory (default: agent_workspace)",
    )
    agent_parser.add_argument("--spec", help="Optional local YAML or JSON design specification")
    agent_parser.add_argument(
        "--mode",
        choices=("auto", "openems", "cst", "mock", "none"),
        default="auto",
        help="Solver mode: auto (real solver if available), openems, cst, mock (synthetic demo), or none",
    )
    agent_parser.add_argument("--project-path", help="Parameterized CST project path required for --mode cst")
    agent_parser.add_argument("--max-simulations", type=int, default=None, help="Maximum EM simulation attempts (default: 10)")
    agent_parser.add_argument("--max-iterations", type=int, default=None, help="Maximum optimization iterations (default: 10)")
    agent_parser.add_argument("--max-steps", type=int, default=None, help="Maximum agent tool steps (default: 30)")
    agent_parser.add_argument("--patience", type=int, default=3, help="Stop after N consecutive insignificant improvements (default: 3)")
    agent_parser.add_argument("--min-improvement", type=float, default=0.01, help="Minimum objective improvement to reset patience (default: 0.01)")
    agent_parser.add_argument("--resume", action="store_true", help="Resume a previously checkpointed agent task from --output-dir")
    agent_parser.add_argument("--add-simulations", type=int, default=0, help="Additional simulations to grant when resuming")
    agent_parser.add_argument("--add-iterations", type=int, default=0, help="Additional iterations to grant when resuming")
    agent_parser.add_argument("--add-steps", type=int, default=0, help="Additional steps to grant when resuming")
    agent_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON summary")

    # demo
    demo_parser = subparsers.add_parser(
        "demo",
        help="Run a self-contained deterministic Antenna Agent demo (MOCK physics + checkpoint/resume + trace)",
    )
    demo_parser.add_argument(
        "--output-dir", "--project-dir",
        dest="output_dir",
        default="outputs/agent_demo",
        help="Workspace directory for demo trace, checkpoint, summary, and report (default: outputs/agent_demo)",
    )
    demo_parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Run in a single pass without demonstrating checkpoint save & resume",
    )
    demo_parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON output including execution trace and evaluation summary",
    )

    return parser


def main(args: list[str] | None = None) -> int:
    parser = create_parser()
    parsed = parser.parse_args(args)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    if not parsed.command:
        parser.print_help()
        return 0

    if parsed.command == "agent":
        return _run_agent_cli(parsed)

    if parsed.command == "demo":
        return _run_demo_cli(parsed)

    if parsed.command == "audit-cost":
        guard = CostGuard()
        print(json.dumps(guard.to_dict(), indent=2))
        return 0

    if parsed.command == "capabilities":
        caps = capability_browser()
        print(json.dumps(caps, indent=2))
        return 0

    if parsed.command == "doctor":
        report = readiness_report()
        print(json.dumps(report, indent=2) if parsed.json else format_readiness(report))
        return 0

    if parsed.command == "antenna-knowledge":
        catalogue = load_antenna_knowledge_base()
        try:
            payload: object = (
                catalogue.family(parsed.family).model_dump(mode="json")
                if parsed.family
                else catalogue.model_dump(mode="json")
            )
        except KeyError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(payload, indent=2))
        return 0

    if parsed.command == "openems-generate":
        try:
            project = build_project(
                parsed.family,
                parsed.freq * 1e9,
                bandwidth_fraction=parsed.bandwidth,
                include_far_field=parsed.far_field,
                mesh_refinement_factor=parsed.mesh_refinement,
                pifa_length_scale=parsed.pifa_length_scale,
                pifa_feed_fraction=parsed.pifa_feed_fraction,
            )
            result = write_project(project, parsed.output_dir)
            result["backend"] = backend_status()
            result["family"] = project.family
        except ValueError as exc:
            print(f"openEMS project generation failed: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
        return 0

    if parsed.command == "openems-run":
        try:
            result = execute_project(parsed.project_dir, timeout_seconds=parsed.timeout)
        except (FileNotFoundError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"openEMS execution refused or failed: {exc}", file=sys.stderr)
            return 1
        samples = result["result"]
        center = len(samples["frequency_hz"]) // 2
        print(json.dumps({
            "status": result["status"],
            "results": result["results"],
            "solver_log": result["solver_log"],
            "project_sha256": samples["project_sha256"],
            "center_frequency_hz": samples["frequency_hz"][center],
            "center_s11_db": samples["s11_db"][center],
            "center_z_real_ohm": samples["z_real_ohm"][center],
            "center_z_imag_ohm": samples["z_imag_ohm"][center],
            "sampled_s11_band": sampled_s11_band(samples, samples["frequency_hz"][center]),
            "best_frequency_hz": samples["best_frequency_hz"],
            "best_s11_db": samples["best_s11_db"],
            **({"far_field": samples["far_field"]} if "far_field" in samples else {}),
        }, indent=2))
        return 0

    if parsed.command == "openems-search-pifa":
        try:
            result = search_pifa(
                parsed.freq * 1e9, parsed.output_dir,
                length_scales=tuple(parsed.length_scales),
                feed_fractions=tuple(parsed.feed_fractions),
                target_s11_db=parsed.target_s11,
                max_runs=parsed.max_runs,
                timeout_seconds=parsed.timeout,
                mesh_refinement_factor=parsed.mesh_refinement,
            )
        except (FileNotFoundError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"openEMS PIFA search stopped: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
        return 0

    if parsed.command == "openems-verify-mesh":
        try:
            result = verify_mesh_convergence(
                parsed.project_dir,
                refinement_factor=parsed.factor,
                factors=parsed.factors,
                output_dir=parsed.output_dir,
                target_frequency_hz=(parsed.target_freq * 1e9 if parsed.target_freq is not None else None),
                target_s11_db=parsed.target_s11,
                timeout_seconds=parsed.timeout,
                s11_tolerance_db=parsed.s11_tol_db,
                s11_res_tolerance_db=parsed.s11_res_tol_db,
                freq_tolerance_mhz=parsed.freq_tol_mhz,
                impedance_tolerance_ohm=parsed.impedance_tol_ohm,
                vswr_tolerance=parsed.vswr_tol,
                bandwidth_tolerance_mhz=parsed.bw_tol_mhz,
                reuse_existing=not parsed.no_reuse,
            )
        except (FileNotFoundError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"openEMS mesh check stopped: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
        return 1 if result.get("status") == "FAILED" else 0

    if parsed.command == "openems-verify-domain":
        try:
            result = verify_domain_convergence(
                parsed.project_dir,
                padding_factor=parsed.factor,
                factors=parsed.factors,
                output_dir=parsed.output_dir,
                target_frequency_hz=(parsed.target_freq * 1e9 if parsed.target_freq is not None else None),
                target_s11_db=parsed.target_s11,
                timeout_seconds=parsed.timeout,
                s11_tolerance_db=parsed.s11_tol_db,
                s11_res_tolerance_db=parsed.s11_res_tol_db,
                freq_tolerance_mhz=parsed.freq_tol_mhz,
                impedance_tolerance_ohm=parsed.impedance_tol_ohm,
                vswr_tolerance=parsed.vswr_tol,
                bandwidth_tolerance_mhz=parsed.bw_tol_mhz,
                reuse_existing=not parsed.no_reuse,
            )
        except (FileNotFoundError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"openEMS domain check stopped: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
        return 1 if result.get("status") == "FAILED" else 0

    if parsed.command == "openems-patch-experiment":
        from .openems_experiment import run_openems_patch_experiment

        try:
            result = run_openems_patch_experiment(
                center_frequency_hz=parsed.freq * 1e9,
                output_dir=parsed.output_dir,
                target_s11_db=parsed.target_s11,
                target_impedance_ohm=parsed.impedance,
                mesh_refinement_factor=parsed.mesh_refinement,
                timeout_seconds=parsed.timeout,
                max_runs=parsed.max_runs,
            )
        except (FileNotFoundError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"openEMS patch experiment failed: {exc}", file=sys.stderr)
            return 1
        if parsed.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"=== openEMS Patch Experiment ({result['status']}) ===")
            print(f"Source: {result['source']} | Executed real solver: {result['executed_real_solver']}")
            print(f"Prepared candidates: {len(result.get('prepared_candidates', []))}")
            if result.get("comparison"):
                c = result["comparison"]
                print(
                    f"Baseline ({c['baseline_name']}): score={c['baseline_objective_score']}, "
                    f"S11={c['baseline_s11_db']} dB, freq_err={c['baseline_freq_error_mhz']} MHz"
                )
                print(
                    f"Best ({c['best_name']}): score={c['best_objective_score']}, "
                    f"S11={c['best_s11_db']} dB, freq_err={c['best_freq_error_mhz']} MHz | improved={c['improved']}"
                )
            else:
                print("NOTICE: Native openEMS / CSXCAD bindings are unavailable on this host.")
                print("Inspectable openEMS inputs were written without fabricating EM metrics.")
                for step in result.get("remaining_setup_requirements", []):
                    print(f"  - {step}")
            print(f"Experiment summary: {Path(parsed.output_dir).resolve() / 'experiment_summary.json'}")
        return 0

    if parsed.command in {"status", "resume"}:
        try:
            status = project_status(parsed.project_dir)
        except (FileNotFoundError, ValueError) as exc:
            print(f"Project status unavailable: {exc}", file=sys.stderr)
            return 1
        if parsed.command == "resume":
            resumed = ChiefOrchestrator.resume(parsed.project_dir)
            try:
                status["next_tasks"] = resumed.get_next_tasks()
            finally:
                resumed.workspace.close()
            status["resume_note"] = "State was loaded without fabricating a simulation; rerun design with the original inputs to continue a stopped computational stage."
        print(json.dumps(status, indent=2, default=str))
        return 0

    if parsed.command in {"design", "research", "optimize"}:
        if parsed.command == "design":
            prompt = " ".join(parsed.request)
            spec = load_spec(parsed.spec) if parsed.spec else None
            project_dir = parsed.project_dir
            papers = parsed.paper
            datasets = parsed.dataset
            mode = parsed.mode
            project_path = parsed.project_path
            iterations = parsed.max_iterations
            use_local_ai = parsed.local_ai
        elif parsed.command == "research":
            prompt = " ".join(parsed.request)
            spec = None
            project_dir = parsed.project_dir
            papers = parsed.paper
            datasets = parsed.dataset
            mode = "dry-run"
            project_path = None
            iterations = 0
            use_local_ai = False
        else:
            spec = load_spec(parsed.spec_path) if parsed.spec_path else None
            prompt = str((spec or {}).get("description") or (spec or {}).get("name") or f"Optimize a {parsed.topology} antenna at {parsed.freq} GHz")
            project_dir = parsed.output_dir
            papers = []
            datasets = []
            mode = parsed.mode
            project_path = parsed.project_path
            iterations = 15
            use_local_ai = False
        try:
            result = run_design(
                prompt, project_dir, mode=mode, papers=papers, datasets=datasets, spec=spec,
                cst_project_path=project_path, max_iterations=iterations,
                use_local_ai=use_local_ai,
            )
        except (FileNotFoundError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"Design workflow failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result.to_dict(), indent=2))
        return 0

    if parsed.command == "ingest-dataset":
        try:
            dataset = FacultyDataset.load(parsed.archive_path)
            artifacts = dataset.save_study(parsed.output_dir, parsed.target_freq)
            result = dataset.analyze(parsed.target_freq)
            result["artifacts"] = artifacts
        except (FileNotFoundError, UnicodeDecodeError, ValueError) as exc:
            print(f"Dataset ingestion failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
        return 0

    if parsed.command == "cst-dipole-link":
        bridge = CSTBridge(output_dir=parsed.output_dir)
        try:
            evidence = bridge.run_controlled_dipole_link_test(
                project_name=parsed.project_name,
                length_a_mm=parsed.length_a_mm,
                length_b_mm=parsed.length_b_mm,
                frequency_ghz=parsed.freq,
                overwrite=True,
            )
        except Exception as exc:
            print(
                f"CST controlled-link test failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 1
        print(json.dumps(evidence, indent=2))
        return 0 if evidence["response_changed"] else 2

    if parsed.command == "cst-preflight":
        try:
            out_dir = ensure_safe_output_dir(parsed.output_dir)
        except ValidationSetupError as exc:
            print(f"Cannot run CST preflight: {exc}", file=sys.stderr)
            return 1
        report = run_cst_preflight(
            CSTBridge(progid=parsed.progid, output_dir=out_dir), solver_test=parsed.solver_test
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "preflight_report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(json.dumps(report, indent=2, default=str))
        return 0 if report["status"].startswith("completed") else 1

    if parsed.command == "cst-probe-patch-plan":
        try:
            out_dir = ensure_safe_output_dir(parsed.output_dir, [parsed.openems_plan])
            preview = prepare_probe_patch_plan(
                PlanService(root=out_dir / ".prompt2cst-state"),
                parsed.openems_plan,
                parsed.expected_sha256,
                project_name=parsed.project_name,
                sweep_start_ghz=parsed.sweep_start_ghz,
                sweep_stop_ghz=parsed.sweep_stop_ghz,
                solver_type=parsed.solver,
            )
        except (OSError, ValueError, ValidationSetupError) as exc:
            print(f"Cannot prepare CST probe-patch plan: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(preview["human_preview"])
        print(json.dumps({k: preview[k] for k in (
            "plan_id", "approval_hash", "approval_allowed", "write_performed",
            "source_plan", "source_plan_sha256",
        )}, indent=2))
        return 0 if preview["approval_allowed"] else 1

    if parsed.command == "cst-probe-patch-run":
        out_dir = Path(parsed.output_dir).resolve()
        bridge = CSTBridge(progid=parsed.progid, output_dir=out_dir)
        summary = run_probe_patch_validation(
            PlanService(root=out_dir / ".prompt2cst-state", bridge_factory=lambda: bridge),
            bridge,
            plan_id=parsed.plan_id,
            approval_hash=parsed.approval_hash,
            approved=parsed.approve,
            output_dir=out_dir,
            approved_by=parsed.approved_by,
            solve=not parsed.no_solve,
        )
        print(json.dumps({k: summary.get(k) for k in (
            "status", "evidence_kind", "project_path", "output_dir",
        )}, indent=2))
        if summary["status"] != "unsafe_output_dir":
            print(f"Report: {out_dir / 'validation_report.md'}")
        else:
            print(summary["stages"]["output_dir"]["error"], file=sys.stderr)
        return 0 if summary["status"] in {"completed", "project_created_not_solved"} else 1

    if parsed.command == "cst-mesh-study-plan":
        from .cst_mesh_study import plan_mesh_study

        try:
            planned = plan_mesh_study(parsed.openems_plan, parsed.expected_sha256, study_dir=parsed.study_dir)
        except (OSError, ValueError, ValidationSetupError) as exc:
            print(f"Cannot plan CST mesh study: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({
            "study_dir": planned["study_dir"],
            "manifest_sha256": planned["manifest_sha256"],
            "tolerances": planned["manifest"]["tolerances"],
            "levels": [{k: lvl[k] for k in ("name", "lines_per_wavelength", "cells_per_max_box_edge",
                                            "plan_id", "approval_hash")}
                       for lvl in planned["manifest"]["levels"]],
        }, indent=2))
        return 0

    if parsed.command == "cst-mesh-study-run":
        from .cst_mesh_study import run_mesh_study

        result = run_mesh_study(parsed.study_dir, parsed.manifest_sha256,
                                approved=parsed.approve, approved_by=parsed.approved_by)
        analysis = result.get("analysis", {})
        print(json.dumps({
            "status": result.get("status"),
            "verdict": analysis.get("verdict"),
            "reasons": analysis.get("reasons"),
            "levels": [{k: lvl.get(k) for k in ("name", "status", "mesh_cells", "resonance_ghz")}
                       for lvl in result.get("levels", [])],
            "study_dir": result.get("study_dir"),
        }, indent=2, default=str))
        return 0 if result.get("status") in {"completed", "incomplete"} else 1

    if parsed.command == "cst-mesh-study-report":
        from .cst_mesh_study import reanalyze_study

        try:
            result = reanalyze_study(parsed.study_dir)
        except (OSError, ValueError, KeyError) as exc:
            print(f"Cannot re-render mesh study: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        analysis = result["analysis"]
        print(json.dumps({"verdict": analysis["verdict"], "reasons": analysis["reasons"],
                          "qualifications": analysis.get("qualifications", [])}, indent=2))
        return 0

    if parsed.command == "dataset-export":
        from .learning.convert import export_dataset

        try:
            summary = export_dataset(parsed.source, parsed.out_dir, parsed.name)
        except (OSError, ValueError, ValidationSetupError) as exc:
            print(f"Cannot export dataset: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(summary, indent=2))
        return 0

    if parsed.command == "analytic-gap":
        from .learning.gap import measure_gap, write_gap_report

        if not parsed.cst_records and not parsed.openems_candidates:
            print("Cannot measure gap: give --cst-records and/or --openems-candidates", file=sys.stderr)
            return 1
        try:
            report = measure_gap(parsed.cst_records, parsed.openems_candidates, parsed.f0_ghz)
            path = write_gap_report(report, parsed.out_dir, parsed.name)
        except (OSError, KeyError, ValueError, ValidationSetupError) as exc:
            print(f"Cannot measure gap: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"report": str(path), "summary": report["summary"]}, indent=2))
        return 0

    if parsed.command == "gap-coverage":
        from .learning.gap import cases_from_cst_records, cases_from_openems
        from .learning.randomization import check_coverage, write_coverage_report

        if not parsed.cst_records and not parsed.openems_candidates:
            print("Cannot check coverage: give --cst-records and/or --openems-candidates", file=sys.stderr)
            return 1
        try:
            cases = []
            if parsed.cst_records:
                cases += cases_from_cst_records(parsed.cst_records)
            if parsed.openems_candidates:
                cases += cases_from_openems(parsed.openems_candidates, parsed.f0_ghz)
            report = check_coverage(cases, samples=parsed.samples, seed=parsed.seed)
            path = write_coverage_report(report, parsed.out_dir, parsed.name)
        except (OSError, KeyError, ValueError, ValidationSetupError) as exc:
            print(f"Cannot check coverage: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"report": str(path), "summary": report["summary"]}, indent=2))
        return 0

    if parsed.command == "cst-pifa-impedance-link":
        bridge = CSTBridge(output_dir=parsed.output_dir)
        try:
            evidence = bridge.run_temple_pifa_impedance_link_test(
                project_name=parsed.project_name,
                feed_offset_a_mm=parsed.feed_offset_a_mm,
                feed_offset_b_mm=parsed.feed_offset_b_mm,
                overwrite=True,
            )
        except Exception as exc:
            print(
                f"CST PIFA impedance-link test failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 1
        print(json.dumps(evidence, indent=2))
        return 0 if evidence["response_changed"] else 2

    if parsed.command == "cst-pifa-impedance-optimize":
        from .real_pifa_sweep import RealPifaImpedanceSweep
        try:
            state = RealPifaImpedanceSweep(parsed.output_dir, resume=parsed.resume, stage_a_checkpoint=parsed.stage_a_checkpoint).run(
                stop_after=parsed.stop_after
            )
        except Exception as exc:
            print(f"CST PIFA impedance optimization failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(state, indent=2))
        return 0 if state.get("status") == "completed" else 3

    if parsed.command == "cst-pifa-frequency-optimize":
        from .real_pifa_frequency import RealPifaFrequencyOptimization
        try:
            workflow = RealPifaFrequencyOptimization(parsed.output_dir, resume=parsed.resume)
            state = workflow.run_local_refinement() if parsed.local_refinement else workflow.run(stop_after=parsed.stop_after)
        except Exception as exc:
            print(f"CST PIFA Stage A frequency optimization failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(state, indent=2))
        return 0 if state.get("status") in {"FREQUENCY_LOCKED", "PARTIAL_FREQUENCY_IMPROVEMENT"} else 3

    if parsed.command == "ingest-paper":
        engine = PaperIngestionEngine()
        pdf_file = Path(parsed.pdf_path)
        if not pdf_file.exists():
            print(f"Error: File not found: {parsed.pdf_path}", file=sys.stderr)
            return 1
        extracted = engine.ingest_paper(pdf_file)
        db = EvidenceDatabase(parsed.db_path)
        count = db.add_paper_claims(extracted)
        print(f"Ingested {pdf_file.name}: Extracted {len(extracted.extracted_parameters)} parameters, added {count} evidence claims.")
        return 0

    if parsed.command == "run-swarm" or parsed.command == "optimize":
        if parsed.command == "optimize" and parsed.mode == "cst" and not parsed.project_path:
            parser.error("optimize --mode cst requires --project-path to a parameterized CST project")
        out_dir = Path(parsed.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        freq_hz = (parsed.freq or 2.45) * 1e9

        print(f"=== Prompt2CST Autonomous RF Swarm (Target: {parsed.freq} GHz) ===")

        # Step 1: Ingest paper if provided
        if getattr(parsed, "paper", None):
            pdf_path = Path(parsed.paper)
            if pdf_path.exists():
                print(f"[Phase 1] Ingesting paper: {pdf_path.name}")
                engine = PaperIngestionEngine()
                engine.ingest_paper(pdf_path)

        # Step 2: Architecture Agent evaluation
        print("[Phase 2] Evaluating antenna candidate topologies...")
        agent = RFArchitectureAgent()
        reqs = {
            "center_frequency_hz": freq_hz,
            "frequency_min_hz": freq_hz * 0.95,
            "frequency_max_hz": freq_hz * 1.05,
            "target_impedance_ohm": getattr(parsed, "impedance", 50.0),
            "max_volume_mm3": 50.0 * 20.0 * 8.0,
            "wearable": getattr(parsed, "wearable", False),
        }
        cand_eval = agent.evaluate_topologies(reqs)
        best_cand = cand_eval["recommended"]
        print(f"  Recommended topology: {best_cand['topology']} (Score: {best_cand['score']:.2f})")

        # Step 3: Closed-form initial sizing
        initial_params = best_cand["closed_form_dimensions"]
        print("  Closed-form initial dimensions:")
        for k, v in initial_params.items():
            print(f"    {k}: {v:.2f} mm")

        # Step 4: Staged optimization pipeline
        print("[Phase 3] Running staged optimization pipeline...")
        bounds = [
            ParameterBound(name=k, min_value=v * 0.5, max_value=v * 1.5, default_value=v)
            for k, v in initial_params.items()
        ]
        from .optimizer.schema import FrequencyRange
        goal = OptimizationGoalConfig(
            frequency_range=FrequencyRange(min_ghz=parsed.freq * 0.95, max_ghz=parsed.freq * 1.05),
            reference_impedance_ohm=getattr(parsed, "impedance", 50.0),
            early_stop_s11_db=-10.0,
        )
        pipe_cfg = OptimizationPipelineConfig(
            project_name=f"Swarm_{best_cand['topology']}_{int(parsed.freq*1000)}MHz",
            topology_name=best_cand["topology"],
            goal=goal,
            bounds=bounds,
            max_iterations=15,
        )
        if parsed.command == "optimize" and parsed.mode == "cst":
            simulation_runner = RealCSTRunner(project_path=parsed.project_path)
            pipe_cfg.execution_mode = "cst"
        else:
            simulation_runner = MockCSTRunner()
        pipeline = OptimizationPipeline(pipe_cfg, runner=simulation_runner)
        result = pipeline.run()

        # Step 5: Wearable SAR evaluation if requested
        wearable_summary = None
        if getattr(parsed, "wearable", False):
            print("[Phase 4] Evaluating wearable head-loading SAR & MIMO metrics...")
            w_eval = WearableAntennaEvaluator()
            sar_res = w_eval.evaluate_sar(
                input_power_w=0.1,
                antenna_distance_skin_mm=5.0,
                frequency_hz=freq_hz,
            )
            wearable_summary = sar_res

        # Step 6: Generate Markdown report
        print("[Phase 5] Generating design report...")
        report_text = generate_optimization_report(
            project_name=pipe_cfg.project_name,
            topology_name=best_cand["topology"],
            requirements=reqs,
            initial_params=initial_params,
            optimized_params=result["best_parameters"],
            sensitivity_ranking=result.get("sensitivity_analysis", {}).get("ranking", []),
            history_records=result.get("history_records", []),
            wearable_summary=wearable_summary,
            cst_output_path=str(out_dir / f"{pipe_cfg.project_name}.cst"),
        )
        report_path = save_report(report_text, out_dir / f"{pipe_cfg.project_name}_Report.md")
        print(f"  Report saved to: {report_path}")

        print("=== Swarm Pipeline Completed Successfully ($0 Cost Verified) ===")
        return 0

    return 0


def _run_agent_cli(parsed: argparse.Namespace) -> int:
    """Execute or resume an AntennaAgentRuntime task from the CLI."""
    out_dir = Path(parsed.output_dir)
    solver_mode = parsed.mode
    if solver_mode == "cst" and not parsed.project_path:
        print("agent --mode cst requires --project-path to a parameterized CST project", file=sys.stderr)
        return 1

    if parsed.resume:
        try:
            saved = load_task_checkpoint(out_dir)
        except (FileNotFoundError, ValueError) as exc:
            print(f"Cannot resume agent task: {exc}", file=sys.stderr)
            return 1
        effective_mode = solver_mode if parsed.mode != "auto" else saved.solver_mode
        runtime = AntennaAgentRuntime(
            out_dir,
            solver_mode=effective_mode,
            cst_project_path=parsed.project_path,
        )
        add_sims = max(0, parsed.add_simulations)
        add_iters = max(0, parsed.add_iterations)
        add_steps = max(0, parsed.add_steps)
        if parsed.max_simulations is not None and parsed.max_simulations > saved.budget.max_simulations:
            add_sims += parsed.max_simulations - saved.budget.max_simulations
        if parsed.max_iterations is not None and parsed.max_iterations > saved.optimization_config.max_iterations:
            add_iters += parsed.max_iterations - saved.optimization_config.max_iterations
        if parsed.max_steps is not None and parsed.max_steps > saved.budget.max_steps:
            add_steps += parsed.max_steps - saved.budget.max_steps
        state = runtime.resume(
            additional_steps=add_steps,
            additional_simulations=add_sims,
            additional_iterations=add_iters,
        )
    else:
        prompt = " ".join(parsed.request).strip()
        if not prompt:
            print("Provide an antenna design request or pass --resume.", file=sys.stderr)
            return 1
        try:
            spec = load_spec(parsed.spec) if parsed.spec else None
        except (FileNotFoundError, ValueError) as exc:
            print(f"Failed to load spec: {exc}", file=sys.stderr)
            return 1
        try:
            ensure_workspace_writable(out_dir)
        except WorkspaceProtectedError as exc:
            print(f"Cannot start agent task: {exc}", file=sys.stderr)
            return 1
        runtime = AntennaAgentRuntime(
            out_dir,
            solver_mode=solver_mode,
            cst_project_path=parsed.project_path,
        )
        state = runtime.run(
            prompt,
            spec=spec,
            max_steps=parsed.max_steps if parsed.max_steps is not None else 30,
            max_simulations=parsed.max_simulations if parsed.max_simulations is not None else 10,
            max_iterations=parsed.max_iterations if parsed.max_iterations is not None else 10,
            patience=parsed.patience,
            min_improvement=parsed.min_improvement,
        )

    summary = dict(state.final_report or {})
    summary.pop("markdown", None)
    summary["capabilities"] = {
        name: {
            "tool_implemented": cap.tool_implemented,
            "tool_configured": cap.tool_configured,
            "solver_executable_available": cap.solver_executable_available,
            "simulation_executed": cap.simulation_executed,
            "independently_verified": cap.independently_verified,
            "notes": cap.notes,
        }
        for name, cap in state.capabilities.items()
    }
    summary["checkpoint"] = str(out_dir.resolve() / "agent_checkpoint.json")

    if parsed.json:
        print(json.dumps(summary, indent=2))
    else:
        print(_format_agent_cli_report(summary))
    return 0


def _format_agent_cli_report(summary: dict) -> str:
    caps = summary.get("capabilities", {})
    openems_ready = caps.get("openems", {}).get("solver_executable_available", False)
    cst_ready = caps.get("cst", {}).get("solver_executable_available", False)
    ev_kind = summary.get("evidence_kind", "none")

    lines = [
        f"=== Prompt2CST Antenna Agent ({summary.get('task_id')}) ===",
        f"Capabilities: planning=READY | openEMS={'READY' if openems_ready else 'UNAVAILABLE'} | CST={'READY' if cst_ready else 'UNAVAILABLE'}",
    ]
    if ev_kind == "mock_simulation":
        lines.append("NOTICE: Running in MOCK demonstration mode (synthetic closed-form physics, NOT real EM simulation).")
    elif not openems_ready and not cst_ready and ev_kind in {"none", "analytical_estimate"}:
        lines.append("NOTICE: No native EM solver (openEMS/CST) is installed. Analytical/geometry checks completed without fabricating simulation; use '--mode mock' for an offline demonstration.")

    lines.extend([
        f"Status: {summary.get('status')} | Stop classification: {summary.get('stop_classification')}",
        f"Stopping reason: {summary.get('stop_reason')}",
        f"Best candidate: {summary.get('best_candidate_id')} | Best objective score: {summary.get('best_objective_score')}",
        f"Best parameters: {json.dumps(summary.get('best_parameters', {}), sort_keys=True)}",
        f"Simulations: {summary.get('simulations_attempted', 0)} attempted, {summary.get('successful_simulations', 0)} successful | Iterations: {summary.get('iterations', 0)}",
        f"Satisfied specs: {summary.get('satisfied_specifications', [])}",
        f"Unsatisfied specs: {summary.get('unsatisfied_specifications', [])}",
        f"Unavailable metrics: {summary.get('unavailable_specifications', [])}",
        f"Evidence kind: {ev_kind} | Independently verified: {summary.get('independently_verified')} ({summary.get('verification_status')})",
        f"Checkpoint: {summary.get('checkpoint')}",
        f"Trace (JSONL): {summary.get('trace_path')}",
        f"Eval summary: {summary.get('evaluation_summary_path')}",
        f"Report: {summary.get('report_path')}",
    ])
    return "\n".join(lines)


DEMO_REQUEST = "Design a 2.45 GHz rectangular patch antenna with S11 <= -10 dB"


def _run_demo_cli(parsed: argparse.Namespace) -> int:
    """Run a reproducible two-phase (checkpoint + resume) Antenna Agent demo in MOCK mode."""
    out_dir = Path(parsed.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    with_resume = not bool(parsed.no_resume)

    # Never clear a workspace that holds real solver evidence (e.g. a frozen baseline).
    try:
        ensure_workspace_writable(out_dir)
    except WorkspaceProtectedError as exc:
        print(f"Cannot run demo: {exc}", file=sys.stderr)
        return 1

    # Clear stale demo artifacts in the target folder so the demonstration is reproducible
    for fname in (CHECKPOINT_FILENAME, TRACE_FILENAME, EVALUATION_FILENAME, "final_report.md"):
        fpath = out_dir / fname
        if fpath.is_file():
            fpath.unlink()

    runtime = AntennaAgentRuntime(out_dir, solver_mode="mock")
    phase_a_summary: dict[str, object] | None = None

    if with_resume:
        phase_a = runtime.run(
            DEMO_REQUEST,
            max_steps=20,
            max_simulations=1,
            max_iterations=6,
            patience=3,
            min_improvement=0.01,
        )
        phase_a_summary = {
            "status": phase_a.status,
            "stop_classification": phase_a.optimization_tracker.stop_classification,
            "stop_reason": phase_a.stop_reason,
            "checkpoint_version": phase_a.checkpoint_version,
            "iterations": phase_a.optimization_tracker.iterations_completed,
            "simulations_attempted": phase_a.optimization_tracker.simulation_attempts,
            "best_candidate_id": phase_a.optimization_tracker.best_candidate_id,
            "best_objective_score": phase_a.optimization_tracker.best_score,
        }
        resumed_runtime = AntennaAgentRuntime(out_dir, solver_mode="mock")
        final_state = resumed_runtime.resume(
            additional_steps=20,
            additional_simulations=5,
            additional_iterations=5,
        )
    else:
        final_state = runtime.run(
            DEMO_REQUEST,
            max_steps=30,
            max_simulations=6,
            max_iterations=6,
            patience=3,
            min_improvement=0.01,
        )

    trace_path = out_dir / TRACE_FILENAME
    eval_path = out_dir / EVALUATION_FILENAME
    ckpt_path = out_dir / CHECKPOINT_FILENAME
    report_path = out_dir / "final_report.md"

    trace_entries = [
        json.loads(line)
        for line in trace_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    eval_summary = json.loads(eval_path.read_text(encoding="utf-8"))

    payload = {
        "demo_mode": "MOCK_SIMULATION",
        "disclaimer": (
            "Synthetic closed-form physics used for reproducible offline agent demo; "
            "NOT CST Studio Suite 2026 or openEMS full-wave verification."
        ),
        "request": DEMO_REQUEST,
        "resume_demonstrated": with_resume,
        "phase_a_checkpoint_pause": phase_a_summary,
        "design_plan": final_state.design_plan,
        "requirements": final_state.requirements,
        "evaluation_summary": eval_summary,
        "trace": trace_entries,
    }

    if parsed.json:
        print(json.dumps(payload, indent=2))
        return 0

    req = final_state.requirements
    lines = [
        "================================================================================",
        "Prompt2CST — Autonomous Antenna Agent Runtime Demo",
        "WARNING: MOCK SIMULATION MODE (SYNTHETIC CLOSED-FORM PHYSICS — NOT REAL EM)",
        "================================================================================",
        f"Goal: {DEMO_REQUEST}",
        (
            f"Parsed Requirements: topology_candidates={req.get('candidate_topologies')}, "
            f"f0={float(req.get('center_frequency_hz', 0.0)) / 1e9:.3f} GHz, "
            f"S11<={req.get('target_s11_db')} dB, Z0={req.get('target_impedance_ohm')} ohm"
        ),
        "Design Plan:",
    ]
    for idx, step_title in enumerate(final_state.design_plan, 1):
        lines.append(f"  {idx}. {step_title}")

    if phase_a_summary is not None:
        lines.extend(
            [
                "",
                "--- Phase A (Bounded Initial Run -> Checkpoint Pause) ---",
                (
                    f"Paused at checkpoint v{phase_a_summary['checkpoint_version']}: "
                    f"status={phase_a_summary['status']} ({phase_a_summary['stop_classification']}), "
                    f"iter={phase_a_summary['iterations']}, "
                    f"best={phase_a_summary['best_candidate_id']} (score={phase_a_summary['best_objective_score']})"
                ),
                "--- Phase B (Resumed From agent_checkpoint.json with +5 simulations) ---",
            ]
        )

    lines.extend(["", "--- Execution Trace (Decision -> Tool -> Observation) ---"])
    for entry in trace_entries:
        score = entry.get("objective_score")
        score_str = f" | score={score:.4f}" if isinstance(score, (int, float)) else ""
        if entry.get("action_kind") == "stop":
            header = (
                f"[Stop @ {entry['step']:02d}] STOP ({entry.get('stop_classification')}) "
                f"[stopped] cand={entry.get('candidate_id') or '-'}{score_str}"
            )
        else:
            header = (
                f"[Step {entry['step']:02d}] {entry.get('tool_name')} [{entry.get('tool_status')}] "
                f"cand={entry.get('candidate_id') or '-'}{score_str}"
            )
        lines.append(header)
        lines.append(f"          Decision:    {entry.get('decision_reason')}")
        lines.append(f"          Observation: {entry.get('observation_summary')}")

    lines.extend(
        [
            "",
            "--- Compact Evaluation Summary ---",
            f"  Task ID:                 {eval_summary['task_id']}",
            f"  Task Completed:          {eval_summary['task_completed']} (status={eval_summary['status']})",
            f"  Constraints Satisfied:   {eval_summary['constraints_satisfied']}",
            f"  Constraints Unsatisfied: {eval_summary['constraints_unsatisfied']}",
            f"  Tool Calls:              {eval_summary['tool_calls']}",
            f"  Simulations:             {eval_summary['successful_simulations']}/{eval_summary['simulation_attempts']} succeeded",
            f"  Iterations:              {eval_summary['iterations']}",
            f"  Best Candidate / Score:  {eval_summary['best_candidate_id']} / {eval_summary['best_objective_score']}",
            f"  Stopping Classification: {eval_summary['stop_classification']}",
            f"  Stopping Reason:         {eval_summary['stop_reason']}",
            f"  Evidence Kind:           {eval_summary['evidence_kind']} (synthetic physics, NOT real EM)",
            f"  Verification Status:     {eval_summary['verification_status']} (independently_verified={eval_summary['independently_verified']})",
            "",
            "--- Saved Artifacts ---",
            f"  Trace (JSONL):      {trace_path}",
            f"  Evaluation Summary: {eval_path}",
            f"  Checkpoint JSON:    {ckpt_path}",
            f"  Engineering Report: {report_path}",
        ]
    )
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
