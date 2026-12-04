"""Custom source, model and orchestration examples."""
from pathlib import Path
import duckdb
import numpy as np
import pandas as pd
from factor_compose import Preprocessor, Composer, Workflow, Store, Context
from factor_compose import recovery
from factor_compose.composer import signals
from factor_compose.stores import _versions, file_digest


class Market(Preprocessor):
    def __init__(self, *, source, name, features, horizon=5, lag=1, project_root="."):
        super().__init__(name=name, features=features, project_root=project_root)
        self.source = source
        self.horizon, self.lag = horizon, lag

    def read(self):
        with duckdb.connect(config={"threads": 1, "memory_limit": "256MB"}) as connection:
            return connection.execute("SELECT * FROM read_csv(?, types={'code': 'VARCHAR'})", [self.source]).df()

    def resume_identity(self):
        return {"source": file_digest(Path(self.source))}

    def transform(self, frame):
        frame["date"] = pd.to_datetime(frame["date"])
        calendar = pd.DatetimeIndex(sorted(frame.date.unique()))
        positions = calendar.get_indexer(frame.date)
        def shifted(offset):
            return pd.to_datetime([calendar[i + offset] if i + offset < len(calendar) else pd.NaT for i in positions])
        frame["entry_date"], frame["exit_date"] = shifted(self.lag), shifted(self.lag + self.horizon)
        prices = frame.set_index(["date", "code"])["open"]
        def lookup(column):
            return prices.reindex(pd.MultiIndex.from_arrays([frame[column], frame.code])).to_numpy(dtype=float)
        entry, exit_price = lookup("entry_date"), lookup("exit_date")
        valid = np.isfinite(entry) & np.isfinite(exit_price) & (entry > 0) & (exit_price > 0)
        frame["ret"] = np.divide(exit_price, entry, out=np.full(len(frame), np.nan), where=valid) - 1
        values = frame[list(self.features)].replace([np.inf, -np.inf], np.nan)
        groups = values.groupby(frame.date)
        frame[list(self.features)] = (groups.rank() - .5) / groups.transform("count") - .5
        frame["calendar_seq"] = positions + 1
        return frame

    def run(self):
        frame = self.transform(self.read())
        definition = {"name": self.name, "features": list(self.features), "begin": str(frame.date.min().date()),
                      "end": str(frame.date.max().date()), "horizon_days": self.horizon, "execution_lag_days": self.lag}
        metadata = {"label": {"horizon_days": self.horizon, "execution_lag_days": self.lag}}
        return self.freeze_frame(frame, definition, metadata=metadata)


class Study(Workflow):
    def __init__(self, *, composer, as_of, preprocessor=None, name="example", project_root="."):
        self.preprocessor, self.composer = preprocessor, composer
        self.as_of, self.name, self.project_root = as_of, name, project_root

    def _data(self, store, dataset):
        record = store.dataset_manifest(dataset)
        data, cutoff = store.read_dataset(dataset, record=record), pd.Timestamp(self.as_of)
        label = self.preprocessor.labeled if self.preprocessor is not None else Preprocessor.labeled
        train = label(data.loc[data.date < cutoff], cutoff, strict=True)
        test = data.loc[data.date >= cutoff].reset_index(drop=True)
        return train, test, Context(cutoff, tuple(record["columns"]))

    def _inputs(self, store, dataset):
        source = recovery.input_proof(self.preprocessor) if self.preprocessor else recovery.dataset_proof(store, dataset)
        model = recovery.input_proof(self.composer)
        return {"source": source, "model": model, "versions": _versions(self.composer.dependencies())}

    def _resume_run(self, store, dataset, request):
        with recovery.session(store, request, {"workflow": self}) as record:
            run_id = record["run_id"]
            inputs = self._inputs(store, dataset)
            saved = record["checkpoints"].get("data")
            if saved is not None and saved["inputs"] != inputs:
                raise recovery.RecoveryError("Study inputs changed")
            if saved is None or "dataset" not in saved:
                if record["status"] == "complete":
                    raise recovery.RecoveryError("complete run is missing its dataset checkpoint")
                recovery.checkpoint(store, record, "data", {"inputs": inputs})
                prepared = self.preprocessor.run() if self.preprocessor else dataset
                proof = recovery.dataset_proof(store, prepared)
                recovery.stable_inputs(store, record, inputs, self._inputs(store, dataset))
                recovery.checkpoint(store, record, "data", {"inputs": inputs, "dataset": proof})
                store.update(run_id, dataset_id=prepared)
            else:
                proof = saved["dataset"]
                prepared = proof["dataset_id"]
                if recovery.dataset_proof(store, prepared) != proof:
                    raise recovery.RecoveryError("prepared dataset changed")
            if record["status"] == "complete":
                return store.result(run_id)

            train, test, context = self._data(store, prepared)
            fold_id = "fold_0000"
            metadata = {**proof, "features": list(context.features), "as_of": context.as_of.isoformat()}
            fold = record["folds"].get(fold_id)
            model = None
            try:
                if fold is not None:
                    if any(fold.get(key) != value for key, value in metadata.items()):
                        raise recovery.RecoveryError("saved model inputs changed")
                    model = store.load_model(run_id, fold_id, allow_incomplete=True, finish_pending=True)["model"]
                else:
                    model = self.composer.configure({})
                    model.fit(train, context=context)
                    store.save_model(run_id, fold_id, model, metadata=metadata)
                saved = record["checkpoints"].get("scores")
                if saved is None:
                    scores = signals(model.predict(test), test)
                    saved = recovery.write_scores(store, record, scores)
                    recovery.checkpoint(store, record, "scores", saved)
                else:
                    recovery.verify_inventory(store.paths(run_id)[1], saved, exclude=())
                recovery.stable_inputs(store, record, inputs, self._inputs(store, dataset))
                store.complete(run_id)
            finally:
                if model is not None:
                    model.close()
            return store.result(run_id)

    def run(self, *, dataset=None, _resume=None):
        if (dataset is None) == (self.preprocessor is None):
            raise ValueError("Study requires either a preprocessor or a frozen dataset")
        store = Store(name=self.name, project_root=self.preprocessor.project_root if self.preprocessor else self.project_root)
        if _resume is not None:
            return self._resume_run(store, dataset, _resume)
        dataset = self.preprocessor.run() if self.preprocessor else dataset
        train, test, context = self._data(store, dataset)
        run_id = store.start({"workflow": self, "dataset_id": dataset})
        model = self.composer.configure({})
        try:
            model.fit(train, context=context)
            metadata = {"dataset_id": dataset, "features": list(context.features), "as_of": context.as_of.isoformat()}
            store.save_model(run_id, "fold_0000", model, metadata=metadata)
            store.write_scores(run_id, model.predict(test))
            store.complete(run_id)
        except Exception as error:
            store.fail(run_id, error)
            raise
        finally:
            model.close()
        result = store.result(run_id)
        return result


class LeastSquares(Composer):
    def resume_identity(self):
        return {}

    def fit(self, data, *, context):
        self.features_ = tuple(context.features)
        self.as_of_ = pd.Timestamp(context.as_of)
        train = Preprocessor.labeled(data, self.as_of_, target=context.target, strict=True)
        if len(train) != len(data) or (data.date >= self.as_of_).any():
            raise ValueError("training rows and labels must precede as_of")
        x = data[list(self.features_)].to_numpy(dtype=float)
        y = data[context.target].to_numpy(dtype=float)
        valid = np.isfinite(x).all(axis=1) & np.isfinite(y)
        self.coefficients_ = np.linalg.lstsq(x[valid], y[valid], rcond=None)[0]
        return self

    def predict(self, data):
        if (data.date < self.as_of_).any():
            raise ValueError("prediction dates precede as_of")
        result = data[["date", "code"]].copy()
        result["score"] = data[list(self.features_)].to_numpy() @ self.coefficients_
        return result
