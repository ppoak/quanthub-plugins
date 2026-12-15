from __future__ import annotations

from pathlib import Path
from typing import Mapping, Sequence

from factor_protocol import resolve_artifacts_root

from .check import (
    EVALUATION_FILES,
    PORTFOLIO_ACCOUNTING,
    check_evaluation_config,
    read_progress,
)

from .shared import (
    EVALUATION_VARIANTS,
    Any,
    _ColumnState,
    _parse_memory_bytes,
    _sql_list,
    read_config,
)


class _EvaluationStateMixin:
    def _pending_dates(self, columns: Sequence[str] | None = None) -> dict[str, tuple[str, ...]]:
        states = tuple(state for state in self._states if columns is None or state.factor_column in columns)
        cutoffs = {metric: min(state.cutoffs[metric] for state in states) for metric in EVALUATION_FILES}
        return self.coverage.pending_dates(cutoffs, self.reference_factors)

    def _validate_pending_inputs(self, pending: Mapping[str, Sequence[str]]) -> None:
        end = max((dates[-1] for dates in pending.values() if dates), default="")
        if end:
            self._validate_quote_schema(settled=bool(pending.get("ic") or pending.get("returns")), end=end)
            self.coverage.validate_pending_industry(pending, self.cfg.rolling_mean_days)
            self._validate_industry_schema()

    def _validate_quote_schema(self, *, settled: bool, end: str | None = None) -> None:
        source = self.storage.partition_scan_sql(
            "quotes_day", begin=self.begin, end=self.coverage.market_end if settled else end or self.process_end,
        )
        columns = {
            row[0]
            for row in self.storage.execute(
                f"DESCRIBE SELECT * FROM {source}"
            ).fetchall()
        }
        required = {"date", "code", "close", "total_shares"}
        if settled:
            required.update((self.cfg.price_col, "st", "suspended", "limit_up_post", "limit_down_post"))
            if self.cfg.price_col != "open_post":
                required.add("volume")
        missing = sorted(required - columns)
        if missing:
            raise ValueError(
                "quotes_day is missing required evaluation columns: "
                + ", ".join(missing)
            )

    def _validate_industry_schema(self) -> None:
        source = self.storage._table_scan_source("industry_mapping")
        columns = {
            row[0]
            for row in self.storage.execute(
                f"DESCRIBE SELECT * FROM {source}"
            ).fetchall()
        }
        required = {"date", "code", self.cfg.neutralization_industry_level}
        missing = sorted(required - columns)
        if missing:
            raise ValueError(
                "industry_mapping is missing required evaluation columns: "
                + ", ".join(missing)
            )

    def _semantic_parameters(self) -> dict[str, Any]:
        return {
            "begin": self.begin,
            "portfolio_accounting": PORTFOLIO_ACCOUNTING,
            "horizon_days": self.cfg.horizon_days,
            "execution_lag_days": self.cfg.execution_lag_days,
            "price_col": self.cfg.price_col,
            "quantiles": self.cfg.quantiles,
            "top_percentile": float(self.cfg.top_percentile),
            "rolling_mean_days": self.cfg.rolling_mean_days,
            "industry_level": self.cfg.neutralization_industry_level,
            "direction": self.cfg.direction,
            "train_end": self.cfg.train_end,
            "validation_end": self.cfg.validation_end,
            "reference_factors": list(self.reference_factors),
        }

    def _column_states(self) -> tuple[_ColumnState, ...]:
        states = []
        for column in self.factor_columns:
            destination = self.output_root / column
            # Committing a column replaces the entire directory; never consume a package or dataset.
            if destination.is_symlink() or (destination.is_dir() and any(
                entry.is_symlink() or not entry.is_file() for entry in destination.iterdir()
            )):
                raise ValueError(f"evaluation output is not a flat column directory: {destination}")
            config = read_config(destination / "config.json")
            factor = config.get("factor")
            if factor and (
                factor.get("name") != self.cfg.factor_name
                or factor.get("column") != column
                or config.get("input") != self.input
            ):
                raise ValueError(f"existing results identify another input: {destination}")
            if (self.cfg.factor_name and set(self.tasks) != {"ic", "portfolio", "correlation"}
                    and set(config.get("files", {})) == set(EVALUATION_FILES.values())
                    and self.output_root.resolve() == (
                        resolve_artifacts_root(project_root=self.project_root) / self.cfg.factor_name
                    ).resolve()):
                raise ValueError("single-task evaluation cannot replace a complete package bundle; "
                                 "use --artifacts with a different root")
            selected = {"returns" if task == "portfolio" else task for task in self.tasks}
            if "portfolio" in self.tasks:
                selected.add("ic")
            if not self.reference_factors:
                selected.discard("correlation")
            defaults = {metric: self.begin if metric in selected else "9999-12-31"
                        for metric in EVALUATION_FILES}
            state = _ColumnState(column, destination, config, defaults, False)
            if not self.cfg.rebuild and set(self.tasks) == {"ic", "portfolio", "correlation"}:
                try:
                    state = self._resume_column(state)
                except ValueError as exc:
                    if self.cfg.daily_update:
                        raise ValueError(f"incremental evaluation blocked: {exc}") from exc
            states.append(state)
        return tuple(states)

    def _resume_column(self, state: _ColumnState) -> _ColumnState:
        destination = state.output_dir
        config = check_evaluation_config(
            destination, factor_name=self.cfg.factor_name, factor_source=self.cfg.storage_factor_name,
            factor_data=self.cfg.factor_data, project_root=self.project_root,
        )
        if config["parameters"] != self._semantic_parameters():
            raise ValueError(f"evaluation parameters changed: {destination}; rebuild evaluation")
        if len(self._stored_selection_rows(state)) != len(EVALUATION_VARIANTS):
            raise ValueError(f"existing selection cannot be recovered: {destination}")

        previous = read_progress(destination, config)
        cutoffs = {metric: self.coverage.next_date(previous[filename], metric, self.reference_factors) or "9999-12-31"
                   for metric, filename in EVALUATION_FILES.items()}
        return _ColumnState(state.factor_column, destination, config, cutoffs, True)

    def _create_calendar(self) -> None:
        self.storage.execute(
            """
            CREATE TEMP TABLE _evaluation_calendar (
                date DATE NOT NULL,
                calendar_seq BIGINT NOT NULL,
                factor_computed BOOLEAN NOT NULL
            )
            """
        )
        computed = set(self.signal_dates)
        self.storage.executemany(
            "INSERT INTO _evaluation_calendar VALUES (?, ?, ?)",
            [(day, index + 1, day in computed) for index, day in enumerate(self.quote_dates)],
        )
        self.storage.execute(
            """
            CREATE TEMP TABLE _evaluation_cutoffs (
                factor_column VARCHAR NOT NULL,
                ic DATE NOT NULL,
                returns DATE NOT NULL,
                correlation DATE NOT NULL
            )
            """
        )
        self.storage.executemany(
            "INSERT INTO _evaluation_cutoffs VALUES (?, ?, ?, ?)",
            [
                (state.factor_column, *(state.cutoffs[metric] for metric in EVALUATION_FILES))
                for state in self._states
            ],
        )

    def _turnover_context_begin(self, signal_date: str, columns: Sequence[str]) -> str:
        """Find the last realized positions for each staggered portfolio and layer."""

        if "portfolio" not in self.tasks:
            return signal_date
        columns_sql = _sql_list(self.storage, columns)
        first_signal = self.storage.sql_literal(signal_date)
        row = self.storage.execute(
            f"""
            SELECT MIN(last_date) FROM (
                SELECT MAX(date) AS last_date
                FROM (
                    SELECT factor_column, variant, portfolio_id, layer, date
                    FROM _evaluation_returns
                    WHERE observations > 0
                    UNION ALL
                    SELECT factor_column, variant, portfolio_id, layer, last_date
                    FROM _layer_nav_seed
                ) history
                WHERE factor_column IN ({columns_sql})
                  AND date < CAST({first_signal} AS DATE)
                GROUP BY factor_column, variant, portfolio_id, layer
            ) latest
            """
        ).fetchone()
        return row[0].isoformat() if row[0] is not None else signal_date

    def _factor_context_begin(self, signal_date: str) -> str:
        """Include the complete rolling trading-day window for the first signal."""

        context_index = max(
            self._anchor_signal_index,
            self._calendar_index[signal_date] - self.cfg.rolling_mean_days + 1,
        )
        return self.quote_dates[context_index]

    def _batch_sizes(self) -> tuple[int, int]:
        explicit_columns = self.cfg.column_batch_size
        explicit_dates = self.cfg.date_batch_days
        if explicit_columns is not None and explicit_dates is not None:
            return (
                min(int(explicit_columns), len(self.factor_columns)),
                min(int(explicit_dates), len(self.signal_dates)),
            )
        sample_dates = self.signal_dates[
            : min(self.settings.probe_date_days, len(self.signal_dates))
        ]
        source = self.storage.partition_scan_sql(
            self.factor_source, begin=sample_dates[0], end=sample_dates[-1],
        )
        sample_column = self.storage.identifier(self.factor_columns[0])
        row = self.storage.execute(
            f"""
            SELECT COUNT(*)
            FROM {source}
            WHERE CAST(date AS DATE) >= CAST({self.storage.sql_literal(sample_dates[0])} AS DATE)
              AND CAST(date AS DATE) <= CAST({self.storage.sql_literal(sample_dates[-1])} AS DATE)
              AND isfinite(CAST({sample_column} AS DOUBLE))
            """
        ).fetchone()
        sample_rows = int(row[0]) if row else 0
        rows_per_day = max(sample_rows / max(len(sample_dates), 1), 1.0)
        memory_bytes = _parse_memory_bytes(self.cfg.memory_limit)
        target_bytes = (
            int(memory_bytes * 0.60) if memory_bytes is not None else 2_000_000_000
        )
        column_limit = (
            explicit_columns
            if explicit_columns is not None
            else self.settings.default_column_batch_size
        )
        column_batch = min(int(column_limit), len(self.factor_columns))
        # A ranked candidate row exists in several spillable relations while
        # window functions are active.  Use a deliberately conservative
        # multiplier so the automatic batch stays near 60% of the DuckDB cap
        # after transient sort/hash state is included.
        estimated_row_bytes = 1024
        inferred_dates = max(
            1,
            int(
                target_bytes
                / (rows_per_day * estimated_row_bytes * max(column_batch, 1))
            ),
        )
        # The configured full-history block remains bounded by the inferred
        # memory envelope; an explicit CLI override remains authoritative.
        if explicit_dates is not None:
            # An explicit benchmark/production override is authoritative.
            # The automatic policy remains bounded by the inferred memory
            # envelope, while the block retry path will split an oversized
            # explicit block if DuckDB reports OOM.
            date_batch = min(int(explicit_dates), len(self.signal_dates))
        else:
            requested_date_batch = (
                self.settings.single_column_date_batch_days
                if len(self.factor_columns) == 1
                else self.settings.default_date_batch_days
            )
            date_batch = min(
                requested_date_batch,
                self.settings.default_date_batch_days,
                inferred_dates,
                len(self.signal_dates),
            )
        return max(column_batch, 1), max(date_batch, 1)
