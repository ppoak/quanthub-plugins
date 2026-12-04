"""Run configured research stages in sequence."""
from pathlib import Path
import inspect
import logging
from time import perf_counter
from . import recovery
from .util import build, configuration, load, parameters, resolve, summary


logger = logging.getLogger(__name__)


def _references(value, results):
    if isinstance(value, dict):
        if set(value) == {"$stage_file"}:
            return value
        if set(value) == {"$ref"}:
            parts = value["$ref"].split(".")
            if parts[0] not in results:
                raise ValueError(f"workflow reference is unavailable: {value['$ref']}")
            result = results[parts[0]]
            for key in parts[1:]:
                result = result[int(key)] if isinstance(result, (list, tuple)) else result[key]
            return result
        return {key: _references(item, results) for key, item in value.items()}
    if isinstance(value, list):
        return [_references(item, results) for item in value]
    return value


def _expand(value):
    if isinstance(value, dict):
        if set(value) == {"$config"}:
            return _expand(load(value["$config"]))
        value = {key: _expand(item) for key, item in value.items()}
        if {"id", "stage"} <= value.keys() and isinstance(value["stage"], (str, Path)):
            value["stage"] = {"$stage_file": _expand(load(value["stage"]))}
        return value
    if isinstance(value, list):
        return [_expand(item) for item in value]
    return value


def _prepare(spec, inputs):
    from .preprocessor import Preprocessor
    instance = build({key: value for key, value in spec.items() if key != "inputs"})
    if not isinstance(instance, (Preprocessor, Workflow)):
        raise TypeError("execution requires Preprocessor or Workflow")
    return instance, {**spec.get("inputs", {}), **(inputs or {})}


def _resumable(instance):
    if "_resume" not in inspect.signature(instance.run).parameters:
        raise recovery.RecoveryError(f"{type(instance).__qualname__} does not support run recovery")


def run(config, *, inputs=None, resume=None):
    from .preprocessor import Preprocessor
    from .stores import Store

    spec = load(config) if isinstance(config, (str, Path)) else config
    if resume is None:
        instance, arguments = _prepare(spec, inputs)
        return instance.run(**arguments)
    spec = _expand(spec)
    instance, arguments = _prepare(spec, inputs)
    task = Path(config).resolve().as_posix() if isinstance(config, (str, Path)) else None
    request = recovery.Request(resume, type(instance).__qualname__, recovery.identity(spec, arguments), task=task)
    if isinstance(instance, Preprocessor):
        store = Store(name=instance.name, project_root=instance.project_root)
        with recovery.session(store, request, {"config": configuration(instance)}) as record:
            dataset_id = recovery.prepare_dataset(store, record, "data", instance, arguments)
            store.complete(record["run_id"])
            return dataset_id
    _resumable(instance)
    return instance.run(**arguments, _resume=request)


class Workflow:
    def __init__(self, *, steps, name="workflow", store=None):
        from factor_protocol.paths import validate_identifier
        self.name = validate_identifier(name, "workflow")
        self.steps = steps
        self.store = store
        identifiers = [validate_identifier(step["id"], "step") for step in steps]
        if not identifiers or len(set(identifiers)) != len(identifiers):
            raise ValueError("workflow steps must have unique ids")
        for step in steps:
            if set(step) - {"id", "stage", "params", "inputs"}:
                raise ValueError("workflow steps accept id, stage, params and inputs")

    def parameters(self):
        return parameters(self)

    def _stage(self, step, results):
        spec = step["stage"]
        expanded_file = isinstance(spec, dict) and set(spec) == {"$stage_file"}
        if expanded_file:
            spec = spec["$stage_file"]
        spec = load(spec) if isinstance(spec, (str, Path)) else spec
        spec = {**spec, "params": {**spec.get("params", {}), **step.get("params", {})}}
        params = spec["params"]
        if expanded_file and "steps" in params and "class" in spec:
            cls = resolve(spec["class"])
            if isinstance(cls, type) and issubclass(cls, Workflow):
                resolved_spec = {key: _references(item, results) for key, item in spec.items() if key != "params"}
                resolved_spec["params"] = {key: item if key == "steps" else _references(item, results)
                                           for key, item in params.items()}
                return resolved_spec, _references(step.get("inputs", {}), results)
        return _references(spec, results), _references(step.get("inputs", {}), results)

    def _recover_step(self, store, record, step_id, spec, inputs, request):
        from .preprocessor import Preprocessor
        from .stores import Store

        instance, arguments = _prepare(spec, inputs)
        if not isinstance(instance, Preprocessor):
            _resumable(instance)
            saved = record["steps"].get(step_id)
            if record["status"] == "complete" and saved is None:
                raise recovery.RecoveryError(f"complete run is missing the checkpoint for step {step_id}")
            mode = saved["run_id"] if saved is not None else "auto"
            child = request.child(store, record["run_id"], step_id, instance, recovery.identity(spec, arguments), mode=mode)
            return instance.run(**arguments, _resume=child)

        dataset_store = Store(project_root=instance.project_root)
        return recovery.prepare_dataset(store, record, "step:" + step_id, instance, arguments,
                                        dataset_store=dataset_store)

    def _recover(self, request):
        from .stores import Store
        from .preprocessor import Preprocessor

        store = self.store if self.store is not None else Store(name=self.name)
        with recovery.session(store, request, {"config": configuration(self), "steps": {}}) as record:
            run_id = record["run_id"]
            results = {}
            prepared = []
            for step in self.steps:
                identifier = step["id"]
                spec, inputs = self._stage(step, results)
                logger.info("Workflow %s: step %s started", self.name, identifier)
                results[identifier] = self._recover_step(store, record, identifier, spec, inputs, request)
                if "step:" + identifier in record["checkpoints"]:
                    prepared.append((identifier, spec, inputs))
                if record["status"] != "complete":
                    store.update(run_id, steps=summary(results))
            if record["status"] != "complete":
                for identifier, spec, inputs in prepared:
                    instance, _ = _prepare(spec, inputs)
                    if isinstance(instance, Preprocessor):
                        saved = record["checkpoints"]["step:" + identifier]
                        recovery.stable_inputs(store, record, saved["inputs"], recovery.input_proof(instance))
                store.complete(run_id)
            return {**store.result(run_id), "results": results}

    def run(self, *, _resume=None):
        if _resume is not None:
            return self._recover(_resume)
        store = self.store
        results = {}
        run_id = store.start({"config": configuration(self), "steps": {}}) if store is not None else None
        try:
            for index, step in enumerate(self.steps, 1):
                started = perf_counter()
                logger.info("Workflow %s: step %d/%d %s started", self.name, index, len(self.steps), step["id"])
                spec, inputs = self._stage(step, results)
                results[step["id"]] = run(spec, inputs=inputs)
                if store is not None:
                    store.update(run_id, steps={key: summary(value) for key, value in results.items()})
                logger.info("Workflow %s: step %s completed | elapsed=%.1fs",
                            self.name, step["id"], perf_counter() - started)
            if store is None:
                return {"results": results}
            store.complete(run_id)
        except Exception as error:
            if store is not None:
                store.fail(run_id, error)
            raise
        return {**store.result(run_id), "results": results}
