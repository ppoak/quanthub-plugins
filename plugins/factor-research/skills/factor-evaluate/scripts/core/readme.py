"""Render canonical evaluation artifacts into the factor README section 8."""

from __future__ import annotations

import math
import os
import re
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

import duckdb
from .validation import check_package_evaluation as check_evaluation_config
from factor_protocol.readme import set_acceptance
from core.selection import read_selection_rows, selection_details

RESULTS_START_MARKER = "<!-- factor-evaluate:results:start -->"
RESULTS_END_MARKER = "<!-- factor-evaluate:results:end -->"
TABLE_HEADERS = (
    "测试日期",
    "评估区间",
    "因子列",
    "选定变体",
    "方向",
    "训练期平均 IC",
    "验证期 IC IR",
    "测试期 IC 天数",
    "测试期 IC 均值",
    "测试期 IC 标准差",
    "测试期 IC IR",
    "Top 净收益均值",
    "Top 期末净 NAV 均值",
    "Top 换手均值",
    "参考因子平均绝对相关",
    "评估水位",
    "状态",
    "备注",
    "分层买入受限均值",
    "分层卖出受限均值",
    "Top 买入受限均值",
    "Top 卖出受限均值",
)
TABLE_HEADER_LINE = "| " + " | ".join(TABLE_HEADERS) + " |"
TABLE_SEPARATOR = "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|---:|---:|---:|---:|"
STATUS_COLUMN = TABLE_HEADERS.index("状态")
NOTES_COLUMN = TABLE_HEADERS.index("备注")


class IncompleteEvaluationArtifacts(ValueError):
    """Raised when canonical artifacts cannot support a complete README table."""


def _section_bounds(lines: list[str]) -> tuple[int, int]:
    starts: list[tuple[int, int]] = []
    for index, line in enumerate(lines):
        match = re.match(r"^(#{2,3})\s+8[.．、]\s*因子评估\s*$", line.strip())
        if match:
            starts.append((index, len(match.group(1))))
    if len(starts) != 1:
        raise ValueError("factor README must contain exactly one section 8 因子评估")
    start, heading_level = starts[0]
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if (match := re.match(r"^(#+)\s", lines[index]))
            and len(match.group(1)) <= heading_level
        ),
        len(lines),
    )
    return start, end


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _format_number(value: Any) -> str:
    parsed = _number(value)
    return "—" if parsed is None else f"{parsed:.6f}"


def _format_ratio(value: Any) -> str:
    parsed = _number(value)
    return "—" if parsed is None else f"{parsed:.2%}"


def _format_cell(value: Any) -> str:
    text = "—" if value is None else str(value)
    return " ".join(text.replace("|", "/").split()) or "—"


def _local_date(value: str) -> str:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone().date().isoformat()


def _watermark(payload: Mapping[str, Any], column_dir: Path) -> dict[str, str]:
    filenames = {"ic": "ic.csv", "returns": "returns.csv"}
    if payload["parameters"].get("reference_factors"):
        filenames["correlation"] = "correlation.csv"
    dates: dict[str, str] = {}
    with duckdb.connect(":memory:", config={"threads": 1}) as connection:
        for metric, filename in filenames.items():
            row = connection.execute(
                "SELECT MAX(TRY_CAST(date AS DATE)) FROM read_csv_auto(?, header=TRUE)",
                [(column_dir / filename).as_posix()],
            ).fetchone()
            if not row or row[0] is None:
                raise IncompleteEvaluationArtifacts(
                    f"evaluation artifact has no dates: {filename}"
                )
            dates[metric] = row[0].isoformat()
    return dates


def _csv_path(output_root: Path, factor_name: str, column: str, filename: str) -> Path:
    path = output_root / factor_name / column / filename
    if not path.is_file():
        raise IncompleteEvaluationArtifacts(
            f"missing evaluation artifact: {path.as_posix()}"
        )
    return path


def _test_metrics(
    connection: duckdb.DuckDBPyConnection,
    *,
    output_root: Path,
    factor_name: str,
    column: str,
    variant: str | None,
    validation_end: str,
    watermarks: Mapping[str, str],
    has_references: bool,
) -> dict[str, Any]:
    if not variant:
        return {
            "ic_days": None,
            "ic_mean": None,
            "ic_stddev": None,
            "ic_ir": None,
            "top_net_return_mean": None,
            "top_net_nav_mean": None,
            "top_turnover_mean": None,
            "buy_blocked_ratio_mean": None,
            "sell_blocked_ratio_mean": None,
            "top_buy_blocked_ratio_mean": None,
            "top_sell_blocked_ratio_mean": None,
            "mean_abs_correlation": None,
        }

    ic_path = _csv_path(output_root, factor_name, column, "ic.csv")
    ic_row = connection.execute(
        """
        SELECT COUNT(DISTINCT CAST(date AS DATE)), AVG(value), STDDEV_SAMP(value)
        FROM (
            SELECT CAST(date AS DATE) AS date, TRY_CAST(ic AS DOUBLE) AS value
            FROM read_csv_auto(?, header=TRUE)
            WHERE CAST(variant AS VARCHAR) = ?
              AND CAST(date AS DATE) > CAST(? AS DATE)
              AND CAST(date AS DATE) <= CAST(? AS DATE)
        )
        WHERE value IS NOT NULL AND isfinite(value)
        """,
        [ic_path.as_posix(), variant, validation_end, watermarks["ic"]],
    ).fetchone()

    returns_path = _csv_path(output_root, factor_name, column, "returns.csv")
    return_row = connection.execute(
        """
        WITH daily AS (
            SELECT
                CAST(date AS DATE) AS date,
                CAST(portfolio_id AS INTEGER) AS portfolio_id,
                MAX(TRY_CAST(top_net_return_5bps AS DOUBLE)) AS net_return,
                MAX(TRY_CAST(top_net_return_5bps_nav AS DOUBLE)) AS net_nav,
                MAX(TRY_CAST(top_turnover AS DOUBLE)) AS turnover,
                AVG(CAST(buy_blocked_ratio AS DOUBLE)) AS buy_blocked_ratio,
                AVG(CAST(sell_blocked_ratio AS DOUBLE)) AS sell_blocked_ratio,
                MAX(CAST(top_buy_blocked_ratio AS DOUBLE)) AS top_buy_blocked_ratio,
                MAX(CAST(top_sell_blocked_ratio AS DOUBLE)) AS top_sell_blocked_ratio
            FROM read_csv_auto(?, header=TRUE)
            WHERE CAST(variant AS VARCHAR) = ?
              AND CAST(date AS DATE) > CAST(? AS DATE)
              AND CAST(date AS DATE) <= CAST(? AS DATE)
            GROUP BY CAST(date AS DATE), CAST(portfolio_id AS INTEGER)
        ), latest_nav AS (
            SELECT portfolio_id, net_nav
            FROM daily
            WHERE net_nav IS NOT NULL AND isfinite(net_nav)
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY portfolio_id ORDER BY date DESC
            ) = 1
        )
        SELECT
            AVG(net_return) FILTER (WHERE net_return IS NOT NULL AND isfinite(net_return)),
            (SELECT AVG(net_nav) FROM latest_nav),
            AVG(turnover) FILTER (WHERE turnover IS NOT NULL AND isfinite(turnover)),
            AVG(buy_blocked_ratio),
            AVG(sell_blocked_ratio),
            AVG(top_buy_blocked_ratio),
            AVG(top_sell_blocked_ratio)
        FROM daily
        """,
        [returns_path.as_posix(), variant, validation_end, watermarks["returns"]],
    ).fetchone()

    mean_abs_correlation = None
    if has_references:
        correlation_path = _csv_path(
            output_root, factor_name, column, "correlation.csv"
        )
        correlation_row = connection.execute(
            """
            SELECT AVG(ABS(value))
            FROM (
                SELECT TRY_CAST(correlation AS DOUBLE) AS value
                FROM read_csv_auto(?, header=TRUE)
                WHERE CAST(variant AS VARCHAR) = ?
                  AND CAST(date AS DATE) > CAST(? AS DATE)
                  AND CAST(date AS DATE) <= CAST(? AS DATE)
            )
            WHERE value IS NOT NULL AND isfinite(value)
            """,
            [correlation_path.as_posix(), variant, validation_end, watermarks["correlation"]],
        ).fetchone()
        mean_abs_correlation = correlation_row[0] if correlation_row else None

    ic_count = int(ic_row[0] or 0) if ic_row else 0
    ic_mean = ic_row[1] if ic_row else None
    ic_stddev = ic_row[2] if ic_row else None
    ic_ir = (
        float(ic_mean) / float(ic_stddev)
        if _number(ic_mean) is not None and _number(ic_stddev) not in {None, 0.0}
        else None
    )
    return {
        "ic_days": ic_count,
        "ic_mean": ic_mean,
        "ic_stddev": ic_stddev,
        "ic_ir": ic_ir,
        "top_net_return_mean": return_row[0] if return_row else None,
        "top_net_nav_mean": return_row[1] if return_row else None,
        "top_turnover_mean": return_row[2] if return_row else None,
        "buy_blocked_ratio_mean": return_row[3] if return_row else None,
        "sell_blocked_ratio_mean": return_row[4] if return_row else None,
        "top_buy_blocked_ratio_mean": return_row[5] if return_row else None,
        "top_sell_blocked_ratio_mean": return_row[6] if return_row else None,
        "mean_abs_correlation": mean_abs_correlation,
    }


def _render_period_line(parameters: Mapping[str, Any], watermarks: Mapping[str, str]) -> str:
    train_end = parameters["train_end"]
    validation_end = parameters["validation_end"]
    validation_begin = (date.fromisoformat(train_end) + timedelta(days=1)).isoformat()
    test_begin = (date.fromisoformat(validation_end) + timedelta(days=1)).isoformat()
    return (
        f"评估时间划分：本次通过列的训练期 `{parameters['begin']}..{train_end}`；"
        f"验证期 `{validation_begin}..{validation_end}`；"
        f"测试期 IC 至 `{watermarks['ic']}`；组合收益、换手、费用、净值和交易受限比例至 "
        f"`{watermarks['returns']}`；相关性至 "
        f"`{watermarks.get('correlation', '—')}`。"
    )


def _make_row(
    *,
    column: str,
    payload: Mapping[str, Any],
    output_root: Path,
    factor_name: str,
    watermarks: Mapping[str, str],
    validation_end: str,
    connection: duckdb.DuckDBPyConnection,
) -> list[str]:
    parameters = payload["parameters"]
    selection = selection_details(
        read_selection_rows(
            connection,
            _csv_path(output_root, factor_name, column, "ic.csv"),
            column,
            parameters,
            parameters["begin"],
        ),
        column,
    )
    direction = selection.get("direction") or {}
    variant_selection = selection.get("variant") or {}
    selected_variant = variant_selection.get("selected")
    if selected_variant not in {"raw", "neutralized", "rolling_mean"}:
        selected_variant = None
    candidates = variant_selection.get("candidates") or {}
    selected_metrics = candidates.get(selected_variant, {}) if selected_variant else {}
    metrics = _test_metrics(
        connection,
        output_root=output_root,
        factor_name=factor_name,
        column=column,
        variant=selected_variant,
        validation_end=validation_end,
        watermarks=watermarks,
        has_references=bool(parameters.get("reference_factors")),
    )
    interval_begin = parameters["begin"]
    completed_at = payload["completed_at"]
    test_date = _local_date(completed_at)
    cells: list[Any] = [
        test_date,
        f"{interval_begin}..{watermarks['returns']}",
        f"`{column}`",
        f"`{selected_variant}`" if selected_variant else "—",
        str(direction.get("top_side") or "—"),
        _format_number(direction.get("mean_ic")),
        _format_number(selected_metrics.get("ic_ir")),
        metrics["ic_days"] if metrics["ic_days"] is not None else "—",
        _format_number(metrics["ic_mean"]),
        _format_number(metrics["ic_stddev"]),
        _format_number(metrics["ic_ir"]),
        _format_number(metrics["top_net_return_mean"]),
        _format_number(metrics["top_net_nav_mean"]),
        _format_number(metrics["top_turnover_mean"]),
        _format_number(metrics["mean_abs_correlation"]),
        f"IC:{watermarks['ic']}; returns:{watermarks['returns']}; "
        f"correlation:{watermarks.get('correlation', '—')}",
        "complete",
        "规范评估产物",
        _format_ratio(metrics["buy_blocked_ratio_mean"]),
        _format_ratio(metrics["sell_blocked_ratio_mean"]),
        _format_ratio(metrics["top_buy_blocked_ratio_mean"]),
        _format_ratio(metrics["top_sell_blocked_ratio_mean"]),
    ]
    return [_format_cell(value) for value in cells]


def _render_row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(_format_cell(value) for value in cells) + " |"


def _managed_rows(section: list[str]) -> tuple[int, int, list[tuple[str, str]]]:
    starts = [i for i, line in enumerate(section) if line.strip() == RESULTS_START_MARKER]
    ends = [i for i, line in enumerate(section) if line.strip() == RESULTS_END_MARKER]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError("factor README requires one evaluation results block")
    table = [line for line in section[starts[0] + 1:ends[0]] if line.lstrip().startswith("|")]
    rows = []
    for line in table[2:]:  # Skip the header and separator, but keep original data lines verbatim.
        cells = _table_cells(line)
        if len(cells) >= 3 and (column := cells[2].strip("`")) != "<factor_column>":
            rows.append((column, line))
    return starts[0], ends[0], rows


def _require_overview(directory: Path) -> None:
    path = directory / "overview.png"
    if not path.is_file() or not path.stat().st_size:
        raise IncompleteEvaluationArtifacts(f"missing or empty overview: {path.as_posix()}")


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def update_factor_readme(
    *,
    readme_path: Path,
    output_root: Path,
    factor_name: str,
    results: Mapping[str, dict[str, Any] | str],
    declared_columns: Sequence[str],
    project_root: Path,
) -> bool:
    """Merge checked column payloads or their errors, then decide package acceptance."""
    original = readme_path.read_text(encoding="utf-8")
    lines = original.splitlines()
    start, end = _section_bounds(lines)
    first, last, prior_rows = _managed_rows(lines[start:end])
    rows = {}
    package_dir = output_root / factor_name
    errors = []
    parameters = []
    watermarks = []
    with duckdb.connect(":memory:", config={"threads": 1}) as connection:
        for column, result in results.items():
            if isinstance(result, str):
                error = result
            else:
                try:
                    directory = package_dir / column
                    _require_overview(directory)
                    dates = _watermark(result, directory)
                    cells = _make_row(
                        column=column, payload=result, output_root=output_root,
                        factor_name=factor_name, watermarks=dates,
                        validation_end=result["parameters"]["validation_end"], connection=connection,
                    )
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                else:
                    parameters.append(result["parameters"])
                    watermarks.append(dates)
                    rows[column] = _render_row(cells)
                    continue
            cells = ["—"] * len(TABLE_HEADERS)
            cells[0], cells[2] = date.today().isoformat(), f"`{column}`"
            cells[STATUS_COLUMN], cells[NOTES_COLUMN] = "fail", error
            rows[column] = _render_row(cells)
            errors.append(f"{column}: {error}")

    if not parameters:
        period = "评估时间划分：本次所选列均未通过，原因见表格。"
    elif any(value != parameters[0] for value in parameters[1:]):
        period = "评估时间划分：本次所选列的评估区间或参数不一致，请分别查看各列结果。"
        errors.append(f"factor columns have inconsistent evaluation periods or parameters: {factor_name}")
    else:
        dates = {key: min(item[key] for item in watermarks) for key in watermarks[0]}
        period = _render_period_line(parameters[0], dates)

    # Prior rows are evidence for package acceptance, never new column outcomes.
    complete = bool(parameters) and not errors
    if complete:
        prior_cells = {column: _table_cells(line) for column, line in prior_rows}
        for column in declared_columns:
            if column in results:
                continue
            cells = prior_cells.get(column, [])
            if len(cells) != len(TABLE_HEADERS) or cells[STATUS_COLUMN] != "complete":
                complete = False
                break
            try:
                directory = package_dir / column
                _require_overview(directory)
                previous = check_evaluation_config(directory, factor_name=factor_name,
                                                   factor_source=factor_name, project_root=project_root)
            except Exception:  # Invalid unselected artifacts only block package acceptance.
                complete = False
                break
            if previous["parameters"] != parameters[0]:
                complete = False
                break

    merged = []
    for column, line in prior_rows:
        if column not in results:
            merged.append(line)
        elif column in rows:
            merged.append(rows.pop(column))
    merged.extend(rows.values())
    lines[start + first + 1:start + last] = [period, "", TABLE_HEADER_LINE, TABLE_SEPARATOR, *merged]
    updated = set_acceptance("\n".join(lines) + "\n", 7, complete)
    if updated != original:
        _write_atomic(readme_path, updated)
    if errors:
        raise IncompleteEvaluationArtifacts("; ".join(errors))
    return updated != original
