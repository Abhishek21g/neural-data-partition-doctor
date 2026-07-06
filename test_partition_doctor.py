import json
import subprocess
import sys
from pathlib import Path

import partition_doctor as pd


def test_plan_small_partition():
    manifest = json.loads(
        (Path(__file__).parent / "examples" / "small_partition.json").read_text()
    )
    plan = pd.plan_partition(
        partition=manifest["partition"],
        files=manifest["files"],
        schema=manifest["schema"],
    )
    assert plan.file_count == 3
    assert plan.estimated_rows == 150000
    assert plan.use_batching is False


def test_plan_large_file_count_recommends_batching():
    files = [
        {"path": f"part-{i:04d}.parquet", "num_rows": 1000} for i in range(100)
    ]
    plan = pd.plan_partition(
        partition={"implant_id": 1},
        files=files,
        schema={"implant_id": "int64", "value": "float32"},
        memory_threshold_files=64,
    )
    assert plan.use_batching is True
    assert plan.recommended_batch_size == 32
    assert any("use_batching" in w for w in plan.warnings)


def test_cli_doctor_ok():
    manifest = Path(__file__).parent / "examples" / "small_partition.json"
    result = subprocess.run(
        [sys.executable, "partition_doctor.py", "doctor", str(manifest)],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "partition-doctor: ok" in result.stdout
