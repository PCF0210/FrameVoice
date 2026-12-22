"""子进程运行一份识别任务，供崩溃恢复测试直接 kill 进程。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from framevoice.core.checkpoints import CheckpointRepository  # noqa: E402
from framevoice.core.media import resolve_tools  # noqa: E402
from framevoice.core.pipeline import TranscriptionPipeline  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--work-root", required=True)
    parser.add_argument("--endpoint", required=True)
    args = parser.parse_args()
    repo = CheckpointRepository(args.db)
    repo.ensure_schema()
    pipeline = TranscriptionPipeline(
        repo, resolve_tools(), work_root=args.work_root,
        retry_base_delay=0.0, retry_max_delay=0.0, retry_jitter=False,
        sleep_fn=lambda _: None,
    )
    outcome = pipeline.process(
        args.job_id, api_key="sk-child-test-only", endpoint=args.endpoint
    )
    print(outcome.status, outcome.error, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
