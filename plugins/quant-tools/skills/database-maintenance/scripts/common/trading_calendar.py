"""A-share trading days from the packaged Shanghai exchange calendar."""

from datetime import date


def is_trading_day(day: date) -> bool:
    from exchange_calendars import get_calendar

    return get_calendar("XSHG").is_session(day.isoformat())
