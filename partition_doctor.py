#!/usr/bin/env python3
"""Neural Data Partition Doctor — partition fetch planning for large neural datasets."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


DEFAULT_BATCH_SIZE = 32
MEMORY_WARN_FILE_COUNT = 64
BYTES_PER_ROW_ESTIMATE = 128


@dataclass
class PartitionPlan:
    partition: dict[str, Any]
    file_count: int
    estimated_rows: int
    estimated_bytes: int
    peak_memory_all_at_once_bytes: int
    recommended_batch_size: int
    use_batching: bool
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_row_bytes(schema: dict[str, str]) -> int:
    type_sizes = {
        "int64": 8,
        "int32": 4,
        "float64": 8,
        "float32": 4,
        "string": 64,
        "large_string": 128,
    }
    return sum(type_sizes.get(dtype, BYTES_PER_ROW_ESTIMATE) for dtype in schema.values())


def plan_partition(
    *,
    partition: dict[str, Any],
    files: list[dict[str, Any]],
    schema: dict[str, str],
    batch_size: int = DEFAULT_BATCH_SIZE,
    memory_threshold_files: int = MEMORY_WARN_FILE_COUNT,
) -> PartitionPlan:
    file_count = len(files)
    estimated_rows = sum(int(f.get("num_rows", 0)) for f in files)
    row_bytes = estimate_row_bytes(schema)
    estimated_bytes = estimated_rows * row_bytes
    peak_memory = estimated_bytes if file_count else 0
    use_batching = file_count > memory_threshold_files
    recommended_batch = batch_size if use_batching else file_count or batch_size

    warnings: list[str] = []
    if file_count == 0:
        warnings.append("No files matched partition — empty read expected.")
    if use_batching:
        warnings.append(
            f"{file_count} files exceeds threshold ({memory_threshold_files}); "
            "enable use_batching in fetch_df_by_partition (datarepo#49)."
        )
    if estimated_bytes > 512 * 1024 * 1024:
        warnings.append(
            f"Estimated partition size ~{estimated_bytes / (1024**2):.0f} MiB — "
            "consider narrower partition filters or batching."
        )

    return PartitionPlan(
        partition=partition,
        file_count=file_count,
        estimated_rows=estimated_rows,
        estimated_bytes=estimated_bytes,
        peak_memory_all_at_once_bytes=peak_memory,
        recommended_batch_size=recommended_batch,
        use_batching=use_batching,
        warnings=warnings,
    )


def load_manifest(path: Path) -> dict[str, Any]:
    with path.open() as f:
        return json.load(f)


def cmd_plan(args: argparse.Namespace) -> int:
    manifest = load_manifest(Path(args.manifest))
    plan = plan_partition(
        partition=manifest.get("partition", {}),
        files=manifest.get("files", []),
        schema=manifest.get("schema", {}),
        batch_size=args.batch_size,
        memory_threshold_files=args.file_threshold,
    )
    print(json.dumps(plan.to_dict(), indent=2))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    manifest = load_manifest(Path(args.manifest))
    plan = plan_partition(
        partition=manifest.get("partition", {}),
        files=manifest.get("files", []),
        schema=manifest.get("schema", {}),
        batch_size=args.batch_size,
    )

    status = "ok" if not plan.warnings else "warn"
    print(f"partition-doctor: {status}")
    print(f"  files: {plan.file_count}")
    print(f"  estimated_rows: {plan.estimated_rows}")
    print(f"  peak_memory_all_at_once: {plan.peak_memory_all_at_once_bytes} bytes")
    print(f"  use_batching: {plan.use_batching}")
    print(f"  recommended_batch_size: {plan.recommended_batch_size}")
    for warning in plan.warnings:
        print(f"  ! {warning}")

    if args.schema_version:
        print(f"  schema_version: {args.schema_version} (bind via DeltalakeTable.at_version)")

    return 1 if status == "warn" and args.strict else 0


def cmd_report(args: argparse.Namespace) -> int:
    manifest = load_manifest(Path(args.manifest))
    plan = plan_partition(
        partition=manifest.get("partition", {}),
        files=manifest.get("files", []),
        schema=manifest.get("schema", {}),
        batch_size=args.batch_size,
    )
    report = {
        "tool": "neural-data-partition-doctor",
        "version": "0.1.0",
        "plan": plan.to_dict(),
        "recommendations": {
            "fetch_df_by_partition": {
                "use_batching": plan.use_batching,
                "batch_size": plan.recommended_batch_size,
            },
            "deltalake_table": {
                "schema_version": args.schema_version,
            },
        },
    }
    out = Path(args.output) if args.output else Path("partition-report.json")
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Wrote {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate partition fetch plans and recommend batching for neural datasets."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    plan_p = sub.add_parser("plan", help="JSON plan for a partition manifest")
    plan_p.add_argument("manifest", help="JSON manifest with partition, files, schema")
    plan_p.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    plan_p.add_argument("--file-threshold", type=int, default=MEMORY_WARN_FILE_COUNT)
    plan_p.set_defaults(func=cmd_plan)

    doctor_p = sub.add_parser("doctor", help="Human-readable partition health check")
    doctor_p.add_argument("manifest", help="JSON manifest with partition, files, schema")
    doctor_p.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    doctor_p.add_argument("--schema-version", help="Optional schema version label (v1, v2)")
    doctor_p.add_argument("--strict", action="store_true", help="Exit 1 on warnings")
    doctor_p.set_defaults(func=cmd_doctor)

    report_p = sub.add_parser("report", help="Write machine-readable receipt JSON")
    report_p.add_argument("manifest", help="JSON manifest with partition, files, schema")
    report_p.add_argument("-o", "--output", help="Output path (default: partition-report.json)")
    report_p.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    report_p.add_argument("--schema-version", help="Optional schema version label")
    report_p.set_defaults(func=cmd_report)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
