from __future__ import annotations

import math

import numpy as np

from .shared import EVALUATION_VARIANTS, _chunks, _sql_list


class _Ranks:
    """Sort once; count only members of each pair's common sample."""

    def __init__(self, values: np.ndarray):
        self.valid = np.isfinite(values)
        order = np.where(self.valid, values, np.inf).argsort()
        sorted_values = values[order]
        self.groups = np.empty_like(order)
        changes = np.empty(order.size, dtype=bool)
        changes[:1] = False
        changes[1:] = sorted_values[1:] != sorted_values[:-1]
        self.groups[order] = changes.cumsum()
        self.cache = {}

    def centered(self, mask: np.ndarray, key: bytes):
        if key not in self.cache:
            groups = self.groups[mask]
            counts = np.bincount(groups)
            # Twice the centered midrank, including ties. Scale cancels in corr.
            ranks = (2 * counts.cumsum() - counts - groups.size)[groups].astype(float)
            self.cache[key] = ranks, math.sqrt(ranks @ ranks)
        return self.cache[key]


def _pairs(factors, panel):
    for ref, values in panel.items():
        right = _Ranks(values)
        for variant, left in factors.items():
            mask = left.valid & right.valid
            n = int(np.count_nonzero(mask))
            if n < 3:
                continue
            key = mask.tobytes()
            x, sx = left.centered(mask, key)
            y, sy = right.centered(mask, key)
            if sx and sy:
                yield variant, ref, float(x @ y) / (sx * sy), n


def _sections(data):
    if not len(data['date']):
        return []
    for field in EVALUATION_VARIANTS:
        data[field] = np.ma.filled(data[field], np.nan)
    dates, columns = data['date'], data['column_id']
    breaks = np.flatnonzero((dates[1:] != dates[:-1]) | (columns[1:] != columns[:-1])) + 1
    sections = []
    for start, stop in zip(np.r_[0, breaks], np.r_[breaks, len(dates)], strict=True):
        factors = {k: _Ranks(data[k][start:stop]) for k in EVALUATION_VARIANTS}
        sections.append((start, stop, factors))
    return sections


class _IcMixin:
    def _paired_columns(self, fields):
        """Restore physical order only if DuckDB returned chunks out of order."""
        data = self.storage.execute(f"SELECT rowid, {fields} FROM _paired").fetchnumpy()
        ids = data.pop("rowid")
        if np.any(ids[1:] < ids[:-1]):
            order = ids.argsort(kind="stable")
            return {k: v[order] for k, v in data.items()}
        return data

    def _rank_correlations(self, begin, end, relation, references):
        cutoff = self._block_requires_cutoff(begin, "correlation")
        join = 'JOIN _evaluation_cutoffs cutoff USING (factor_column)' if cutoff else ''
        where = 'AND f.date >= cutoff.correlation' if cutoff else ''
        columns_sql = _sql_list(self.storage, self.factor_columns)
        column_id = f"list_position([{columns_sql}], f.factor_column)" if len(self.factor_columns) > 1 else "1"
        query = f"""
            SELECT {column_id} AS column_id, f.date, f.raw, f.neutralized, f.rolling_mean, {', '.join(references)}
            FROM _factor_panel f JOIN {relation} USING (date, code)
            {join}
            WHERE f.date BETWEEN ? AND ? {where}
            ORDER BY column_id, f.date
            """
        batches = tuple(_chunks(tuple(references), self._reference_correlation_batch_size))
        if len(batches) == 1:
            data = self.storage.execute(query, [begin, end]).fetchnumpy()
        else:
            # Align once in DuckDB; project only one reference batch into NumPy.
            self.storage.execute("CREATE OR REPLACE TEMP TABLE _paired AS " + query, [begin, end])
            data = self._paired_columns("column_id, date, raw, neutralized, rolling_mean")
        self._rank_batches(data, references, batches)
        if len(batches) > 1:
            self.storage.execute("DROP TABLE _paired")

    def _rank_batches(self, data, references, batches):
        sections = _sections(data)
        if not sections:
            return
        dates, columns = data['date'], data['column_id']
        for batch in batches:
            source = data if len(batches) == 1 else self._paired_columns(", ".join(batch))
            values = {k: np.ma.filled(source[k], np.nan) for k in batch}
            rows = []
            for start, stop, factors in sections:
                panel = {k: v[start:stop] for k, v in values.items()}
                day = str(dates[start])[:10]
                for variant, ref, value, count in _pairs(factors, panel):
                    prefix = self.factor_columns[columns[start] - 1], day, variant
                    rows.append((*prefix, references[ref], value, count))
                for left in factors.values():
                    left.cache.clear()
            del source, values, panel
            self._insert_rank_rows("correlation", rows)

    def _insert_ic(self, begin, end, data, sections):
        returns = np.ma.filled(data["ic_security_return"], np.nan)
        rows = []
        for start, stop, factors in sections:
            day = str(data["date"][start])[:10]
            if day < begin or day > end or data["date"][start] < data["ic_begin"][start]:
                continue
            column = self.factor_columns[data["column_id"][start] - 1]
            exit_date = str(data["exit_date"][start])[:10]
            for variant, _, value, count in _pairs(factors, {"return": returns[start:stop]}):
                rows.append((column, day, variant, value, count, exit_date))
            for left in factors.values():
                left.cache.clear()
        self._insert_rank_rows("ic", rows)

    def _insert_rank_rows(self, metric, rows):
        if rows:
            self.storage.execute(
                f"INSERT INTO _evaluation_{metric} SELECT " + ', '.join(['unnest(?)'] * 6),
                [list(field) for field in zip(*rows, strict=True)],
            )
