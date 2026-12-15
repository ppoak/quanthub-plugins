from __future__ import annotations

from .shared import TRANSACTION_COST


class _PortfolioMixin:

    def _volume_ok_sql(self) -> str:
        if self.cfg.price_col == "open_post":
            return "TRUE"
        return "isfinite(CAST(volume AS DOUBLE)) AND CAST(volume AS DOUBLE) > 0.0"

    def _create_position_tables(self) -> None:
        self.storage.execute(
            """
            CREATE TEMP TABLE _portfolio_positions AS
            WITH layer_positions AS (
                SELECT
                    factor_column,
                    date,
                    variant,
                    portfolio_id,
                    layer,
                    0 AS portfolio_kind,
                    code,
                    gross_security_return, buy_blocked, sell_blocked,
                    1.0 / COUNT(*) OVER (
                        PARTITION BY factor_column, variant, date, portfolio_id, layer
                    ) AS target_weight
                FROM _ranked_positions
            ),
            top_high_positions AS (
                SELECT
                    factor_column,
                    date,
                    variant,
                    portfolio_id,
                    0 AS layer,
                    1 AS portfolio_kind,
                    code,
                    gross_security_return, buy_blocked, sell_blocked,
                    1.0 / COUNT(*) OVER (
                        PARTITION BY factor_column, variant, date, portfolio_id
                    ) AS target_weight
                FROM _ranked_positions
                WHERE top_high_selected
            ),
            top_low_positions AS (
                SELECT
                    factor_column,
                    date,
                    variant,
                    portfolio_id,
                    0 AS layer,
                    2 AS portfolio_kind,
                    code,
                    gross_security_return, buy_blocked, sell_blocked,
                    1.0 / COUNT(*) OVER (
                        PARTITION BY factor_column, variant, date, portfolio_id
                    ) AS target_weight
                FROM _ranked_positions
                WHERE top_low_selected
            )
            SELECT *, CASE WHEN buy_blocked THEN 0.0
                           ELSE target_weight * (1.0 + gross_security_return) END AS security_value
            FROM (
                SELECT * FROM layer_positions
                UNION ALL
                SELECT * FROM top_high_positions
                UNION ALL
                SELECT * FROM top_low_positions
            )
            """
        )


    def _create_portfolio_targets(self, block_end: str) -> None:
        last = self.storage.sql_literal(block_end)
        self.storage.execute(
            f"""
            CREATE TEMP TABLE _portfolio_targets AS
            WITH balances AS (
                SELECT factor_column, variant, portfolio_id, layer, portfolio_kind,
                       date, calendar_seq, AVG(gross_security_return) AS gross_return,
                       COUNT(*) FILTER (WHERE NOT buy_blocked) AS holdings,
                       COUNT(*) AS observations,
                       COALESCE(SUM(target_weight) FILTER (WHERE buy_blocked), 0.0) AS cash,
                       COALESCE(SUM(target_weight) FILTER (WHERE NOT buy_blocked), 0.0) AS invested_weight,
                       SUM(security_value) AS security_value,
                       COALESCE(SUM(security_value) FILTER (WHERE sell_blocked), 0.0) AS blocked_value
                FROM _portfolio_positions
                JOIN _evaluation_calendar USING (date)
                WHERE date <= CAST({last} AS DATE)
                GROUP BY ALL
            ),
            targets AS (
                SELECT *, cash + security_value AS drift_total FROM balances
            )
            SELECT *, LAG(date) OVER schedule AS previous_date,
                      LAG(calendar_seq) OVER schedule AS previous_seq,
                      LAG(drift_total) OVER schedule AS previous_drift_total,
                      LEAD(calendar_seq) OVER schedule AS next_seq
            FROM targets
            WINDOW schedule AS (
                PARTITION BY factor_column, variant, portfolio_id, layer, portfolio_kind
                ORDER BY calendar_seq
            )
            """
        )

    def _create_gap_events(
        self, block_begin: str, block_end: str, signal_dates: str,
    ) -> None:
        """Expand only the missing rebalances and the first target after each gap."""

        first_seq = self._calendar_index[block_begin] + 1
        last_seq = self._calendar_index[block_end] + 1
        horizon = self.cfg.horizon_days

        self.storage.execute(
            f"""
            CREATE TEMP TABLE _portfolio_gap_events AS
            WITH intervals AS (
                SELECT factor_column, variant, portfolio_id, layer, portfolio_kind,
                       date AS previous_date, calendar_seq AS target_seq,
                       COALESCE(next_seq, {last_seq + 1}) AS gap_end
                FROM _portfolio_targets
                WHERE calendar_seq + {horizon} < COALESCE(next_seq, {last_seq + 1})
                  AND (next_seq IS NULL OR next_seq >= {first_seq})
            ),
            dates AS (
                SELECT intervals.*, schedule.seq AS calendar_seq, FALSE AS has_target
                FROM intervals
                CROSS JOIN LATERAL range(target_seq + {horizon}, gap_end, {horizon}) AS schedule(seq)
                UNION ALL
                SELECT intervals.*, gap_end, TRUE
                FROM intervals
                WHERE gap_end <= {last_seq}
            ),
            slots AS (
                SELECT dates.*, calendar.date
                FROM dates JOIN _evaluation_calendar calendar USING (calendar_seq)
                WHERE calendar.factor_computed
            ),
            actions AS (
                SELECT slots.*, NOT has_target AND NOT EXISTS (
                    SELECT 1 FROM ({signal_dates}) valid
                    WHERE valid.factor_column = slots.factor_column AND valid.date = slots.date
                      AND valid.variant = slots.variant
                ) AS requests_liquidation
                FROM slots
            ),
            exits AS (
                SELECT *, MIN(calendar_seq) FILTER (WHERE requests_liquidation) OVER (
                    PARTITION BY factor_column, variant, portfolio_id, layer, portfolio_kind, target_seq
                ) AS liquidation_seq
                FROM actions
            ),
            held AS (
                SELECT *, liquidation_seq IS NULL OR calendar_seq <= liquidation_seq AS invested,
                       COALESCE(LAG(calendar_seq) OVER (
                           PARTITION BY factor_column, variant, portfolio_id, layer, portfolio_kind, target_seq
                           ORDER BY calendar_seq
                       ), target_seq) + {horizon} AS last_mark_seq
                FROM exits
            )
            SELECT factor_column, variant, portfolio_id, layer, portfolio_kind,
                   date, calendar_seq, has_target, requests_liquidation AS sell,
                   invested, previous_date, target_seq, last_mark_seq,
                   invested AND (calendar_seq > target_seq + {horizon}
                       OR (NOT has_target AND NOT requests_liquidation)) AS needs_mark
            FROM held
            WHERE calendar_seq >= {first_seq}
              AND (has_target OR invested)
            """
        )

    def _create_gap_marks(self, *, quotes_available: bool) -> None:
        """Value carried shares at the beginning and end of each missing interval."""

        lag = self.cfg.execution_lag_days
        horizon = self.cfg.horizon_days
        earliest, latest = self.storage.execute(
            f"""
            SELECT MIN(target_seq + {lag}), MAX(calendar_seq + {lag + horizon})
            FROM _portfolio_gap_events
            WHERE needs_mark
            """
        ).fetchone()
        if earliest is None:
            self.storage.execute(
                """
                CREATE TEMP TABLE _portfolio_gap_marks AS
                SELECT factor_column, variant, portfolio_id, layer, portfolio_kind, date, code,
                       0.0::DOUBLE AS prior_value, 0.0::DOUBLE AS start_value, 0.0::DOUBLE AS end_value,
                       FALSE AS sell_blocked
                FROM _portfolio_positions WHERE FALSE
                """
            )
            return
        begin_date = self.quote_dates[earliest - 1]
        end_date = self.quote_dates[latest - 1]
        low = self.storage.sql_literal(begin_date)
        high = self.storage.sql_literal(end_date)
        if quotes_available:
            prices = "_evaluation_quotes"
        else:
            source = self.storage.partition_scan_sql("quotes_day", begin=begin_date, end=end_date)
            price = self.storage.identifier(self.cfg.price_col)
            prices = f"""(
                SELECT CAST(date AS DATE) AS date, CAST(code AS VARCHAR) AS code,
                       CAST({price} AS DOUBLE) AS price, CAST(limit_down_post AS DOUBLE) AS limit_down,
                       CAST(suspended AS BOOLEAN) AS suspended, {self._volume_ok_sql()} AS volume_ok
                FROM {source}
            )"""
        self.storage.execute(
            f"""
            CREATE TEMP TABLE _portfolio_gap_marks AS
            WITH marks AS (
                SELECT events.factor_column, events.variant, events.portfolio_id, events.layer,
                       events.portfolio_kind, events.date, previous.code, previous.target_weight,
                       anchor.date AS anchor_date, prior.date AS prior_date, entry.date AS entry_date,
                       CASE WHEN NOT events.has_target AND NOT events.sell
                            THEN finish.date ELSE entry.date END AS finish_date
                FROM _portfolio_gap_events events
                JOIN _portfolio_positions previous
                  ON previous.factor_column = events.factor_column
                 AND previous.variant = events.variant
                 AND previous.portfolio_id = events.portfolio_id
                 AND previous.layer = events.layer
                 AND previous.portfolio_kind = events.portfolio_kind
                 AND previous.date = events.previous_date
                JOIN _evaluation_calendar anchor ON anchor.calendar_seq = events.target_seq + {lag}
                JOIN _evaluation_calendar prior ON prior.calendar_seq = events.last_mark_seq + {lag}
                JOIN _evaluation_calendar entry ON entry.calendar_seq = events.calendar_seq + {lag}
                JOIN _evaluation_calendar finish ON finish.calendar_seq = events.calendar_seq + {lag + horizon}
                WHERE events.needs_mark AND NOT previous.buy_blocked
            ),
            prices AS (
                SELECT date, code, price,
                       COALESCE(suspended IS FALSE AND price > limit_down AND isfinite(limit_down)
                           AND volume_ok, FALSE) AS can_sell
                FROM {prices}
                SEMI JOIN (SELECT DISTINCT code FROM marks) USING (code)
                WHERE date BETWEEN CAST({low} AS DATE) AND CAST({high} AS DATE)
                  AND isfinite(price) AND price > 0.0
            )
            SELECT marks.factor_column, marks.variant, marks.portfolio_id, marks.layer,
                   marks.portfolio_kind, marks.date, marks.code,
                   marks.target_weight * prior_quote.price / anchor.price AS prior_value,
                   marks.target_weight * start_quote.price / anchor.price AS start_value,
                   marks.target_weight * finish_quote.price / anchor.price AS end_value,
                   finish_quote.date <> marks.finish_date OR NOT finish_quote.can_sell AS sell_blocked
            FROM marks
            JOIN prices anchor ON anchor.date = marks.anchor_date AND anchor.code = marks.code
            ASOF JOIN prices prior_quote ON marks.code = prior_quote.code AND marks.prior_date >= prior_quote.date
            ASOF JOIN prices start_quote ON marks.code = start_quote.code AND marks.entry_date >= start_quote.date
            ASOF JOIN prices finish_quote ON marks.code = finish_quote.code AND marks.finish_date >= finish_quote.date
            """
        )

    def _insert_returns(
        self, block_begin: str, block_end: str, *, signal_dates: str, quotes_available: bool = True,
    ) -> None:
        self._drop_temp_relations("_portfolio_targets", "_portfolio_gap_events", "_portfolio_gap_marks")
        self._create_portfolio_targets(block_end)
        self._create_gap_events(block_begin, block_end, signal_dates)
        self._create_gap_marks(quotes_available=quotes_available)
        first = self.storage.sql_literal(block_begin)
        last = self.storage.sql_literal(block_end)
        horizon = self.cfg.horizon_days
        needs_cutoff = self._block_requires_cutoff(block_begin, "returns")
        cutoff_join = (
            "JOIN _evaluation_cutoffs cutoff USING (factor_column)"
            if needs_cutoff
            else ""
        )
        cutoff_filter = (
            "WHERE layer_metrics.date >= cutoff.returns"
            if needs_cutoff
            else ""
        )
        self.storage.execute(
            f"""
            INSERT INTO _evaluation_returns
            WITH targets AS (
                SELECT * FROM _portfolio_targets
                WHERE date BETWEEN CAST({first} AS DATE) AND CAST({last} AS DATE)
            ),
            regular_previous AS (
                SELECT target.factor_column, target.date, target.variant, target.portfolio_id,
                       target.layer, target.portfolio_kind, previous.code,
                       previous.security_value / target.previous_drift_total AS previous_weight
                FROM targets target
                JOIN _portfolio_positions previous
                  ON previous.factor_column = target.factor_column
                 AND previous.variant = target.variant
                 AND previous.date = target.previous_date
                 AND previous.portfolio_id = target.portfolio_id
                 AND previous.portfolio_kind = target.portfolio_kind
                 AND previous.layer = target.layer
                WHERE target.calendar_seq = target.previous_seq + {horizon}
                  AND NOT previous.buy_blocked
            ),
            gap_security AS (
                SELECT factor_column, date, variant, portfolio_id, layer, portfolio_kind,
                       SUM(prior_value) AS prior_value, SUM(start_value) AS start_value,
                       SUM(end_value) AS end_value,
                       COALESCE(SUM(end_value) FILTER (WHERE sell_blocked), 0.0) AS blocked_value
                FROM _portfolio_gap_marks
                GROUP BY ALL
            ),
            gap_assets AS (
                SELECT events.factor_column, events.date, events.variant, events.portfolio_id,
                       events.layer, events.portfolio_kind, events.has_target, events.sell,
                       previous.holdings,
                       previous.cash + COALESCE(marks.prior_value, previous.security_value) AS prior_total,
                       COALESCE(marks.start_value, previous.security_value) AS start_security_value,
                       previous.cash + COALESCE(marks.start_value, previous.security_value) AS start_total,
                       previous.cash + COALESCE(marks.end_value, previous.security_value) AS end_total,
                       COALESCE(marks.blocked_value, previous.blocked_value) AS end_blocked_value
                FROM _portfolio_gap_events events
                JOIN _portfolio_targets previous
                  ON previous.factor_column = events.factor_column
                 AND previous.variant = events.variant
                 AND previous.portfolio_id = events.portfolio_id
                 AND previous.layer = events.layer
                 AND previous.portfolio_kind = events.portfolio_kind
                 AND previous.date = events.previous_date
                LEFT JOIN gap_security marks
                  ON marks.factor_column = events.factor_column
                 AND marks.variant = events.variant
                 AND marks.portfolio_id = events.portfolio_id
                 AND marks.layer = events.layer
                 AND marks.portfolio_kind = events.portfolio_kind
                 AND marks.date = events.date
                WHERE events.invested
            ),
            gap_previous AS (
                SELECT marks.factor_column, marks.date, marks.variant, marks.portfolio_id,
                       marks.layer, marks.portfolio_kind, marks.code,
                       marks.start_value / assets.start_total AS previous_weight
                FROM _portfolio_gap_marks marks
                JOIN gap_assets assets USING (factor_column, date, variant, portfolio_id, layer, portfolio_kind)
                WHERE assets.has_target
            ),
            -- Attach the rebalance date before matching securities; otherwise a
            -- join ordered by security first can pair holdings across many dates.
            previous_positions AS MATERIALIZED (
                SELECT * FROM regular_previous
                UNION ALL
                SELECT * FROM gap_previous
            ),
            rebalance AS (
                SELECT factor_column, date, variant, portfolio_id, layer, portfolio_kind,
                       SUM(previous.previous_weight) AS previous_invested_weight,
                       SUM(LEAST(COALESCE(current.target_weight, 0.0), previous.previous_weight)) AS common_weight
                FROM previous_positions previous
                LEFT JOIN (SELECT * FROM _portfolio_positions WHERE NOT buy_blocked) current USING (
                    factor_column, date, variant, portfolio_id, layer, portfolio_kind, code
                )
                GROUP BY ALL
            ),
            target_metrics AS (
                SELECT
                    target.factor_column, target.date, target.variant, target.portfolio_id,
                    target.layer, target.portfolio_kind,
                    CASE WHEN carry.has_target THEN carry.start_total / carry.prior_total
                         * (1.0 + target.gross_return) - 1.0 ELSE target.gross_return END AS gross_return,
                    target.holdings, target.observations,
                    LEAST(2.0, GREATEST(0.0, target.invested_weight
                        + COALESCE(rebalance.previous_invested_weight - 2.0 * rebalance.common_weight, 0.0)
                    )) AS turnover,
                    COALESCE(carry.start_total / carry.prior_total, 1.0) AS fee_base,
                    target.cash AS buy_blocked_ratio,
                    target.blocked_value / target.drift_total AS sell_blocked_ratio
                FROM targets target
                LEFT JOIN gap_assets carry USING (
                    factor_column, date, variant, portfolio_id, layer, portfolio_kind
                )
                LEFT JOIN rebalance USING (
                    factor_column, date, variant, portfolio_id, layer, portfolio_kind
                )
            ),
            metrics AS (
                SELECT * FROM target_metrics
                UNION ALL
                -- A computed gap has no new buy target. Standardized liquidation
                -- values all shares at the mark and records restrictions separately.
                SELECT factor_column, date, variant, portfolio_id, layer, portfolio_kind,
                       end_total / prior_total - 1.0, CASE WHEN sell THEN 0 ELSE holdings END, 0,
                       CASE WHEN sell THEN start_security_value / start_total ELSE 0.0 END,
                       CASE WHEN sell THEN start_total / prior_total ELSE 1.0 END,
                       0.0, end_blocked_value / end_total
                FROM gap_assets
                WHERE NOT has_target
            ),
            layer_metrics AS (
                SELECT *
                FROM metrics
                WHERE portfolio_kind = 0
            ),
            top_high_metrics AS (
                SELECT *
                FROM metrics
                WHERE portfolio_kind = 1
            ),
            top_low_metrics AS (
                SELECT *
                FROM metrics
                WHERE portfolio_kind = 2
            )
            SELECT
                layer_metrics.factor_column,
                layer_metrics.date,
                layer_metrics.variant,
                CAST(layer_metrics.portfolio_id AS INTEGER),
                CAST(layer_metrics.layer AS INTEGER),
                layer_metrics.gross_return,
                layer_metrics.gross_return
                    - layer_metrics.fee_base * layer_metrics.turnover * {TRANSACTION_COST:.12g},
                layer_metrics.turnover,
                layer_metrics.holdings,
                layer_metrics.observations,
                top_high_metrics.gross_return,
                top_high_metrics.gross_return
                    - top_high_metrics.fee_base * top_high_metrics.turnover * {TRANSACTION_COST:.12g},
                top_high_metrics.turnover,
                top_high_metrics.holdings,
                top_high_metrics.observations,
                top_low_metrics.gross_return,
                top_low_metrics.gross_return
                    - top_low_metrics.fee_base * top_low_metrics.turnover * {TRANSACTION_COST:.12g},
                top_low_metrics.turnover,
                top_low_metrics.holdings,
                top_low_metrics.observations,
                layer_metrics.buy_blocked_ratio,
                layer_metrics.sell_blocked_ratio,
                top_high_metrics.buy_blocked_ratio,
                top_high_metrics.sell_blocked_ratio,
                top_low_metrics.buy_blocked_ratio,
                top_low_metrics.sell_blocked_ratio
            FROM layer_metrics
            JOIN top_high_metrics USING (factor_column, date, variant, portfolio_id)
            JOIN top_low_metrics USING (factor_column, date, variant, portfolio_id)
            {cutoff_join}
            {cutoff_filter}
            """
        )
