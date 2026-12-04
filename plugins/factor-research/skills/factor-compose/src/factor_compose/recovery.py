"""Locate a run and validate checkpoints before reusing its work."""
from contextlib import contextmanager
from dataclasses import dataclass
import inspect
import logging
from pathlib import Path
import shutil
import sys

from factor_protocol import read_config

from .stores import _versions, digest, file_digest, inventory, verify_inventory
from .util import configuration, resolve

logger = logging.getLogger(__name__)


class RecoveryError(ValueError):
    """A prior checkpoint cannot safely be used."""


def identity(spec, inputs):
    sources = {}

    def collect(value):
        if isinstance(value, dict):
            if "class" in value and not set(value) - {"class", "params", "inputs"}:
                reference = value["class"]
                for cls in resolve(reference).__mro__[:-1]:
                    path = inspect.getsourcefile(cls)
                    if path is None or not Path(path).is_file():
                        raise RecoveryError(f"cannot verify code for {reference}")
                    sources[f"{cls.__module__}:{cls.__qualname__}"] = file_digest(path)
            for item in value.values():
                collect(item)
        elif isinstance(value, (tuple, list)):
            for item in value:
                collect(item)

    collect(spec)
    return configuration({"spec": spec, "inputs": inputs, "code": sources,
                          "runtime": {"python": list(sys.version_info[:3]), **_versions((
                              "factor-compose", "factor-protocol", "duckdb", "pandas", "numpy", "pyarrow",
                          ))}})


@dataclass(frozen=True)
class Request:
    mode: str
    kind: str
    identity: dict
    parent: tuple[str, str, str] | None = None
    task: str | None = None

    def child(self, store, run_id, step_id, instance, child_identity, *, mode="auto"):
        return Request(mode, type(instance).__qualname__, child_identity, (store.name, run_id, step_id))


def verify_done(store, record):
    if record.get("status") != "complete":
        raise RecoveryError("referenced run is incomplete")
    verify_inventory(store.paths(record["run_id"])[0], record["files"], exclude=("run.json",))


@contextmanager
def session(store, request, details):
    scope = {"version": 1, "kind": request.kind, "parent": configuration(request.parent)}
    fingerprint = digest(request.identity)
    lock = "resume_" + digest({"name": store.name, **scope})[:24]
    with store.workspace(lock):
        def matches(record):
            return all(record.get("recovery", {}).get(key) == value for key, value in scope.items())

        def read_run(path):
            record = read_config(path)
            if record and (record.get("run_id") != path.parent.name or record.get("name") != store.name):
                raise RecoveryError(f"invalid run record: {path.parent.name}")
            return record

        if request.mode == "auto":
            choices = [read_run(path) for path in (store.root / store.name).glob("*/run.json")]
            choices = [item for item in choices if matches(item)
                       and (item.get("status") in {"running", "failed", "interrupted"}
                            or (request.parent is not None and item.get("status") == "complete"))]
            candidates = [item for item in choices if item["recovery"].get("fingerprint") == fingerprint]
            if len(candidates) > 1:
                ids = ", ".join(sorted(item["run_id"] for item in candidates))
                raise RecoveryError(f"multiple runs match; select --resume RUN_ID: {ids}")
            if not candidates and any(item["recovery"].get("task") == request.task for item in choices):
                raise RecoveryError("run configuration, code or input identity changed")
            record = candidates[0] if candidates else None
        else:
            root, _ = store.paths(request.mode)
            record = read_run(root / "run.json")
            if not matches(record) or (request.parent is None and record.get("status") == "complete"):
                raise RecoveryError(f"no resumable run: {request.mode}")
            if record["recovery"].get("fingerprint") != fingerprint:
                raise RecoveryError("run configuration, code or input identity changed")
        if record is not None and record["recovery"].get("invalidated"):
            raise RecoveryError("run inputs changed during execution; start a new run")
        if record is None:
            run_id = store.start({**details, "recovery": {**scope, "task": request.task, "fingerprint": fingerprint,
                                                          "identity": request.identity}, "checkpoints": {}})
            record = read_config(store.paths(run_id)[0] / "run.json")
            logger.info("Started run %s", run_id)
        else:
            run_id = record["run_id"]
            logger.info("Resuming run %s", run_id)
        if record["status"] == "complete":
            verify_done(store, record)
            yield record
            return
        for temporary in store.paths(run_id)[0].glob(".run.json.*.tmp"):
            temporary.unlink()
        try:
            yield record
        except KeyboardInterrupt:
            store.update(run_id, status="interrupted")
            raise
        except RecoveryError:
            raise
        except Exception as error:
            store.fail(run_id, error)
            raise


def checkpoint(store, record, key, value):
    record["checkpoints"][key] = value
    store.update(record["run_id"], checkpoints=record["checkpoints"])


def dataset_proof(store, dataset_id):
    return {"dataset_id": dataset_id, "manifest": digest(store.dataset_manifest(dataset_id))}


def input_proof(component):
    inputs = component.resume_identity()
    if not isinstance(inputs, dict):
        raise RecoveryError(f"cannot verify inputs for {type(component).__qualname__}")
    return configuration(inputs)


def prepare_dataset(store, record, key, instance, arguments, *, dataset_store=None):
    dataset_store = store if dataset_store is None else dataset_store
    label = key.replace("step:", "step ", 1)
    source = input_proof(instance)
    saved = record["checkpoints"].get(key)
    if saved is not None and saved["inputs"] != source:
        raise RecoveryError(f"inputs changed for {label}")
    if saved is not None and "dataset" in saved:
        proof = saved["dataset"]
        if proof != dataset_proof(dataset_store, proof["dataset_id"]):
            raise RecoveryError(f"dataset changed for {label}")
        return proof["dataset_id"]
    if record["status"] == "complete":
        raise RecoveryError(f"complete run is missing the checkpoint for {label}")
    checkpoint(store, record, key, {"inputs": source})
    dataset_id = instance.run(**arguments)
    stable_inputs(store, record, source, input_proof(instance))
    checkpoint(store, record, key, {"inputs": source, "dataset": dataset_proof(dataset_store, dataset_id)})
    return dataset_id


def write_scores(store, record, scores):
    run_id = record["run_id"]
    _, destination = store.paths(run_id)
    with store.workspace("scores_" + run_id, reset=True) as work:
        payload = work / "signals"
        store._write_scores(payload, scores)
        files = inventory(payload, exclude=())
        if not files:
            raise ValueError("cannot checkpoint empty scores")
        if destination.exists():
            shutil.rmtree(destination)
        payload.rename(destination)
    return files


def stable_inputs(store, record, before, after):
    if before != after:
        recovery = {**record["recovery"], "invalidated": True}
        store.update(record["run_id"], recovery=recovery, status="failed", error="run inputs changed during execution")
        raise RecoveryError("run inputs changed during execution; start a new run")
