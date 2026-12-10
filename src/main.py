"""Single-command CLI entrypoint for the PipeCraft ETL pipeline."""

from __future__ import annotations

import argparse
import sys

from config.settings import get_settings
from src.db.connection import get_engine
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

    cleanup_parser = subparsers.add_parser(
        "cleanup",
        help="Manage storage lifecycle candidates (dry-run by default).",
    )
    mode_group = cleanup_parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect lifecycle actions without modifying storage or DB (default).",
    )
    mode_group.add_argument(
        "--execute",
        action="store_true",
        help="Execute the selected lifecycle action (quarantine, recover, or purge).",
    )
    op_group = cleanup_parser.add_mutually_exclusive_group()
    op_group.add_argument(
        "--recover",
        action="store_true",
        help="Recover quarantined artifacts back to their original storage keys.",
    )
    op_group.add_argument(
        "--purge",
        action="store_true",
        help="Permanently purge quarantined artifacts past the recovery window.",
    )
    cleanup_parser.add_argument(
        "--key",
        type=str,
        default=None,
        help="Optional original storage key to target during --recover.",
    )
    cleanup_parser.add_argument(
        "--workspace-id",
        type=int,
        default=None,
        help="Restrict lifecycle operation to a single workspace ID.",
    )
    cleanup_parser.add_argument(
        "--page-size",
        type=int,
        default=100,
        help="Bounded storage listing page size (default: 100).",
    )
    cleanup_parser.add_argument(
        "--batch-size",
        type=int,
        default=100,
        help="Bounded DB lookup batch size (default: 100).",
    )
    cleanup_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional maximum number of candidates/items to process.",
    )
    return parser


def _build_cleanup_storage():
    from backend.app.config import StorageSettings
    from backend.app.storage.local import LocalStorageBackend
    from backend.app.storage.s3 import S3StorageBackend

    storage_cfg = StorageSettings.from_env()
    if storage_cfg.storage_backend == "local":
        return LocalStorageBackend(storage_cfg.local_storage_dir)
    return S3StorageBackend(
        bucket_name=storage_cfg.s3_bucket_name,
        region=storage_cfg.s3_region,
        endpoint_url=storage_cfg.s3_endpoint_url,
        prefix=storage_cfg.s3_key_prefix,
    )


def _print_cleanup_dry_run_report(report) -> None:
    """Print a concise, secret-free dry-run discovery summary to stdout."""
    print("\n=== PipeCraft Storage Lifecycle Dry-Run ===")
    print(f"Scanned          : {report.total_scanned}")
    print(f"Protected        : {report.protected_count}")
    print(f"Eligible         : {report.eligible_count}")
    print(f"Skipped          : {report.skipped_count}")
    print(f"Truncated        : {report.truncated}")
    print(f"Classifications  : {report.counts_by_classification}")
    for candidate in report.candidates:
        status_label = "ELIGIBLE" if candidate.eligible_for_action else (
            "PROTECTED" if candidate.protected else "RETAINED"
        )
        print(
            f"- [{status_label}] {candidate.classification.value} | "
            f"key={candidate.storage_key} | reason={candidate.reason}"
            + (f" | skip={candidate.skip_reason}" if candidate.skip_reason else "")
        )
    print("===========================================\n")


def _print_cleanup_execution_report(report) -> None:
    """Print a concise, secret-free lifecycle execution summary to stdout."""
    print("\n=== PipeCraft Storage Lifecycle Execution ===")
    print(f"Execution ID : {report.execution_id}")
    print(f"Action       : {report.action}")
    print(f"Dry Run      : {report.dry_run}")
    print(f"Succeeded    : {report.succeeded_count}")
    print(f"Skipped      : {report.skipped_count}")
    print(f"Failed       : {report.failed_count}")
    for item in report.items:
        target_part = f" -> {item.target_key}" if item.target_key else ""
        print(
            f"- [{item.status}] {item.storage_key}{target_part} | "
            f"ws={item.workspace_id} proj={item.project_id} | {item.reason}"
        )
    print("=============================================\n")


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

    if args.command == "cleanup":
        from backend.app.storage.discovery import LifecycleDiscoveryService
        from backend.app.storage.lifecycle import StorageLifecycleService

        if args.key is not None and not args.recover:
            print("\nERROR: --key is only supported with --recover.", file=sys.stderr)
            return 2

        settings = get_settings()
        dry_run = not args.execute
        try:
            storage = _build_cleanup_storage()
            engine = get_engine(settings=settings, use_test_db=False)
            if not args.recover and not args.purge and dry_run:
                discovery = LifecycleDiscoveryService(storage=storage, engine=engine)
                report = discovery.discover(
                    workspace_id=args.workspace_id,
                    page_size=args.page_size,
                    batch_size=args.batch_size,
                    max_candidates=args.limit,
                )
                _print_cleanup_dry_run_report(report)
                return 0

            lifecycle = StorageLifecycleService(storage=storage, engine=engine)
            if args.recover:
                exec_report = lifecycle.recover(
                    workspace_id=args.workspace_id,
                    original_key=args.key,
                    page_size=args.page_size,
                    max_items=args.limit,
                    dry_run=dry_run,
                )
            elif args.purge:
                exec_report = lifecycle.purge(
                    workspace_id=args.workspace_id,
                    page_size=args.page_size,
                    max_items=args.limit,
                    dry_run=dry_run,
                )
            else:
                exec_report = lifecycle.quarantine(
                    workspace_id=args.workspace_id,
                    page_size=args.page_size,
                    batch_size=args.batch_size,
                    max_items=args.limit,
                    dry_run=dry_run,
                )
            _print_cleanup_execution_report(exec_report)
            return 1 if exec_report.failed_count > 0 else 0
        except Exception as exc:
            logger.error("PipeCraft cleanup failed: %s", exc)
            print(f"\nERROR: PipeCraft cleanup failed: {exc}", file=sys.stderr)
            return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
