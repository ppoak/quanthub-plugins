"""Coordinate bounded factor evaluation across state, compute, and result modules."""

from __future__ import annotations

from dataclasses import replace
from itertools import groupby
from time import monotonic


from .coverage import EvaluationCoverage
from .compute import _EvaluationComputeMixin
from factor_protocol import resolve_artifacts_root, resolve_data_root
from .results import _EvaluationResultsMixin
from .shared import (
    CORRELATION_COLUMNS,
    DEFAULT_EVALUATION_BEGIN,
    DEFAULT_NEUTRALIZATION_INDUSTRY_LEVEL,
    DEFAULT_ROLLING_MEAN_DAYS,
    DEFAULT_TRAIN_END,
    DEFAULT_VALIDATION_END,
    EVALUATION_FILES,
    EVALUATION_VARIANTS,
    IC_COLUMNS,
    RETURNS_COLUMNS,
    SINGLE_COLUMN_DATE_BATCH_DAYS,
    Any,
    EvaluationConfig,
    EvaluationSettings,
    FactorPath,
    FactorStorage,
    Path,
    Sequence,
    _ColumnState,
    _chunks,
    _is_oom,
    print_progress,
    replace_column_directory,
    shutil,
    validate_identifier,
    write_config,
)
from .state import _EvaluationStateMixin

class _EvaluationEngine(
    _EvaluationStateMixin, _EvaluationComputeMixin, _EvaluationResultsMixin
):
    def __init__(
        self,
        *,
        storage: FactorStorage,
        cfg: EvaluationConfig,
        project_root: Path,
        factor_source: str,
        factor_columns: Sequence[str],
        reference_factors: Sequence[str],
    ) -> None:
        self.storage = storage
        self.cfg = cfg
        self.tasks = cfg.tasks
        self.settings = cfg.settings or EvaluationSettings()
        self.project_root = project_root
        self.factor_source = validate_identifier(factor_source, "factor_source")
        self.input = (
            cfg.factor_data.as_posix() if cfg.factor_data is not None
            else cfg.storage_factor_name if cfg.storage_factor_name != cfg.factor_name
            else None
        )
        self.factor_columns = tuple(
            validate_identifier(column, "factor_column") for column in factor_columns
        )
        self.reference_factors = tuple(
            dict.fromkeys(FactorPath.parse(value).label for value in reference_factors)
        )
        self.data_root = Path(cfg.data_root)
        if not self.data_root.is_absolute():
            self.data_root = project_root / self.data_root
        self.output_root = resolve_artifacts_root(project_root=project_root, artifacts_root=cfg.output_dir)
        if cfg.factor_name is not None:
            self.output_root = self.output_root / cfg.factor_name
        self.coverage = EvaluationCoverage(storage, cfg.begin, cfg.end, cfg.execution_lag_days, cfg.horizon_days)
        self.factor_range = self.coverage.factor_range
        self.begin = self.coverage.begin
        self.quote_dates = self.coverage.quotes
        self.signal_dates = self.coverage.signals
        self.mature_end = self.coverage.decision_end
        self.settlement_needed = bool({"ic", "portfolio"}.intersection(self.tasks))
        paired = self.coverage.metric_dates("correlation", self.reference_factors) if "correlation" in self.tasks else ()
        self.process_end = max(
            paired[-1] if paired else "",
            self.mature_end if self.settlement_needed else "",
        )
        if self.settlement_needed and not self.mature_end:
            raise ValueError(f"no mature factor signal dates through {self.coverage.market_end}")
        if "portfolio" in self.tasks and not self.begin <= cfg.train_end < cfg.validation_end < self.signal_dates[-1]:
            raise ValueError("evaluation dates must satisfy begin <= train_end < validation_end < last signal date")
        self._calendar_index = {value: index for index, value in enumerate(self.quote_dates)}
        self._anchor_signal_index = next(i for i, day in enumerate(self.quote_dates) if day >= self.begin)
        if self.settlement_needed and self.coverage.requested > self.mature_end:
            print(f"warning: requested evaluation end {self.coverage.requested}; "
                  f"market data through {self.coverage.market_end}, "
                  f"latest fully settled trading date {self.coverage.settled_end}; "
                  f"IC and portfolio bounded by last settled signal {self.mature_end}", flush=True)
        self._states: tuple[_ColumnState, ...] = ()
        self.column_batch_size = self.settings.default_column_batch_size
        self.date_batch_days = self.settings.default_date_batch_days
        # The expensive inputs are materialized only for the active date block.
        # Cleanup after each block bounds the peak panel size on long histories.
        self._factor_batch_relation = "_evaluation_factor_batch"
        self._factor_variants_relation = "_evaluation_factor_variants"
        self._forward_returns_relation = "_evaluation_forward_returns"
        self._active_factor_batch: tuple[str, ...] = ()
        self._reference_specs: tuple[
            tuple[str, tuple[str, ...], tuple[str, ...], tuple[int, ...]], ...
        ] = ()
        self._reference_labels: tuple[tuple[int, str], ...] = ()
        self._reference_correlation_batch_size = (
            self.settings.reference_correlation_batch_size
        )

    def _process_correlation_date_block(self, dates: tuple[str, ...], columns: tuple[str, ...]) -> None:
        """Build signal variants and correlations without reading forward returns."""
        begin, end = dates[0], dates[-1]
        try:
            self._prepare_signal_exposures(begin, end)
            self._create_factor_batch(columns, begin, end)
            self._prepare_factor_variants(columns, process_begin=begin, process_end=end)
            self._drop_temp_relations("_factor_long")
            self._create_factor_variants(columns, context_begin=begin, block_end=end)
            self._prepare_reference_sources(begin, end, materialize=False)
            self._create_reference_block(begin, end)
            self._insert_correlations(begin, end)
        except Exception as exc:
            if not _is_oom(exc) or len(dates) <= 1:
                raise
            self._delete_block_results(dates, columns)
            midpoint = len(dates) // 2
            self._process_correlation_date_block(dates[:midpoint], columns)
            self._process_correlation_date_block(dates[midpoint:], columns)
        finally:
            self._clear_correlation_block()

    def _clear_correlation_block(self) -> None:
        self._drop_temp_relations(
            "_factor_long",
            self._factor_batch_relation,
            self._factor_variants_relation,
            "_evaluation_quotes",
            "_reference_long",
            "_reference_labels",
            *(spec[0] for spec in self._reference_specs),
        )
        self._reference_specs = ()
        self._reference_labels = ()

    def run(self) -> tuple[Path, list[tuple[Path, Path]]]:
        label = f"Evaluate {self.cfg.factor_name or self.cfg.factor_data} [{', '.join(self.factor_columns)}]"
        print(f"{label} | phase=preparing data", flush=True)
        self._states = self._column_states()
        result = self._states[0].output_dir if len(self._states) == 1 else self.output_root
        pending = self._pending_dates()
        has_pending = any(pending.values())
        if not has_pending and all(state.incremental for state in self._states):
            for state in self._states:
                if "validation" in state.config:
                    config = {key: value for key, value in state.config.items() if key != "validation"}
                    write_config(state.output_dir / "config.json", config)
            print(f"{label} | phase=no new eligible dates", flush=True)
            return result, []
        if has_pending:
            self._validate_pending_inputs(pending)
            self._create_calendar()
            self.column_batch_size, self.date_batch_days = self._batch_sizes()
        self._create_stage_tables()
        if has_pending:
            batches = []
            for batch in _chunks(self.factor_columns, self.column_batch_size):
                columns = tuple(batch)
                dates = self._pending_dates(columns)
                settled = set(dates["ic"]) | set(dates["returns"])
                batches.append((columns, sorted(set(dates["correlation"]) | settled), settled))
            started = monotonic()
            completed = 0
            total = sum(len(dates) * len(columns) for columns, dates, _ in batches)
            # Prepare factor variants per date block.  Keeping the complete
            # factor history in one temporary relation makes the rolling and
            # neutralized panels exceed the DuckDB memory limit on long runs.
            for batch_columns, process_dates, settled in batches:
                self._active_factor_batch = batch_columns
                try:
                    # Bound the scan span even if correlation pairs are sparse,
                    # and never send an unsettled date to the settlement path.
                    for (_, settlement_pending), days in groupby(
                        process_dates, key=lambda day: (self._calendar_index[day] // self.date_batch_days, day in settled)
                    ):
                        block = tuple(days)
                        print(f"{label} | dates={block[0]} -> {block[-1]} | "
                              f"columns={', '.join(batch_columns)}", flush=True)
                        if settlement_pending:
                            self._process_factor_date_block(block, batch_columns)
                        else:
                            self._process_correlation_date_block(block, batch_columns)
                        completed += len(block) * len(batch_columns)
                        print_progress(f"{label} date/column progress", completed, total, started)
                finally:
                    self._drop_temp_relations(
                        self._factor_batch_relation,
                        self._factor_variants_relation,
                    )
                    self._active_factor_batch = ()

        print(f"{label} | phase=building curves and checking artifacts", flush=True)
        if "portfolio" in self.tasks:
            self._create_nav_results()
        staged_columns = [
            (self._stage_column(state), state.output_dir)
            for state in self._states
        ]
        return result, staged_columns


def run_evaluation(cfg: EvaluationConfig) -> Path:
    """Evaluate explicit data columns without package discovery or lifecycle checks."""

    project_root = (
        Path(cfg.project_root) if cfg.project_root is not None else Path.cwd()
    )
    settings = cfg.settings or EvaluationSettings.from_project_root(project_root)
    settings.validate()
    cfg = replace(
        cfg,
        settings=settings,
        data_root=resolve_data_root(
            project_root=project_root,
            data_root=cfg.data_root,
        ),
        factor_data=(
            (project_root / cfg.factor_data).resolve()
            if cfg.factor_data is not None else None
        ),
    )
    cfg.validate()
    factor_source = cfg.storage_factor_name or cfg.factor_name or "_factor_data"
    factor_columns = tuple(cfg.factor_columns or ())
    if not factor_columns:
        raise ValueError("core evaluation requires explicit factor_columns")
    reference_factors = tuple(dict.fromkeys(
        FactorPath.parse(value).label for value in cfg.reference_factors or ()
    ))
    if set(cfg.tasks) != {"ic", "portfolio", "correlation"}:
        cfg = replace(cfg, intra_column_workers=1)

    if cfg.intra_column_workers > 1 and set(cfg.tasks) == {"ic", "portfolio", "correlation"}:
        if len(factor_columns) != 1:
            raise ValueError(
                "intra-column parallel evaluation requires exactly one factor column"
            )
        if not cfg.rebuild:
            raise ValueError("intra-column parallel evaluation requires a full rebuild")
        if not reference_factors:
            raise ValueError(
                "intra-column parallel evaluation requires reference factors"
            )
        from .parallel import run_parallel_single_column_evaluation

        return run_parallel_single_column_evaluation(
            cfg=cfg,
            project_root=project_root,
            factor_source=factor_source,
            factor_columns=factor_columns,
            reference_factors=reference_factors,
        )

    data_root = Path(cfg.data_root)
    temp_directory = Path(cfg.temp_directory)
    if not temp_directory.is_absolute():
        temp_directory = project_root / temp_directory
    temp_directory = temp_directory / factor_source
    storage = FactorStorage(
        project_root=project_root,
        data_root=data_root,
        factor_name=factor_source,
        factor_root=cfg.factor_data,
        threads=cfg.threads,
        memory_limit=cfg.memory_limit,
        temp_directory=temp_directory,
        duckdb_settings={"preserve_insertion_order": False},
    )
    try:
        engine = _EvaluationEngine(
            storage=storage,
            cfg=cfg,
            project_root=project_root,
            factor_source=factor_source,
            factor_columns=factor_columns,
            reference_factors=reference_factors,
        )
        result, staged_columns = engine.run()
    except Exception:
        storage.close()
        raise
    storage.close()
    replaced: list[Path] = []
    try:
        print(f"Evaluate {cfg.factor_name or cfg.factor_data} | phase=committing metrics", flush=True)
        for staging, destination in staged_columns:
            replace_column_directory(staging, destination)
            replaced.append(destination)
    except Exception:
        for staging, _ in staged_columns:
            if staging.exists():
                shutil.rmtree(staging)
        raise
    return result


__all__ = [
    "CORRELATION_COLUMNS",
    "DEFAULT_EVALUATION_BEGIN",
    "DEFAULT_NEUTRALIZATION_INDUSTRY_LEVEL",
    "DEFAULT_ROLLING_MEAN_DAYS",
    "DEFAULT_TRAIN_END",
    "DEFAULT_VALIDATION_END",
    "EVALUATION_FILES",
    "EVALUATION_VARIANTS",
    "EvaluationConfig",
    "EvaluationSettings",
    "IC_COLUMNS",
    "RETURNS_COLUMNS",
    "SINGLE_COLUMN_DATE_BATCH_DAYS",
    "run_evaluation",
]
