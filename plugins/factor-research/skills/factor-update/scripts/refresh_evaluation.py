"""Refresh production evaluation artifacts for Factor Update.

This is an internal update-stage entry point.  It calls the Evaluate engine
API directly instead of routing production updates through Evaluate's CLI.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True

EVALUATE_SCRIPTS = Path(__file__).resolve().parents[2] / "factor-evaluate" / "scripts"
sys.path.insert(0, EVALUATE_SCRIPTS.as_posix())

from core.package import refresh_evaluations  # type: ignore[import-not-found]  # noqa: E402
from core.shared import EvaluationSettings  # type: ignore[import-not-found]  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--factor-package", required=True)
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--data-root")
    parser.add_argument("--factor-zoo-root")
    parser.add_argument("--storage-factor-name")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--threads", type=int, required=True)
    parser.add_argument("--memory-limit", required=True)
    parser.add_argument("--temp-directory", required=True)
    parser.add_argument("--end", required=True)
    args = parser.parse_args()

    root = Path(args.project_root).resolve()
    settings = EvaluationSettings.from_project_root(root)
    refresh_evaluations(
        factor_name=args.factor_package,
        project_root=root,
        data_root=args.data_root,
        storage_factor_name=args.storage_factor_name,
        output_root=args.output_dir,
        factor_zoo_root=args.factor_zoo_root,
        threads=args.threads,
        memory_limit=args.memory_limit,
        temp_directory=args.temp_directory,
        end=args.end,
        settings=settings,
        # The update path is the only caller of the incremental engine.  The
        # empty mapping means "inherit the saved configuration" without
        # accepting parameter overrides from the public update CLI.
        daily_parameters={},
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
