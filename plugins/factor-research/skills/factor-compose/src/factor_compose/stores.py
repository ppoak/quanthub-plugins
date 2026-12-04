"""Store frozen datasets, models and scores."""
from __future__ import annotations
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4
import hashlib
import importlib.metadata
import inspect
import json
import pickle
import re
import shutil
import sys
import tempfile
import numpy as np
import pandas as pd
from factor_protocol import read_config, write_config, resolve_artifacts_root
from factor_protocol.paths import validate_identifier
from .util import _file_reference, configuration, resolve


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                                    separators=(",", ":")).encode()).hexdigest()


def file_digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def inventory(directory, *, exclude=("manifest.json",)):
    root = Path(directory)
    return {p.relative_to(root).as_posix(): file_digest(p) for p in sorted(root.rglob("*"))
            if p.is_file() and p.relative_to(root).as_posix() not in exclude}


def verify_inventory(directory, files, *, exclude=("manifest.json",)):
    if inventory(directory, exclude=exclude) != files:
        raise ValueError("artifact files changed")


def _iso_day(value):
    return isinstance(value, str) and date.fromisoformat(value).isoformat() == value


def _batch_plan(value):
    if not isinstance(value, Mapping) or not value:
        raise ValueError("batch plan must map batch IDs to ordered ISO days")
    plan, seen = {}, set()
    for batch, days in value.items():
        if not isinstance(batch, str) or not batch or not isinstance(days, Sequence) or isinstance(days, str):
            raise ValueError("batch plan must map batch IDs to ordered ISO days")
        days = list(days)
        try:
            valid = all(_iso_day(day) for day in days)
        except ValueError:
            valid = False
        if not days or not valid or days != sorted(set(days)) or seen.intersection(days):
            raise ValueError("batch plan days must be ordered, distinct ISO dates")
        plan[batch] = days
        seen.update(days)
    return plan


def _input_proof(identify_inputs):
    proof = identify_inputs()
    try:
        proof = json.loads(json.dumps(proof, sort_keys=True, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError("freeze input proof must be nonempty JSON") from exc
    if not proof:
        raise ValueError("freeze input proof must be nonempty JSON")
    return proof


def _partition_file(day):
    return f"date={day}/data.parquet"


def _partition_dates(files):
    dates = []
    for relative in files:
        if relative.startswith("date="):
            match = re.fullmatch(r"date=([0-9]{4}-[0-9]{2}-[0-9]{2})/data\.parquet", relative)
            if match is None:
                raise ValueError("dataset partition path is invalid")
            date.fromisoformat(match[1])
            dates.append(match[1])
    return sorted(dates)


def _partition_rows(path, dates):
    import duckdb
    files = [(path / _partition_file(day)).as_posix() for day in dates]
    with duckdb.connect(config={"threads": 1}) as connection:
        counts = connection.execute("SELECT num_rows FROM parquet_file_metadata(?)", [files]).fetchall()
    if len(counts) != len(files) or any(count <= 0 for count, in counts):
        raise ValueError("dataset partition rows are invalid")
    return sum(count for count, in counts)


def _verify_feature_mapping(features, columns):
    if (not isinstance(features, list) or not isinstance(columns, list) or not columns
            or len(features) != len(columns) or not all(isinstance(column, str) for column in columns)
            or len(set(columns)) != len(columns)):
        raise ValueError("dataset feature mapping is invalid")


def _versions(libraries):
    return {name: importlib.metadata.version(name) for name in libraries}


class _Unpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if (reference := _file_reference(module)) is not None:
            return resolve(f"{reference}:{name}")
        return super().find_class(module, name)


def _save_state(value, path, libraries):
    with Path(path).open("xb") as stream:
        pickle.dump({"versions": _versions(libraries), "value": value}, stream, protocol=pickle.HIGHEST_PROTOCOL)


def _load_state(path):
    with Path(path).open("rb") as stream:
        record = _Unpickler(stream).load()
    if _versions(record["versions"]) != record["versions"]:
        raise ValueError("saved state runtime versions differ from training")
    return record["value"]


class Store:
    """Keep generated artifacts under the project's configured ARTIFACTS root."""

    def __init__(self, *, name="experiment", project_root="."):
        self.name = validate_identifier(name, "study")
        self.project_root = str(Path(project_root).resolve())
        self.root = resolve_artifacts_root(project_root=self.project_root) / "compositions"

    def parameters(self):
        return {"name": self.name, "project_root": self.project_root}

    @contextmanager
    def workspace(self, name, *, reset=False):
        """Retain interrupted work, exclude concurrent writers and clear successful work."""
        validate_identifier(name, "workspace")
        base = self.root / ".cache"
        base.mkdir(parents=True, exist_ok=True)
        directory = base / name
        with (base / (name + ".lock")).open("a+b") as lock:
            if lock.seek(0, 2) == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                directory.resolve().relative_to(base.resolve())
                if reset and directory.exists():
                    shutil.rmtree(directory)
                directory.mkdir(exist_ok=True)
                yield directory
                if directory.exists():
                    shutil.rmtree(directory)
            finally:
                lock.seek(0)
                if sys.platform == "win32":
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def dataset_path(self, identity):
        identifier = digest(configuration(identity))[:24] if isinstance(identity, dict) else identity
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{24}", identifier):
            raise ValueError("dataset_id must contain 24 lowercase hexadecimal characters")
        return self.root / "datasets" / identifier

    def dataset_manifest(self, dataset_id):
        path = self.dataset_path(dataset_id)
        record = read_config(path / "manifest.json")
        definition = record.get("definition")
        if (record.get("status") != "complete" or record.get("dataset_id") != dataset_id
                or not isinstance(definition, dict) or digest(definition)[:24] != dataset_id):
            raise ValueError("dataset identity or status is invalid")
        _verify_feature_mapping(record.get("features"), record.get("columns"))
        files = record.get("files")
        if not isinstance(files, dict):
            raise ValueError("dataset file inventory is invalid")
        verify_inventory(path, files)
        dates = _partition_dates(files)
        if not dates or record.get("calendar") != dates:
            raise ValueError("dataset calendar does not match its partitions")
        if "batch_plan" in definition and "inputs" in definition:
            plan = _batch_plan(definition["batch_plan"])
            if dates != sorted(day for days in plan.values() for day in days):
                raise ValueError("dataset calendar does not match its batch plan")
        if type(record.get("rows")) is not int or record["rows"] != _partition_rows(path, dates):
            raise ValueError("dataset rows do not match its partitions")
        return record

    def freeze(self, definition, batches=None, *, features, target="ret", label_time="exit_date",
               feature_time=None, metadata=None, state=None, reports=None, resume=True,
               batch_plan=None, produce=None, identify_inputs=None):
        """Freeze a full iterable replay or produce only missing planned batches.

        A plan maps batch IDs to ordered ISO days. ``produce(batch_id)`` returns
        one frame, and ``identify_inputs()`` proves the identity of all its inputs.
        """
        from .preprocessor import Preprocessor
        features = tuple(features)
        if not features:
            raise ValueError("a frozen dataset requires feature columns")
        definition = configuration(definition)
        if not isinstance(definition, dict):
            raise ValueError("dataset definition must be an object")
        validate_identifier(definition["name"], "dataset")
        plan = None
        proof_digest = None
        producer_path = None
        producer_sha = None
        if batch_plan is None:
            if batches is None or produce is not None or identify_inputs is not None:
                raise ValueError("freeze requires batches or a batch plan with produce and identify_inputs")
        else:
            if batches is not None or not callable(produce) or not callable(identify_inputs):
                raise ValueError("planned freeze requires produce and identify_inputs instead of batches")
            plan = _batch_plan(batch_plan)
            proof = _input_proof(identify_inputs)
            proof_digest = digest(proof)
            producer = produce if inspect.isroutine(produce) else type(produce)
            producer_path = inspect.getsourcefile(producer)
            if producer_path is None or not Path(producer_path).is_file():
                raise ValueError("cannot verify planned batch producer code")
            producer_sha = file_digest(producer_path)
            definition = {**definition, "batch_plan": plan, "inputs": proof,
                          "producer": {"name": producer.__qualname__, "sha256": producer_sha}}

        def check_inputs():
            if callable(identify_inputs) and digest(_input_proof(identify_inputs)) != proof_digest:
                raise ValueError("freeze inputs changed during planned production")
            if producer_path is not None and file_digest(producer_path) != producer_sha:
                raise ValueError("freeze producer changed during planned production")

        path = self.dataset_path(definition)
        contract = {"target": target, "label_time": label_time, "feature_time": feature_time}

        def existing_dataset():
            record = self.dataset_manifest(path.name)
            if tuple(record["columns"]) != features or record["contract"] != contract:
                raise ValueError("frozen dataset schema differs from the requested features or target")
            check_inputs()
            return path.name

        if path.exists():
            return existing_dataset()
        path.parent.mkdir(parents=True, exist_ok=True)
        identity = digest({"definition": definition, "features": features, "target": target,
                           "label_time": label_time, "feature_time": feature_time,
                           "inputs": (metadata or {}).get("inputs", {})})
        with self.workspace("freeze_" + path.name, reset=not resume) as staging:
            if path.exists():
                return existing_dataset()
            for temporary in staging.rglob("*.tmp"):
                temporary.unlink()
            progress_path = staging / "progress.json"
            if not progress_path.exists() and (staging / "manifest.json").exists():
                raise ValueError("missing freeze checkpoint for staged manifest; rebuild with resume=false")
            progress = (read_config(progress_path) if progress_path.exists()
                        else {"identity": identity, "schema": None, "files": {}})
            if progress.get("identity") != identity:
                raise ValueError("freeze inputs changed; rebuild with resume=false")
            saved_files = progress.get("files")
            if not isinstance(saved_files, dict) or (saved_files and not isinstance(progress.get("schema"), list)):
                raise ValueError("freeze checkpoint files or schema are invalid; rebuild with resume=false")
            saved_days = set(_partition_dates(saved_files))
            if len(saved_days) != len(saved_files):
                raise ValueError("freeze checkpoint partition path is invalid")
            for relative, saved in saved_files.items():
                if not isinstance(saved, dict) or any(
                    not re.fullmatch(r"[0-9a-f]{64}", str(saved.get(field))) for field in ("payload", "sha256")
                ):
                    raise ValueError("freeze checkpoint partition digest is invalid")
                output = staging / relative
                if not output.is_file() or saved.get("sha256") != file_digest(output):
                    raise ValueError(f"freeze checkpoint partition changed: {relative}")

            seen = set()
            if batches is not None:
                frames = ((None, frame) for frame in batches)
            else:
                assert plan is not None and callable(produce)
                planned_days = {day for days in plan.values() for day in days}
                if saved_days - planned_days:
                    raise ValueError("freeze checkpoint contains dates outside the batch plan")
                missing = []
                for batch, days in plan.items():
                    committed = saved_days.intersection(days)
                    if committed and len(committed) != len(days):
                        raise ValueError(f"freeze checkpoint is incomplete for batch {batch!r}")
                    if not committed:
                        missing.append(batch)
                seen.update(saved_days)
                frames = ((batch, produce(batch)) for batch in missing)

            for batch, frame in frames:
                frame = Preprocessor.validate(frame, features, target=target, label_time=label_time,
                                              feature_time=feature_time)
                schema = [[name, str(dtype)] for name, dtype in frame.dtypes.items()]
                if progress.get("schema") is not None and progress["schema"] != schema:
                    raise ValueError("dataset batch schema changed; rebuild with resume=false")
                progress["schema"] = schema
                groups = frame.groupby("date", sort=True)
                days = [timestamp.date().isoformat() for timestamp in groups.groups]
                if plan is not None and days != plan[batch]:
                    raise ValueError(f"batch {batch!r} did not produce its expected days")
                for timestamp, day in groups:
                    date_key = timestamp.date().isoformat()
                    if date_key in seen:
                        raise ValueError("dataset dates must occur in only one batch")
                    seen.add(date_key)
                    relative = _partition_file(date_key)
                    output = staging / relative
                    values = day.drop(columns="date").sort_values("code").reset_index(drop=True)
                    payload = hashlib.sha256(pd.util.hash_pandas_object(values, index=False).values.tobytes()).hexdigest()
                    saved = saved_files.get(relative)
                    if saved and saved["payload"] != payload:
                        raise ValueError("freeze batch values changed; rebuild with resume=false")
                    if not saved:
                        output.parent.mkdir(exist_ok=True)
                        temporary = output.with_suffix(".parquet.tmp")
                        values.to_parquet(temporary, index=False)
                        temporary.replace(output)
                        saved_files[relative] = {"sha256": file_digest(output), "payload": payload}
                check_inputs()
                if not saved_days - seen:
                    write_config(progress_path, progress)

            if saved_days - seen:
                raise ValueError("legacy freeze must replay all committed dates")
            dates = sorted(seen)
            if not dates:
                raise ValueError("cannot freeze an empty dataset")
            extras = {"progress.json"}
            if state is not None:
                temporary = staging / "preprocessor.pkl.tmp"
                _save_state(state, temporary, ("factor-compose", "numpy", "pandas"))
                temporary.replace(staging / "preprocessor.pkl")
                extras.add("preprocessor.pkl")
            for name, frame in (reports or {}).items():
                validate_identifier(name, "report")
                relative = f"{name}.csv"
                temporary = staging / (relative + ".tmp")
                frame.to_csv(temporary, index=False, float_format="%.6g")
                temporary.replace(staging / relative)
                extras.add(relative)
            details = configuration(metadata or {})
            if not isinstance(details, dict):
                raise ValueError("dataset metadata must be an object")
            names = details.get("features", list(features))
            _verify_feature_mapping(names, list(features))
            files = inventory(staging)
            if _partition_dates(files) != dates or set(files) != set(saved_files) | extras:
                raise ValueError("dataset calendar does not match staged partitions")
            if any(files[relative] != saved["sha256"] for relative, saved in saved_files.items()):
                raise ValueError("freeze checkpoint partition changed before publication")
            rows = _partition_rows(staging, dates)
            record = {**details, "status": "complete", "dataset_id": path.name,
                      "definition": definition,
                      "features": names, "columns": list(features),
                      "contract": contract, "rows": rows, "calendar": dates, "files": files}
            write_config(staging / "manifest.json", record)
            check_inputs()
            # Keep the checkpoint in the inventory so publication has no gap without progress.
            staging.rename(path)
        return path.name

    def load_preprocessor(self, dataset_id, *, record=None):
        """Load the frozen preprocessing state after dataset integrity checks."""
        if record is None:
            self.dataset_manifest(dataset_id)
        return _load_state(self.dataset_path(dataset_id) / "preprocessor.pkl")

    def read_dataset(self, dataset_id, begin=None, end=None, features=None, *, lookback=0,
                     record=None, threads=1, memory_limit="256MB"):
        import duckdb
        with tempfile.TemporaryDirectory(prefix="compose_read_") as temporary:
            with duckdb.connect(config={"threads": threads, "memory_limit": memory_limit,
                                        "temp_directory": temporary, "preserve_insertion_order": False}) as connection:
                return self.scan_dataset(connection, dataset_id, begin, end, features, lookback=lookback,
                                         record=record).order("date, code").df()

    def scan_dataset(self, connection, dataset_id, begin=None, end=None, features=None, *, lookback=0, record=None):
        record = record if record is not None else self.dataset_manifest(dataset_id)
        dates = record["calendar"]
        begin = str(pd.Timestamp(begin).date()) if begin is not None else dates[0]
        end = str(pd.Timestamp(end).date()) if end is not None else dates[-1]
        wanted = [date for date in dates if begin <= date <= end]
        if not wanted:
            raise ValueError("requested dates are outside the frozen dataset")
        if lookback < 0:
            raise ValueError("lookback must be non-negative")
        begin, end = dates[max(0, dates.index(wanted[0]) - lookback)], wanted[-1]
        features = tuple(record["columns"] if features is None else features)
        if len(set(features)) != len(features) or set(features) - set(record["columns"]):
            raise ValueError("requested features must be unique frozen columns")
        path = self.dataset_path(dataset_id)
        files = [p.as_posix() for directory in sorted(path.glob("date=*"))
                 if begin <= directory.name[5:] <= end for p in directory.glob("*.parquet")]
        if not files:
            raise ValueError("no dataset partitions in the requested interval")
        relation = connection.read_parquet(files, hive_partitioning=True, union_by_name=True)
        auxiliary = [c for c in relation.columns if c not in {"date", "code", *record["columns"]}]
        columns = ["date", "code", *features, *auxiliary]
        selected = ", ".join('"' + c.replace('"', '""') + '"' for c in columns)
        return relation.select(selected)

    def paths(self, run_id):
        validate_identifier(run_id, "run_id")
        path = self.root / self.name / run_id
        return path, path / "signals"

    def result(self, run_id):
        path, scores = self.paths(run_id)
        return {"run_id": run_id, "name": self.name, "artifacts": path.as_posix(), "signals": scores.as_posix()}

    def start(self, record):
        run_id = "run_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid4().hex[:8]
        path, _ = self.paths(run_id)
        path.mkdir(parents=True)
        write_config(path / "run.json", {**configuration(record), "name": self.name,
                     "run_id": run_id, "status": "running", "folds": {}})
        return run_id

    def update(self, run_id, **changes):
        path, _ = self.paths(run_id)
        record = read_config(path / "run.json")
        write_config(path / "run.json", {**record, **configuration(changes)})

    def save_model(self, run_id, fold_id, model, *, metadata, role="model"):
        validate_identifier(fold_id, "fold_id")
        validate_identifier(role, "model_role")
        root, _ = self.paths(run_id)
        models = root / "models"
        models.mkdir(exist_ok=True)
        path = models / (fold_id + ("" if role == "model" else "_" + role) + ".pkl")
        record = read_config(root / "run.json")
        fold = record["folds"].setdefault(fold_id, {})
        key = "path" if role == "model" else role + "_path"
        hash_key = "sha256" if role == "model" else role + "_sha256"
        if path.exists() and (key in fold or "recovery" not in record):
            raise FileExistsError(path)
        temporary = path.with_suffix(".pkl.tmp")
        temporary.unlink(missing_ok=True)
        _save_state({"model": model, "metadata": metadata}, temporary, model.dependencies())
        checksum = file_digest(temporary)
        if role == "model":
            fold.update(configuration(metadata))
        fold[key] = path.relative_to(root).as_posix()
        fold[hash_key] = checksum
        if "recovery" in record:
            write_config(root / "run.json", record)
            temporary.replace(path)
        else:
            temporary.replace(path)
            write_config(root / "run.json", record)

    def load_model(self, run_id, fold_id="fold_0000", *, role="model", allow_incomplete=False,
                   finish_pending=False):
        root, _ = self.paths(run_id)
        record = read_config(root / "run.json")
        if record.get("status") == "complete":
            verify_inventory(root, record["files"], exclude=("run.json",))
        elif not allow_incomplete:
            raise ValueError("model run is incomplete")
        key = "path" if role == "model" else role + "_path"
        fold = record["folds"][fold_id]
        path = root / fold[key]
        if record.get("status") != "complete" and "recovery" in record:
            hash_key = "sha256" if role == "model" else role + "_sha256"
            if path.resolve().parent != (root / "models").resolve():
                raise ValueError("saved model file is missing or invalid")
            temporary = path.with_suffix(".pkl.tmp")
            if (finish_pending and not path.exists() and temporary.is_file()
                    and fold.get(hash_key) == file_digest(temporary)):
                temporary.replace(path)
            if not path.is_file():
                raise ValueError("saved model file is missing or invalid")
            if fold.get(hash_key) != file_digest(path):
                raise ValueError("saved model file changed")
        return _load_state(path)

    @staticmethod
    def _write_scores(path, scores):
        from .preprocessor import Preprocessor
        scores = Preprocessor.validate(scores, ("score",))
        if np.isinf(scores.score.to_numpy(dtype=float)).any():
            raise ValueError("scores must be finite or missing")
        for date, day in scores.groupby("date", sort=True):
            partition = path / f"date={date.date()}"
            partition.mkdir(parents=True)
            day.drop(columns="date").sort_values("code").to_parquet(partition / "signal.parquet", index=False)

    def write_scores(self, run_id, scores):
        self._write_scores(self.paths(run_id)[1], scores)

    def write_prediction(self, name, scores):
        validate_identifier(name, "prediction")
        path = self.root / "predictions" / name
        if path.exists():
            raise FileExistsError(path)
        self._write_scores(path, scores)
        return {"prediction_path": path.as_posix(), "rows": len(scores)}

    def read_scores(self, prediction):
        import duckdb
        from .preprocessor import Preprocessor
        with duckdb.connect(config={"threads": 1, "memory_limit": "256MB"}) as connection:
            frame = self.scan_scores(connection, prediction).order("date, code").df()
        return Preprocessor.validate(frame, ("score",))

    def scan_scores(self, connection, prediction):
        if isinstance(prediction, dict) and "prediction_path" not in prediction:
            source = Store(name=prediction["name"], project_root=self.project_root)
            root, path = source.paths(prediction["run_id"])
            record = read_config(root / "run.json")
            if record.get("status") != "complete":
                raise ValueError("prediction run is incomplete")
            verify_inventory(root, record["files"], exclude=("run.json",))
        else:
            path = Path(prediction["prediction_path"] if isinstance(prediction, dict) else prediction)
        return connection.read_parquet(str(path / "date=*/*.parquet"), hive_partitioning=True)

    def complete(self, run_id):
        root, _ = self.paths(run_id)
        self.update(run_id, status="complete", files=inventory(root, exclude=("run.json",)))

    def fail(self, run_id, error):
        self.update(run_id, status="failed", error=str(error))
