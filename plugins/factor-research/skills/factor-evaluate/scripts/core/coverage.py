"""Append-only input coverage shared by Evaluate and the read-only update planner."""
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence

from factor_protocol import FactorPath, FactorStorage


class EvaluationCoverage:
    def __init__(self, storage: FactorStorage, begin: str | None, end: str | None, lag: int, horizon: int):
        self.storage = storage
        factors = storage.partition_dates(storage.factor_name)
        self.quotes = storage.partition_dates("quotes_day", end=end)
        if not factors or not self.quotes:
            raise ValueError("evaluation requires materialized factor and market dates")
        self.factor_range = factors[0], factors[-1]
        self.begin = begin or factors[0]
        self.requested = end or self.quotes[-1]
        self.market_end = self.quotes[-1]
        settled_count = len(self.quotes) - lag - horizon
        self.settled_end = self.quotes[settled_count - 1] if settled_count > 0 else ""
        calendar = set(self.quotes)
        self.signals = [day for day in factors if day >= self.begin and day in calendar]
        if not self.signals:
            raise ValueError(f"no computed factor signal dates through {self.market_end}")
        self.signal_end = self.signals[-1]
        mature = bisect_right(self.signals, self.settled_end)
        self._mature_signals = tuple(self.signals[:mature])
        self.decision_end = self._mature_signals[-1] if mature else ""
        self._signals = set(self.signals)
        self._references: dict[str, tuple[str, ...]] = {}
        self._paired_signals: dict[tuple[str, ...], tuple[str, ...]] = {}

    def metric_end(self, metric: str) -> str:
        return self.signal_end if metric == "correlation" else self.decision_end

    def validate_industry(self, end: str) -> None:
        self._validate_industry_dates(set(self.signals[:bisect_right(self.signals, end)]))

    def validate_pending_industry(self, pending: Mapping[str, Sequence[str]], rolling_days: int) -> None:
        days = {day for dates in pending.values() for day in dates}
        if not days:
            return
        if pending.get("returns"):
            # Rebuild prior positions and possible empty-signal rebalances for turnover.
            days.update(self._mature_signals)
        required = set()
        remaining = 0
        # Each paired or settled signal also needs its preceding quote-calendar window.
        for day in reversed(self.quotes):
            if day in days:
                remaining = rolling_days
            if remaining > 0 and day in self._signals:
                required.add(day)
            remaining -= 1
        self._validate_industry_dates(required)

    def _validate_industry_dates(self, required: set[str]) -> None:
        # All evaluated variants include industry-neutralized signals. Do not
        # commit a partial cross-section as final while an input day is absent.
        if not required:
            return
        begin, end = min(required), max(required)
        root = self.storage.table_root("industry_mapping")
        industry = self.storage.partition_dates("industry_mapping", begin=begin, end=end) if root.exists() else ()
        if not industry and not any(root.glob("date=*")) and any(root.rglob("*.parquet")):
            source = self.storage._table_scan_source("industry_mapping")
            industry = [row[0].isoformat() for row in self.storage.execute(
                f"SELECT DISTINCT CAST(date AS DATE) FROM {source} WHERE CAST(date AS DATE) BETWEEN ? AND ?",
                [begin, end],
            ).fetchall()]
        missing = required.difference(industry)
        if missing:
            raise ValueError(f"industry_mapping is unavailable for computed signal {min(missing)}; evaluation not updated")

    def _reference_dates(self, references: Iterable[str]) -> dict[str, tuple[str, ...]]:
        tables = sorted({FactorPath.parse(ref).table for ref in references})
        for table in tables:
            if table not in self._references:
                dates = self.storage.partition_dates(table)
                if not dates:
                    source = self.storage._table_scan_source(table)
                    dates = [row[0].isoformat() for row in self.storage.execute(
                        f"SELECT DISTINCT CAST(date AS DATE) FROM {source} WHERE date IS NOT NULL"
                    ).fetchall()]
                self._references[table] = tuple(sorted(self._signals.intersection(dates)))
        return {table: self._references[table] for table in tables}

    def metric_dates(self, metric: str, references: Iterable[str]) -> tuple[str, ...]:
        if metric != "correlation":
            return self._mature_signals
        dates_by_table = self._reference_dates(references)
        tables = tuple(dates_by_table)
        if tables not in self._paired_signals:
            self._paired_signals[tables] = tuple(sorted({day for dates in dates_by_table.values() for day in dates}))
        return self._paired_signals[tables]

    def pending_dates(self, cutoffs: Mapping[str, str], references: Iterable[str]) -> dict[str, tuple[str, ...]]:
        pending = {}
        for metric, cutoff in cutoffs.items():
            dates = self.metric_dates(metric, references) if cutoff <= self.signal_end else ()
            pending[metric] = dates[bisect_left(dates, cutoff):]
        return pending

    def metric(self, metric, references):
        through = {"signal": self.decision_end}
        if metric == "correlation":
            through = {table: dates[-1] if dates else "" for table, dates in self._reference_dates(references).items()}
        return {"factor_source": self.storage.factor_root.resolve().as_posix(),
                "market_source": self.storage.data_root.resolve().as_posix(), "through": through}

    def next_date(self, saved, metric, references):
        current = self.metric(metric, references)
        old, new = saved["through"], current["through"]
        if (saved != {**current, "through": old} or old.keys() != new.keys()
                or any(old[key] > new[key] for key in new)):
            raise ValueError(f"evaluation inputs changed or moved backwards for {metric}; rebuild evaluation")
        if metric == "correlation":
            # The CSV retains a shared cutoff, so start at the earliest new pair across tables.
            return min(
                (dates[bisect_right(dates, old[table])]
                 for table, dates in self._reference_dates(references).items()
                 if old[table] < new[table]),
                default=None,
            )
        if old["signal"] < new["signal"]:
            return self._mature_signals[bisect_right(self._mature_signals, old["signal"])]
        return None
