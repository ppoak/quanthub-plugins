"""Factor-package orchestration: discovery, validation gate, then generic evaluation."""
from dataclasses import replace
from .engine import EvaluationConfig, EvaluationSettings, run_evaluation
from .shared import (Path, Sequence, Any, FactorPath, resolve_factor_package,
    load_module_from_path, select_factor_columns, resolve_output_root)
from factor_protocol import FactorStorage, resolve_data_root
from factor_protocol.protocol import resolve_factor_columns
from factor_protocol.registry import load_core_factor_references
from .validation import require_validation
from .check import check_evaluation_config

DEFAULT_REFERENCE_FACTOR = "barra_cne5_styles"


def _resolve_reference_factors(
    reference_factors: Sequence[str] | None,
    *,
    project_root: Path,
    factor_zoo_root: str,
) -> tuple[str, ...]:
    if reference_factors:
        return tuple(
            dict.fromkeys(FactorPath.parse(value).label for value in reference_factors)
        )

    package = resolve_factor_package(
        DEFAULT_REFERENCE_FACTOR,
        project_root=project_root,
        factor_zoo_root=factor_zoo_root,
    )
    module = load_module_from_path(
        package.module_path,
        project_root=project_root,
        factor_name=DEFAULT_REFERENCE_FACTOR,
    )
    references = [
        FactorPath(DEFAULT_REFERENCE_FACTOR, column).label
        for column in resolve_factor_columns(module)
    ]
    references.extend(
        load_core_factor_references(
            project_root=project_root,
            factor_zoo_root=factor_zoo_root,
        )
    )
    return tuple(dict.fromkeys(references))


def run_package_evaluation(cfg):
    root = Path(cfg.project_root or Path.cwd())
    source = cfg.storage_factor_name or cfg.factor_name
    package = resolve_factor_package(cfg.factor_name, project_root=root,
        factor_module=cfg.factor_module, factor_zoo_root=cfg.factor_zoo_root)
    module = load_module_from_path(package.module_path, project_root=root, factor_name=cfg.factor_name)
    columns = select_factor_columns(module, cfg.factor_columns)
    with FactorStorage(source, project_root=root, data_root=cfg.data_root,
                       threads=cfg.threads, memory_limit=cfg.memory_limit) as storage:
        market = storage.partition_dates("quotes_day", end=cfg.end)
        if not market:
            raise ValueError(f"no market dates available: {storage.table_root('quotes_day')}")
        factors = storage.partition_dates(source, end=market[-1])
        if not factors:
            raise ValueError(f"factor data is unavailable: {storage.factor_root}")
        end = factors[-1]
    output = resolve_output_root(cfg.output_dir, project_root=root) / cfg.factor_name
    for column in columns:
        require_validation(output / column, end=end)
    references = cfg.reference_factors if cfg.daily_update else _resolve_reference_factors(
        cfg.reference_factors, project_root=root, factor_zoo_root=cfg.factor_zoo_root
    )
    return run_evaluation(replace(cfg, factor_columns=columns, reference_factors=references))


def refresh_evaluations(
    *,
    factor_name: str,
    project_root: str | Path,
    data_root: str | Path | None = None,
    storage_factor_name: str | None = None,
    output_root: str | Path = "artifacts/factor_zoo",
    factor_zoo_root: str | Path | None = None,
    threads: int = 2,
    memory_limit: str | None = "4GB",
    temp_directory: str | Path = ".tmp/factor_evaluation",
    settings: EvaluationSettings | None = None,
) -> list[Path]:
    """Resume a complete package with its saved evaluation parameters."""

    root = Path(project_root)
    settings = settings or EvaluationSettings.from_project_root(root)
    settings.validate()
    resolved_data_root = resolve_data_root(
        project_root=root,
        data_root=data_root,
    )
    factor_source = storage_factor_name or factor_name
    destination = resolve_output_root(output_root, project_root=root) / factor_name
    groups: dict[tuple[Any, ...], list[str]] = {}
    package = resolve_factor_package(
        factor_name,
        project_root=root,
        factor_zoo_root=factor_zoo_root,
    )
    module = load_module_from_path(
        package.module_path,
        project_root=root,
        factor_name=factor_name,
    )
    factor_columns = select_factor_columns(module, None)
    for column in factor_columns:
        column_dir = destination / column
        config = check_evaluation_config(
            column_dir, project_root=root, factor_name=factor_name,
            factor_source=factor_source, require_current=True,
        )
        parameters = config["parameters"]
        references = tuple(
            str(value) for value in parameters.get("reference_factors", ())
        )
        key = (
            parameters.get("begin", settings.begin),
            str(parameters.get("train_end", settings.train_end)),
            str(parameters.get("validation_end", settings.validation_end)),
            int(parameters.get("horizon_days", settings.horizon_days)),
            int(parameters.get("execution_lag_days", settings.execution_lag_days)),
            str(parameters.get("price_col", settings.price_col)),
            int(parameters.get("quantiles", settings.quantiles)),
            float(parameters.get("top_percentile", settings.top_percentile)),
            int(parameters.get("rolling_mean_days", settings.rolling_mean_days)),
            str(
                parameters.get("industry_level", settings.neutralization_industry_level)
            ),
            references,
            str(parameters.get("direction", "auto")),
        )
        groups.setdefault(key, []).append(column)
    results: list[Path] = []
    for key, columns in groups.items():
        (
            begin,
            train_end,
            validation_end,
            horizon,
            lag,
            price,
            quantiles,
            top,
            rolling_mean_days,
            industry_level,
            references,
            direction,
        ) = key
        result = run_package_evaluation(
            EvaluationConfig(
                factor_name=factor_name,
                storage_factor_name=storage_factor_name,
                direction=direction,
                begin=str(begin),
                train_end=train_end,
                validation_end=validation_end,
                horizon_days=horizon,
                execution_lag_days=lag,
                price_col=price,
                quantiles=quantiles,
                top_percentile=top,
                rolling_mean_days=rolling_mean_days,
                neutralization_industry_level=industry_level,
                reference_factors=tuple(references),
                factor_columns=tuple(columns),
                data_root=resolved_data_root,
                output_dir=output_root,
                factor_zoo_root=factor_zoo_root,
                threads=threads,
                memory_limit=memory_limit,
                temp_directory=temp_directory,
                column_batch_size=settings.refresh_column_batch_size,
                date_batch_days=settings.refresh_date_batch_days,
                project_root=root,
                settings=settings,
                daily_update=True,
            )
        )
        results.append(result)
    return results
