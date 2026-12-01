"""Append-only input coverage shared by Evaluate and the read-only update planner."""
from bisect import bisect_right

from factor_protocol import FactorPath, FactorStorage


class EvaluationCoverage:
    def __init__(self, storage: FactorStorage, begin: str | None, end: str | None, lag: int, horizon: int):
        self.storage = storage
        factors = storage.partition_dates(storage.factor_name)
        self.quotes = storage.partition_dates("quotes_day")
        if not factors or not self.quotes:
            raise ValueError("evaluation requires materialized factor and market dates")
        self.factor_range = factors[0], factors[-1]
        self.begin = begin or factors[0]
        self.requested = end or self.quotes[-1]
        count = bisect_right(self.quotes, self.requested)
        if count <= lag + horizon:
            raise ValueError(f"no settled trading dates through {self.requested}")
        self.market_end = self.quotes[count - 1]
        self.settled_end = self.quotes[count - lag - horizon - 1]
        calendar = set(self.quotes[:count])
        self.signals = [day for day in factors if day >= self.begin and day in calendar]
        self.eligible = set(self.signals[:bisect_right(self.signals, self.settled_end)])
        if not self.eligible:
            raise ValueError(f"no mature factor signal dates through {self.market_end}")
        self.decision_end = max(self.eligible)
        # All evaluated variants include industry-neutralized signals. Do not
        # commit a partial cross-section as final while an input day is absent.
        industry = storage.partition_dates("industry_mapping", begin=self.signals[0], end=self.decision_end)
        if not industry and not any(storage.table_root("industry_mapping").glob("date=*")):
            source = storage._table_scan_source("industry_mapping")
            industry = [row[0].isoformat() for row in storage.execute(
                f"SELECT DISTINCT CAST(date AS DATE) FROM {source} WHERE CAST(date AS DATE) BETWEEN ? AND ?",
                [self.signals[0], self.decision_end],
            ).fetchall()]
        missing = self.eligible.difference(industry)
        if missing:
            raise ValueError(f"industry_mapping is unavailable for computed signal {min(missing)}; evaluation not updated")
        self._references: dict[str, str] = {}

    def metric(self, metric, references):
        through = {"signal": self.decision_end}
        if metric == "correlation":
            through = {}
            for table in sorted({FactorPath.parse(ref).table for ref in references}):
                if table not in self._references:
                    dates = self.storage.partition_dates(table)
                    if not dates:
                        source = self.storage._table_scan_source(table)
                        dates = [row[0].isoformat() for row in self.storage.execute(
                            f"SELECT DISTINCT CAST(date AS DATE) FROM {source} WHERE date IS NOT NULL"
                        ).fetchall()]
                    self._references[table] = max(self.eligible.intersection(dates), default="")
                through[table] = self._references[table]
        return {"factor_source": self.storage.factor_root.resolve().as_posix(),
                "market_source": self.storage.data_root.resolve().as_posix(), "through": through}

    def next_date(self, saved, metric, references):
        current = self.metric(metric, references)
        old, new = saved["through"], current["through"]
        if (saved != {**current, "through": old} or old.keys() != new.keys()
                or any(old[key] > new[key] for key in new)):
            raise ValueError(f"evaluation inputs changed or moved backwards for {metric}; rebuild evaluation")
        changed = [old[key] for key in new if old[key] < new[key]]
        return self.signals[bisect_right(self.signals, min(changed))] if changed else None
