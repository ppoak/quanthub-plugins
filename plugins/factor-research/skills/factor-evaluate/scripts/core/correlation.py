from __future__ import annotations

from .shared import FactorPath

class _CorrelationMixin:

    def _insert_correlations(self, begin: str, end: str) -> None:
        """Join each reference table once, without a separate wide copy."""
        grouped: dict[str, list[str]] = {}
        for value in self.reference_factors:
            path = FactorPath.parse(value)
            grouped.setdefault(path.table, []).append(path.column)
        for table_index, (table, columns) in enumerate(grouped.items()):
            try:
                source = self.storage.partition_scan_sql(
                    table,
                    begin=begin,
                    end=end,
                )
            except FileNotFoundError:
                # A reference table may start later than the requested factor
                # range.  Keep the empty/NULL semantics of the prior wildcard
                # scan while using concrete partitions whenever available.
                source = self.storage._table_scan_source(table)
            available = {
                row[0]
                for row in self.storage.execute(
                    f"DESCRIBE SELECT * FROM {source}"
                ).fetchall()
            }
            missing = sorted(set(columns) - available)
            if missing:
                raise ValueError(
                    f"reference factor columns are missing from {table}: {', '.join(missing)}"
                )
            aliases = tuple(
                f"ref_{table_index}_{column_index}"
                for column_index in range(len(columns))
            )
            labels = tuple(f"{table}.{column}" for column in columns)
            selected = ", ".join(
                f"CAST({self.storage.identifier(column)} AS DOUBLE) AS "
                f"{self.storage.identifier(alias)}"
                for column, alias in zip(columns, aliases, strict=True)
            )
            relation = f"""(
                SELECT
                    CAST(date AS DATE) AS date,
                    CAST(code AS VARCHAR) AS code,
                    {selected}
                FROM {source}
                WHERE CAST(date AS DATE)
                      BETWEEN CAST({self.storage.sql_literal(begin)} AS DATE)
                          AND CAST({self.storage.sql_literal(end)} AS DATE)
            ) refs"""
            references = dict(zip(aliases, labels, strict=True))
            self._rank_correlations(begin, end, relation, references)
