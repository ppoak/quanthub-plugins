"""Hugging Face Bucket URIs and retryable synchronization."""

from __future__ import annotations

import sys
import time
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SyncTarget:
    name: str
    source: Path
    destination: str
    include: str | None = None


def destination_uri(bucket_id: str, remote_prefix: str, name: str) -> str:
    prefix = remote_prefix.strip("/")
    return f"hf://buckets/{bucket_id}/{prefix}/{name}" if prefix else f"hf://buckets/{bucket_id}/{name}"


def run_sync_target(target: SyncTarget, *, token: str, dry_run: bool, delete_remote_extra: bool, max_retries: int, retry_sleep_seconds: float) -> tuple[int, int]:
    from huggingface_hub import HfApi

    sync = HfApi(token=token).sync_bucket
    for attempt in range(1, max_retries + 1):
        print(f"SYNC_START name={target.name} attempt={attempt}", file=sys.stderr)
        try:
            with redirect_stdout(sys.stderr):
                plan = sync(
                    target.source.as_posix(), target.destination,
                    include=[target.include] if target.include else None,
                    dry_run=dry_run, delete=delete_remote_extra,
                )
        except Exception as exc:
            print(f"SYNC_FAIL name={target.name} attempt={attempt} error={type(exc).__name__}", file=sys.stderr)
            if attempt == max_retries:
                raise RuntimeError(f"Bucket sync failed: {target.name}") from None
            time.sleep(retry_sleep_seconds)
            continue
        summary = plan.summary()
        return int(summary["uploads"]), int(summary["deletes"])
    raise ValueError("max_retries must be positive")
