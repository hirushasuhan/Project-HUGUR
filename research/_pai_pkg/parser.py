"""CLI argument parser construction for ``research.pai``."""

from __future__ import annotations

import argparse
import os

from research._pai_pkg.runtime import get_cli_version
from research.cli_server import register_lifecycle_subparsers


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    resolved_prog = prog or os.environ.get("HUGUR_CLI_PROG") or "hugur"
    desc = "HUGUR CLI - Privacy-First Local Assistant CLI"
    parser = argparse.ArgumentParser(
        prog=resolved_prog,
        description=desc,
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {get_cli_version()}",
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Available subcommands")
    from research.skill_imports import add_parser

    add_parser(subparsers)

    # doctor
    p_doc = subparsers.add_parser(
        "doctor",
        help="Hardware diagnostics, safety boundaries, and command smoke tests",
    )
    p_doc.add_argument(
        "--json", action="store_true", help="Output diagnostics in JSON format"
    )
    p_doc.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Skip command smoke tests during diagnostics",
    )
    p_doc.add_argument(
        "--clear-shadow",
        "--reset-shadow",
        dest="clear_shadow",
        action="store_true",
        help="Archive and reset persistent shadow discrepancy telemetry log",
    )
    p_doc.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help="Confirm archiving shadow log (invalidates active evaluation window)",
    )

    # clear-shadow
    p_clear = subparsers.add_parser(
        "clear-shadow",
        help="Archive and reset persistent shadow discrepancy telemetry log",
    )
    p_clear.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help="Confirm archiving shadow log (invalidates active evaluation window)",
    )

    # calibrate
    p_cal = subparsers.add_parser(
        "calibrate", help="Empirical 5-run cold RAM & latency calibration"
    )
    p_cal.add_argument(
        "--model",
        type=str,
        help="Specific model to calibrate (default: all installed candidates)",
    )
    p_cal.add_argument(
        "--runs", type=int, default=5, help="Number of cold runs (default: 5)"
    )

    # models
    p_models = subparsers.add_parser("models", help="Model catalog management")
    p_models_sub = p_models.add_subparsers(dest="models_action", help="Models action")
    p_models_list = p_models_sub.add_parser("list", help="List candidate models")
    p_models_list.add_argument(
        "--json", action="store_true", help="Output in JSON format"
    )

    # Bridge-backed server & model lifecycle commands (server, load, unload, ps, ls, get, log)

    register_lifecycle_subparsers(subparsers)

    # route
    p_route = subparsers.add_parser("route", help="Adaptive Model Router CLI")
    p_route.add_argument(
        "command_name",
        type=str,
        help="Command name (code, analyze, docs, forecast, web, chat)",
    )
    p_route.add_argument(
        "--prompt",
        type=str,
        default=None,
        help="Optional user prompt text to evaluate Singlish/Sinhala quality gate (M7)",
    )
    p_route.add_argument(
        "--explain-route",
        action="store_true",
        help="Print full routing explanation report",
    )
    p_route.add_argument(
        "--json", action="store_true", help="Output route decision in JSON format"
    )
    p_route.add_argument(
        "--gemma4-opt-in",
        action="store_true",
        help="Explicit owner opt-in for Gemma 4B",
    )

    # code (M2b verify loop)
    p_code = subparsers.add_parser(
        "code",
        help="Sandbox-gated code generation against model-written tests and spec examples (M2b)",
    )
    p_code.add_argument("task", nargs="?", default="", help="Coding task prompt")
    p_code.add_argument(
        "--tests",
        type=str,
        help="User-supplied test file (takes priority over model-written tests)",
    )
    p_code.add_argument(
        "--allow-weak-tests",
        action="store_true",
        help="Permit user-supplied tests that pass one or more stubs in the stub family",
    )
    p_code.add_argument(
        "--allow-unverified",
        action="store_true",
        help="Stage rejected candidate code to solution.unverified.py with explicit UNVERIFIED label (default: False)",
    )
    p_code.add_argument(
        "--out",
        type=str,
        help="Output staging directory (required for artifact generation)",
    )
    p_code.add_argument(
        "--model", type=str, default=None, help="Explicit candidate model override"
    )
    p_code.add_argument(
        "--max-repairs",
        type=int,
        default=3,
        help="Maximum repair iterations (1..5, default: 3)",
    )
    p_code.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Timeout in seconds per execution (default: 10.0)",
    )
    p_code.add_argument(
        "--memory-mb",
        type=float,
        default=512.0,
        help="Memory ceiling in MB (default: 512.0)",
    )
    p_code.add_argument(
        "--overwrite",
        action="store_true",
        help="Permit overwriting existing files in --out",
    )
    p_code.add_argument(
        "--temperature",
        type=float,
        default=None,
        help="Generation temperature (e.g. 0.0)",
    )
    p_code.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Generation seed for determinism (e.g. 42)",
    )
    p_code.add_argument(
        "--model-timeout",
        type=float,
        default=None,
        help="Model generation HTTP request timeout in seconds",
    )
    p_code.add_argument(
        "--json",
        action="store_true",
        help="Output execution diagnostics in JSON format",
    )

    # M3 Codebase Analysis
    p_analyze = subparsers.add_parser(
        "analyze",
        help="Safe codebase folder structure, dependency and risk analysis (M3)",
    )
    p_analyze.add_argument("folder", type=str, help="Target codebase folder path")
    p_analyze.add_argument(
        "--question",
        type=str,
        default=None,
        help="Targeted question about the codebase",
    )
    p_analyze.add_argument(
        "--include-junk",
        action="store_true",
        help="Include junk/build directories (default: False)",
    )
    p_analyze.add_argument(
        "--max-files", type=int, default=None, help="Maximum number of files to ingest"
    )
    p_analyze.add_argument(
        "--max-bytes", type=int, default=None, help="Maximum total bytes to ingest"
    )
    p_analyze.add_argument(
        "--model", type=str, default=None, help="Candidate model name override"
    )
    p_analyze.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Generation temperature (default: 0.0)",
    )
    p_analyze.add_argument(
        "--seed", type=int, default=42, help="Generation seed (default: 42)"
    )
    p_analyze.add_argument(
        "--model-timeout",
        type=float,
        default=None,
        help="Model generation HTTP request timeout in seconds",
    )
    p_analyze.add_argument(
        "--json", action="store_true", help="Output analysis in JSON format"
    )

    # M4 Document Analysis
    p_docs = subparsers.add_parser(
        "docs",
        help="Safe document analysis and extraction for txt, md, and csv files (M4)",
    )
    p_docs.add_argument(
        "file", type=str, help="Target document file path (.txt, .md, .csv)"
    )
    p_docs.add_argument(
        "--question",
        type=str,
        default=None,
        help="Targeted question about the document",
    )
    p_docs.add_argument(
        "--extract-table",
        action="store_true",
        help="Extract tabular data from document",
    )
    p_docs.add_argument(
        "--export",
        type=str,
        default=None,
        help="Export extracted table to file (formula-escaped if CSV)",
    )
    p_docs.add_argument(
        "--overwrite",
        action="store_true",
        help="Permit overwriting existing file in --export (cannot overwrite input document)",
    )
    p_docs.add_argument(
        "--sample-size",
        type=int,
        default=100,
        help="Maximum rows to sample for large CSV files (default: 100)",
    )
    p_docs.add_argument(
        "--sampling-method",
        type=str,
        default="head",
        choices=["head", "random_seed"],
        help="Sampling method for large CSV (head or random_seed)",
    )
    p_docs.add_argument(
        "--model", type=str, default=None, help="Candidate model name override"
    )
    p_docs.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Generation temperature (default: 0.0)",
    )
    p_docs.add_argument(
        "--seed", type=int, default=42, help="Generation seed (default: 42)"
    )
    p_docs.add_argument(
        "--model-timeout",
        type=float,
        default=None,
        help="Model generation HTTP request timeout in seconds",
    )
    p_docs.add_argument(
        "--json", action="store_true", help="Output analysis in JSON format"
    )

    # M5 Time-Series Forecasting
    p_forecast = subparsers.add_parser(
        "forecast",
        help="Deterministic time-series forecasting with backtesting and uncertainty intervals (M5)",
    )
    p_forecast.add_argument("file", type=str, help="Target time-series CSV file path")
    p_forecast.add_argument(
        "--horizon", type=int, default=5, help="Forecast horizon steps (default: 5)"
    )
    p_forecast.add_argument(
        "--date-col",
        type=str,
        default=None,
        help="Name of date/timestamp column (optional, auto-detected)",
    )
    p_forecast.add_argument(
        "--value-col",
        type=str,
        default=None,
        help="Name of numeric target column (optional, auto-detected)",
    )
    p_forecast.add_argument(
        "--question",
        type=str,
        default=None,
        help="Optional question about the forecast (answered in the user's language)",
    )
    p_forecast.add_argument(
        "--model",
        type=str,
        default=None,
        help="Candidate model name override for optional forecast question",
    )
    p_forecast.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Generation temperature (default: 0.0)",
    )
    p_forecast.add_argument(
        "--seed", type=int, default=42, help="Generation seed (default: 42)"
    )
    p_forecast.add_argument(
        "--model-timeout",
        type=float,
        default=None,
        help="Model generation HTTP request timeout in seconds",
    )
    p_forecast.add_argument(
        "--json", action="store_true", help="Output forecast report in JSON format"
    )

    # M7 General & Bilingual Assistant Chat
    p_chat = subparsers.add_parser(
        "chat",
        help="General and bilingual (Singlish/Sinhala/English) assistant chat (M7)",
    )
    p_chat.add_argument(
        "--answer-profile", choices=("chat", "grounded", "research"), default="chat"
    )
    p_chat.add_argument(
        "prompt",
        type=str,
        help="User message or question (English, Singlish, or Sinhala)",
    )
    p_chat.add_argument(
        "--model", type=str, default=None, help="Candidate model name override"
    )
    p_chat.add_argument(
        "--gemma4-opt-in",
        action="store_true",
        help="Explicit owner opt-in for Gemma 4B",
    )
    p_chat.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Generation temperature (default: 0.0)",
    )
    p_chat.add_argument(
        "--seed", type=int, default=42, help="Generation seed (default: 42)"
    )
    p_chat.add_argument(
        "--model-timeout",
        type=float,
        default=None,
        help="Model generation HTTP request timeout in seconds",
    )
    p_chat.add_argument(
        "--json",
        action="store_true",
        help="Output chat response and routing metadata in JSON format",
    )

    # setup (Milestone P6)
    p_setup = subparsers.add_parser(
        "setup", help="Hardware survey, model fit analysis, and setup engine"
    )
    p_setup.add_argument(
        "--survey-only",
        action="store_true",
        help="Run local hardware survey and output JSON",
    )
    p_setup.add_argument("--catalog", default=None, help="Path to signed catalog.json")
    p_setup.add_argument(
        "--min-catalog-version",
        type=int,
        default=1,
        help="Minimum acceptable catalog version",
    )
    p_setup.add_argument(
        "--progress-json",
        action="store_true",
        help="Emit Appendix C NDJSON progress events",
    )
    p_setup.add_argument(
        "--probe-ollama",
        action="store_true",
        help="Check if Ollama daemon is reachable",
    )
    p_setup.add_argument(
        "--model-drive",
        default=None,
        help="Custom target directory for disk space survey",
    )
    p_setup.add_argument(
        "--pull-model",
        default=None,
        help="Download a specific model ID via Ollama pull API",
    )
    p_setup.add_argument(
        "--pull-preselected",
        action="store_true",
        help="Download preselected models from catalog",
    )
    p_setup.add_argument(
        "--allow-unverified-model",
        action="store_true",
        help="Explicit confirmation to pull models not present in signed catalog",
    )

    # Auto-Memory CLI
    p_mem = subparsers.add_parser(
        "memory",
        help="Persistent categorized auto-memory management (user, feedback, project, reference)",
    )
    p_mem.add_argument(
        "memory_action",
        choices=["list", "set", "delete", "clear"],
        nargs="?",
        default="list",
        help="Memory action",
    )
    p_mem.add_argument(
        "--type",
        choices=["user", "feedback", "project", "reference"],
        default=None,
        help="Memory category",
    )
    p_mem.add_argument("--key", type=str, default="", help="Memory key name")
    p_mem.add_argument("--content", type=str, default="", help="Memory text content")
    p_mem.add_argument("--json", action="store_true", help="Output in JSON format")

    # Writing Voice / Stylometry CLI
    p_voice = subparsers.add_parser(
        "voice", help="Personalized writing voice profiling and stylometry engine"
    )
    p_voice.add_argument(
        "voice_action",
        choices=["show", "setup"],
        nargs="?",
        default="show",
        help="Voice action",
    )
    p_voice.add_argument(
        "--dir",
        type=str,
        default=None,
        help="Directory containing user writing samples (.txt)",
    )
    p_voice.add_argument(
        "--text", type=str, default=None, help="Direct writing sample text"
    )
    p_voice.add_argument(
        "--json", action="store_true", help="Output profile in JSON format"
    )

    # Cowork Workstation CLI
    p_cowork = subparsers.add_parser(
        "cowork",
        help="HUGUR Cowork collaborative task orchestrator and connected folders",
    )
    p_cowork.add_argument(
        "cowork_action",
        choices=["list", "new", "folders", "mount"],
        nargs="?",
        default="list",
        help="Cowork action",
    )
    p_cowork.add_argument("--title", type=str, default="Task", help="Task title")
    p_cowork.add_argument(
        "--goal", type=str, default="", help="Task goal / instructions"
    )
    p_cowork.add_argument(
        "--folder", type=str, default="", help="Workspace folder path"
    )
    p_cowork.add_argument(
        "--name", type=str, default="", help="Connected folder friendly name"
    )
    p_cowork.add_argument("--json", action="store_true", help="Output in JSON format")

    # Model Council CLI (Perplexity Model Council Pattern)
    p_council = subparsers.add_parser(
        "council",
        help="HUGUR Model Council multi-model deliberation & consensus synthesis",
    )
    p_council.add_argument(
        "prompt", type=str, help="Research or architectural decision prompt"
    )
    p_council.add_argument(
        "--models",
        type=str,
        default="",
        help="Comma-separated model names (e.g. qwen3.5:4b,llama3.2:3b)",
    )
    p_council.add_argument("--json", action="store_true", help="Output in JSON format")

    # Cloud AI & Universal Free LLM Pool CLI
    p_cloud = subparsers.add_parser(
        "cloud", help="HUGUR Universal Cloud AI & Free LLM Pool Management"
    )
    p_cloud.add_argument(
        "cloud_action",
        choices=["status", "list", "set-key", "remove-key", "test", "model"],
        nargs="?",
        default="status",
        help="Cloud action",
    )
    p_cloud.add_argument(
        "--provider",
        type=str,
        default="",
        help="Cloud provider (e.g. gemini, groq, cerebras, openrouter)",
    )
    p_cloud.add_argument("--key", type=str, default="", help="API key to add or remove")
    p_cloud.add_argument(
        "--model", type=str, default="", help="Model name to activate or test"
    )
    p_cloud.add_argument("--json", action="store_true", help="Output in JSON format")

    # Deferred execution commands (M6+)
    for deferred in ("generate",):
        p_def = subparsers.add_parser(
            deferred, help=f"Direct {deferred} execution (deferred to M6+)"
        )
        p_def.add_argument("args", nargs="*", help="Arguments")

    return parser
