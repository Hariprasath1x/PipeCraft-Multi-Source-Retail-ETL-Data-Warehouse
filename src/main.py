"""Single-command CLI entrypoint for the PipeCraft ETL pipeline."""

from __future__ import annotations

import argparse
import sys

from config.settings import get_settings
from src.pipeline import PipelineRunSummary, run_pipeline
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _print_summary(summary: PipelineRunSummary) -> None:
    """Print a concise, secret-free execution summary to stdout."""
    print("\n=== PipeCraft ETL Run Summary ===")
    print(f"Run ID       : {summary.run_id} ({summary.run_code})")
    print(f"Status       : {summary.status}")
    print(f"Mode         : {summary.mode}")
    print(f"Extracted    : {summary.extracted_counts}")
    print(f"Valid        : {summary.valid_counts}")
    print(f"Rejected     : {summary.rejected_counts}")
    print(f"Staging      : {summary.staging_counts}")
    print(f"Warehouse    : {summary.warehouse_counts}")
    wm_display = {
        k: v.isoformat() if v is not None else None
        for k, v in summary.watermarks.items()
    }
    print(f"Watermarks   : {wm_display}")
    print("=================================\n")


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="python -m src.main",
        description="PipeCraft Multi-Source Retail ETL & Data Warehouse CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Execute the end-to-end ETL pipeline.")
    run_parser.add_argument(
        "--mode",
        choices=["incremental", "full"],
        default="incremental",
        help="Execution mode: incremental (watermark-based) or full (default: incremental).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute the requested command, and return exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run":
        settings = get_settings()
        try:
            summary = run_pipeline(mode=args.mode, settings=settings)
            _print_summary(summary)
            return 0
        except Exception as exc:
            logger.error("PipeCraft CLI run failed: %s", exc)
            print(f"\nERROR: PipeCraft pipeline failed: {exc}", file=sys.stderr)
            return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
