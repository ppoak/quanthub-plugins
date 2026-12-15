"""Verify evaluation metadata and metric files."""

from __future__ import annotations

import csv
import hashlib
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping

from factor_protocol.artifacts import read_config

EVALUATION_FILES = {
    "ic": "ic.csv",
    "returns": "returns.csv",
    "correlation": "correlation.csv",
}
BLOCKED_RATIO_COLUMNS = (
    "buy_blocked_ratio",
    "sell_blocked_ratio",
    "top_buy_blocked_ratio",
    "top_sell_blocked_ratio",
)
RETURNS_COLUMNS = (
    "date",
    "variant",
    "portfolio_id",
    "layer",
    "gross_return",
    "net_return_5bps",
    "gross_return_nav",
    "net_return_5bps_nav",
    "turnover",
    "holdings",
    "observations",
    "top_gross_return",
    "top_net_return_5bps",
    "top_gross_return_nav",
    "top_net_return_5bps_nav",
    "top_turnover",
    "top_holdings",
    "top_observations",
    *BLOCKED_RATIO_COLUMNS,
)
PORTFOLIO_ACCOUNTING = "computed_signal_v4"
PROGRESS_FILE = "evaluation_progress.json"
PARAMETERS = {
    "begin", "train_end", "validation_end", "horizon_days", "execution_lag_days",
    "price_col", "quantiles", "top_percentile", "rolling_mean_days", "industry_level",
    "direction", "reference_factors", "portfolio_accounting",
}


def evaluation_files(output_dir: Path) -> dict[str, str]:
    """Identify canonical metric files by their contents."""
    result = {}
    for filename in EVALUATION_FILES.values():
        if not (output_dir / filename).is_file():
            continue
        with (output_dir / filename).open("rb") as stream:
            result[filename] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def evaluation_files_match(output_dir: Path, evaluation: Mapping[str, Any]) -> bool:
    expected = evaluation.get("files")
    if not isinstance(expected, Mapping) or set(expected) != set(
        EVALUATION_FILES.values()
    ):
        return False
    try:
        return evaluation_files(output_dir) == expected
    except OSError:
        return False


def progress_digest(directory: Path) -> str:
    with (directory / PROGRESS_FILE).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_progress(directory: Path, config: Mapping[str, Any]) -> dict:
    progress = read_config(directory / PROGRESS_FILE)
    if (not progress or set(progress) != set(config.get("files", {}))
            or progress_digest(directory) != config.get("progress_sha256")):
        raise ValueError(f"evaluation progress changed or is missing: {directory}; rebuild evaluation")
    return progress


def check_evaluation_config(
    column_dir: Path,
    *,
    factor_name: str | None = None,
    project_root: str | Path,
    factor_source: str | None = None,
    factor_data: str | Path | None = None,
) -> dict[str, Any]:
    """Require a consistent, complete metric bundle."""
    config = read_config(column_dir / "config.json")
    factor = config.get("factor")
    if not isinstance(factor, Mapping) or (
        factor.get("name") != factor_name or factor.get("column") != column_dir.name
    ):
        raise ValueError(
            f"evaluation config identifies another factor output: {column_dir}"
        )
    if factor_data is not None:
        expected_input = (Path(project_root) / factor_data).resolve().as_posix()
    else:
        expected_input = factor_source if factor_source != factor_name else None
    if (factor_data is not None or factor_source is not None) and config.get("input") != expected_input:
        raise ValueError(f"evaluation config identifies another input: {column_dir}")
    if not config.get("files"):
        raise ValueError(f"complete evaluation is required: {column_dir}")
    parameters = config.get("parameters")
    if not isinstance(parameters, Mapping) or set(parameters) != PARAMETERS:
        raise ValueError(f"invalid evaluation parameters: {column_dir}")
    if parameters["portfolio_accounting"] != PORTFOLIO_ACCOUNTING:
        raise ValueError(f"portfolio accounting changed: {column_dir}; rebuild evaluation")
    read_progress(column_dir, config)
    if parameters["direction"] not in {"positive", "negative", "auto"}:
        raise ValueError(f"invalid evaluation direction: {column_dir}")
    try:
        begin = date.fromisoformat(parameters["begin"])
        train_end = date.fromisoformat(parameters["train_end"])
        validation_end = date.fromisoformat(parameters["validation_end"])
        datetime.fromisoformat(config["completed_at"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"evaluation dates are incomplete: {column_dir}") from exc
    if not begin <= train_end < validation_end:
        raise ValueError(f"evaluation periods are inconsistent: {column_dir}")
    if not evaluation_files_match(column_dir, config):
        raise ValueError(f"evaluation metric changed or is missing: {column_dir}")

    returns_path = column_dir / EVALUATION_FILES["returns"]
    with returns_path.open(encoding="utf-8", newline="") as stream:
        if tuple(next(csv.reader(stream), ())) != RETURNS_COLUMNS:
            raise ValueError(f"invalid returns.csv columns: {returns_path}")

    return config
