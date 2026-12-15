from __future__ import annotations


class _IcMixin:

    def _insert_ic(self, block_begin: str, block_end: str) -> None:
        needs_cutoff = self._block_requires_cutoff(block_begin, "ic")
        cutoff_join = (
            "JOIN _evaluation_cutoffs cutoff USING (factor_column)"
            if needs_cutoff
            else ""
        )
        cutoff_filter = "AND factor.date >= cutoff.ic" if needs_cutoff else ""
        self.storage.execute(
            f"""
            INSERT INTO _evaluation_ic
            WITH ranked AS (
                SELECT
                    factor.factor_column, factor.date, factor.variant, returns.exit_date,
                    (RANK() OVER factor_order + COUNT(*) OVER factor_order) / 2.0 AS factor_rank,
                    (RANK() OVER return_order + COUNT(*) OVER return_order) / 2.0 AS return_rank
                FROM _factor_long factor
                JOIN _forward_returns_block returns USING (date, code)
                {cutoff_join}
                WHERE isfinite(returns.ic_security_return)
                  AND factor.date
                      BETWEEN CAST({self.storage.sql_literal(block_begin)} AS DATE)
                          AND CAST({self.storage.sql_literal(block_end)} AS DATE)
                  {cutoff_filter}
                WINDOW factor_order AS (
                           PARTITION BY factor.factor_column, factor.variant, factor.date
                           ORDER BY factor.factor_value
                       ), return_order AS (
                           PARTITION BY factor.factor_column, factor.variant, factor.date
                           ORDER BY returns.ic_security_return
                       )
            ),
            metrics AS (
                SELECT
                    factor_column, date, variant,
                    corr(factor_rank, return_rank) AS ic,
                    COUNT(*) AS observations,
                    MAX(exit_date) AS exit_date
                FROM ranked
                GROUP BY factor_column, date, variant
            )
            SELECT factor_column, date, variant, ic, observations, exit_date
            FROM metrics
            WHERE observations >= 3
              AND isfinite(ic)
            """
        )
