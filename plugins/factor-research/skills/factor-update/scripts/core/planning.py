"""Inspect factor history, source calendars and validation artifacts to derive an update plan."""
from __future__ import annotations

import csv
import importlib.util
import json
import re
import uuid
from datetime import date
from factor_protocol import FactorStorage, resolve_factor_columns, resolve_factor_data_root
from factor_protocol.fingerprint import factor_definition_fingerprint
from factor_protocol.identity import read_identity
from factor_protocol.loader import _project_path, load_module_from_path, resolve_factor_package
from pathlib import Path
from typing import Any, Sequence

from .config import UpdateConfig, UpdatePlan, UpdateResult


def _partition_dates(root: Path) -> list[str]:
    if not root.exists():
        return []
    dates: list[str] = []
    for partition in root.glob("date=*"):
        if not partition.is_dir():
            continue
        value = partition.name.removeprefix("date=")
        try:
            date.fromisoformat(value)
        except ValueError:
            continue
        if any(
            file.is_file() and file.stat().st_size > 0
            for file in partition.rglob("*.parquet")
        ):
            dates.append(value)
    return sorted(set(dates))


def _update_source_dates(
    storage: FactorStorage,
    *,
    calendar: str,
    module: Any,
    source_factors: Sequence[str] = (),
) -> list[str]:
    if calendar != "quotes_common":
        available_dates = set(_partition_dates(storage.table_root(calendar)))
    else:
        tables = tuple(
            str(value)
            for value in getattr(
                module,
                "UPDATE_CALENDAR_TABLES",
                ("quotes_day", "quotes_min"),
            )
        )
        if not tables:
            raise ValueError("UPDATE_CALENDAR_TABLES must contain upstream table names")
        for table in tables:
            FactorStorage.identifier(table)
        date_sets = [set(_partition_dates(storage.table_root(table))) for table in tables]
        if not date_sets or any(not values for values in date_sets):
            return []
        available_dates = set.intersection(*date_sets)

    # A dependent factor cannot produce a complete row after any upstream
    # factor stops publishing partitions.  Use the common date range rather
    # than advancing the dependent factor with NULL source columns.
    for factor in source_factors:
        factor_dates = set(_partition_dates(storage.table_root(factor)))
        if not factor_dates:
            return []
        available_dates.intersection_update(factor_dates)
    return sorted(available_dates)


def _update_source_factors(module: Any) -> tuple[str, ...]:
    """Return materialized factor datasets that feed the current factor."""

    explicit = getattr(module, "UPDATE_SOURCE_FACTORS", ())
    if isinstance(explicit, str):
        explicit = (explicit,)
    factors = tuple(
        dict.fromkeys(str(value).strip() for value in explicit if str(value).strip())
    )
    for factor in factors:
        if not re.fullmatch(r"[A-Za-z0-9_]+", factor):
            raise ValueError(
                "UPDATE_SOURCE_FACTORS must contain identifier-safe factor names"
            )
    return factors


def resolve_update_calendar(module: Any) -> str:
    """Return the declared upstream table or the common-table calendar."""
    return FactorStorage.identifier(getattr(module, "UPDATE_CALENDAR", "quotes_day"))


def _ensure_factor_output_writable(storage: FactorStorage) -> None:
    """Fail before expensive SQL when the formal factor root is read-only.

    Windows ACL failures otherwise appear only after a complete staging
    calculation, when the workflow tries to replace ``date=...``.  A private
    empty-directory probe exercises the same factor-root create/delete
    capability without touching a materialized partition.  The probe is used
    only on real update paths; dry-runs remain read-only.
    """

    factor_root = storage.factor_root
    if not factor_root.is_dir():
        return
    probe = factor_root / f".factor_update_write_probe-{uuid.uuid4().hex}"
    created = False
    try:
        probe.mkdir()
        created = True
        probe.rmdir()
        created = False
    except Exception as exc:  # noqa: BLE001 - preserve the ACL/error detail.
        if created:
            try:
                probe.rmdir()
            except OSError:
                pass
        raise PermissionError(
            f"factor output directory is not writable: {factor_root.as_posix()}"
        ) from exc


def _refresh_failure_marker(project_root: Path, factor_name: str) -> Path:
    return project_root / ".tmp" / "factor_update" / factor_name / "refresh_failed.json"


def _validation_artifact_state(
    *,
    project_root: Path,
    output_root: Path,
    factor_name: str,
    factor_columns: Sequence[str],
    source_end: str,
    storage_factor_name: str | None = None,
) -> tuple[str, tuple[str, ...]] | None:
    """Check the package's validation handoff artifacts."""

    root = output_root / factor_name
    factor_source = storage_factor_name or factor_name
    factor_data = resolve_factor_data_root(project_root=project_root)
    identity = read_identity(factor_data / factor_source)
    fingerprint = identity.get("fingerprint")
    manifest = identity.get("manifest", {})
    states: list[tuple[str, str]] = []
    for column in factor_columns:
        path = root / column / "config.json"
        if not path.is_file():
            states.append((column, "missing_config"))
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            states.append((column, "invalid_config"))
            continue
        if not isinstance(payload, dict):
            states.append((column, "invalid_config"))
            continue
        factor = payload.get("factor", {})
        if (
            not isinstance(factor, dict)
            or factor.get("name") != factor_name
            or factor.get("column") != column
            or payload.get("input", factor_name) != factor_source
        ):
            states.append((column, "factor_identity_mismatch"))
            continue
        audit_path = path.parent / "audit.csv"
        if not audit_path.is_file() or audit_path.stat().st_size == 0:
            states.append((column, "missing_audit"))
            continue
        validation = payload.get("validation")
        if validation is None and payload.get("files"):
            with audit_path.open(newline="", encoding="utf-8") as stream:
                through = max((row.get("date") or "" for row in csv.DictReader(stream)), default="")
            if not through or through < source_end:
                states.append((column, f"stale_end={through}"))
            continue
        proof = validation if isinstance(validation, dict) else {}
        if not proof:
            states.append((column, "missing_passing_validation"))
        elif proof.get("fingerprint") != fingerprint:
            states.append((column, "validation_fingerprint_mismatch"))
        elif not proof.get("through") or proof["through"] < source_end:
            states.append((column, f"stale_end={proof.get('through')}"))
        elif proof["through"] != manifest.get("end") or proof.get("sha256") != manifest.get("sha256"):
            states.append((column, "validation_snapshot_mismatch"))
    if not states:
        return None
    if any(
        not detail.startswith("stale_end=")
        for _, detail in states
    ):
        state = "validation_failed"
    else:
        state = "validation_stale"
    details = tuple(f"{column}:{detail}" for column, detail in states)
    return state, details


def _evaluate_module(name: str):
    path = Path(__file__).resolve().parents[3] / f"factor-evaluate/scripts/core/{name}.py"
    spec = importlib.util.spec_from_file_location(f"factor_evaluate_{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load evaluation module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _evaluation_artifact_state(
    *, project_root: Path, output_root: Path, factor_name: str,
    factor_columns: Sequence[str], storage_factor_name: str | None = None,
    storage: FactorStorage | None = None,
) -> tuple[str, tuple[str, ...]] | None:
    """Check for new settled returns or signal-day reference pairs."""
    root = output_root / factor_name
    checker = _evaluate_module("check")
    coverage_type = _evaluate_module("coverage").EvaluationCoverage if storage is not None else None
    windows = {}
    industry_checked = set()
    pending: list[str] = []
    problems: list[str] = []
    for column in factor_columns:
        try:
            directory = root / column
            config = checker.check_evaluation_config(directory, project_root=project_root, factor_name=factor_name,
                                                     factor_source=storage_factor_name or factor_name)
            if coverage_type is not None:
                params = config["parameters"]
                key = (params["begin"], None, params["execution_lag_days"], params["horizon_days"])
                if key not in windows:
                    windows[key] = coverage_type(storage, *key)
                window = windows[key]
                references = params["reference_factors"]
                progress = checker.read_progress(directory, config)
                cutoffs = {metric: window.next_date(progress[filename], metric, references) or "9999-12-31"
                           for metric, filename in checker.EVALUATION_FILES.items()}
                days_by_metric = window.pending_dates(cutoffs, references)
                rolling = params["rolling_mean_days"]
                industry_key = (key, tuple(references), tuple(cutoffs.items()), rolling)
                if industry_key not in industry_checked:
                    window.validate_pending_industry(days_by_metric, rolling)
                    industry_checked.add(industry_key)
                for metric, days in days_by_metric.items():
                    if days:
                        pending.append(f"{column}:{metric} from {days[0]}")
        except (OSError, ValueError) as exc:
            problems.append(f"{column}: {exc}; run Factor Evaluate")
    if problems:
        return "evaluation_stale", tuple(problems)
    return ("planned", tuple(pending)) if pending else None


def plan_update(cfg: UpdateConfig) -> UpdatePlan | UpdateResult:
    root = Path(cfg.project_root)
    package = resolve_factor_package(cfg.factor_name, project_root=root,
                                     factor_module=cfg.factor_module, factor_zoo_root=cfg.factor_zoo_root)
    module = load_module_from_path(package.module_path, project_root=root, factor_name=cfg.factor_name)
    columns = tuple(resolve_factor_columns(module))
    if not callable(getattr(module, "calculate_factor", None)):
        raise ValueError("factor module must define callable calculate_factor")
    factor_name = cfg.storage_factor_name or cfg.factor_name
    temp = (_project_path(cfg.temp_directory, project_root=root) / "preflight"
            if cfg.temp_directory is not None
            else root / ".tmp" / "factor_update" / factor_name / "preflight")
    if cfg.dry_run:
        temp = root
    storage = FactorStorage(project_root=root, data_root=cfg.data_root, factor_name=factor_name,
                            threads=cfg.threads, memory_limit=cfg.memory_limit, temp_directory=temp,
                            duckdb_settings={"temp_directory": ""} if cfg.dry_run else None)
    try:
        calendar = resolve_update_calendar(module)
        source_factors = _update_source_factors(module)
        dates = _update_source_dates(storage, calendar=calendar, module=module, source_factors=source_factors)
        if not dates:
            return UpdateResult(cfg.factor_name, "failed", message=f"{calendar} has no date partitions")
        end = dates[-1]
        identity = read_identity(storage.factor_root)
        manifest = identity.get("manifest", {})
        output = _partition_dates(storage.factor_root)
        before_end = output[-1] if output else None
        if output:
            if (identity.get("fingerprint") != factor_definition_fingerprint(package)
                    or identity.get("factor_name") != cfg.factor_name
                    or set(identity.get("columns", ())) != set(columns)
                    or manifest.get("end") != before_end):
                return UpdateResult(cfg.factor_name, "rebuild_required", begin=output[0], end=end,
                                    before_end=before_end, after_end=before_end,
                                    message="factor data identity is missing or changed; run factor-calculate full-history workflow")
            pending = [day for day in dates if day > before_end]
            if not pending:
                return _plan_refresh(cfg, storage=storage, end=end, before_end=output[-1], columns=columns)
            begin = pending[0]
        else:
            if cfg.bootstrap_begin is None:
                return UpdateResult(cfg.factor_name, "uninitialized", end=end,
                                    message="factor data is absent; run factor-calculate for initial materialization")
            begin = cfg.bootstrap_begin
        if begin > end:
            return UpdateResult(cfg.factor_name, "up_to_date", begin=begin, end=end,
                                before_end=before_end, after_end=before_end)
        if cfg.dry_run:
            if before_end and cfg.refresh_evaluation:
                evaluation = _evaluation_artifact_state(project_root=root, output_root=cfg.output_root,
                                                        factor_name=cfg.factor_name, factor_columns=columns,
                                                        storage_factor_name=cfg.storage_factor_name)
                if evaluation:
                    return UpdateResult(cfg.factor_name, evaluation[0], begin=begin, end=end, before_end=before_end,
                                        after_end=before_end, message="; ".join(evaluation[1]))
            return UpdateResult(cfg.factor_name, "planned", begin=begin, end=end,
                                before_end=before_end, after_end=before_end,
                                compute_batch_days=cfg.compute_batch_days)
        return UpdatePlan(cfg.factor_name, begin, end, before_end, True, cfg.refresh_validation)
    finally:
        storage.close()


def _plan_refresh(cfg: UpdateConfig, *, storage: FactorStorage, end: str, before_end: str,
                  columns: tuple[str, ...]) -> UpdatePlan | UpdateResult:
    project_root = Path(cfg.project_root or Path.cwd())
    validation_state = _validation_artifact_state(project_root=project_root, output_root=cfg.output_root,
                                      factor_name=cfg.factor_name, factor_columns=columns,
                                      source_end=before_end, storage_factor_name=cfg.storage_factor_name)
    evaluation_state = _evaluation_artifact_state(project_root=project_root, output_root=cfg.output_root,
                                                  factor_name=cfg.factor_name, factor_columns=columns, storage=storage,
                                                  storage_factor_name=cfg.storage_factor_name)
    state = validation_state or evaluation_state
    status = state[0] if state else "up_to_date"
    details = tuple(detail for issue in (validation_state, evaluation_state) if issue for detail in issue[1])
    if state is None and _refresh_failure_marker(project_root, cfg.factor_name).exists():
        status = "evaluation_stale"
    blocked = ((validation_state is not None and not cfg.refresh_validation)
               or (status in {"planned", "evaluation_stale"} and not cfg.refresh_evaluation)
               or (evaluation_state is not None and not cfg.refresh_evaluation))
    if cfg.dry_run or blocked or status == "up_to_date":
        return UpdateResult(cfg.factor_name, status, begin=before_end, end=end, before_end=before_end,
                            after_end=before_end, message="; ".join(details))
    return UpdatePlan(cfg.factor_name, before_end, end, before_end, False, validation_state is not None)
