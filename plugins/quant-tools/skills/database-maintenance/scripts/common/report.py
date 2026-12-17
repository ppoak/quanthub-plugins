"""Delivery-safe summaries for standalone maintenance commands."""
from __future__ import annotations

import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime
from importlib import import_module
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_notes: dict[str, str] = {}
_tables: dict[str, tuple[Path, int]] = {}
_status = "Success"
_parsed_date: str | None = None


def business_date(value: str) -> None:
    """Use the date resolved by the collector, including its project timezone."""
    global _parsed_date
    _parsed_date = value


def note(label: str, text: str) -> None:
    """Add delivery-safe text; never pass credentials or exception messages."""
    _notes[label] = text


def skip(reason: str) -> None:
    global _status
    _status = f"Skipped: {reason}"


def fail(safe_reason: str) -> None:
    """Record a trusted reason without raising; the caller retains its exit code."""
    global _status
    _status = f"Failed: {safe_reason}"


def table(name: str, path: Path, rows: int) -> None:
    """Count published rows across successful writes to the same table."""
    _tables[name] = (path, rows + (_tables[name][1] if name in _tables else 0))


@contextmanager
def _diagnostics():
    # Redirect descriptor 1 as well as Python output inherited by child processes.
    sys.stdout.flush()
    saved = os.dup(1)
    try:
        os.dup2(2, 1)
        yield
    finally:
        sys.stdout.flush()
        os.dup2(saved, 1)
        os.close(saved)


def _business_date(start: datetime) -> str:
    value = None
    for index, arg in enumerate(sys.argv[1:], 1):
        if arg == "--date":
            value = sys.argv[index + 1] if index + 1 < len(sys.argv) else ""
        elif arg.startswith("--date="):
            value = arg.partition("=")[2]
    value = _parsed_date if _parsed_date is not None else value
    if value is not None:
        for fmt in ("%Y-%m-%d", "%Y%m%d"):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                pass
        return "unknown"
    try:
        zone = ZoneInfo(os.getenv("DATABASE_MAINTENANCE_TIMEZONE", "Asia/Shanghai"))
    except (ValueError, ZoneInfoNotFoundError):
        return "unknown"
    return start.astimezone(zone).date().isoformat()


def _cell(value: str) -> str:
    return " ".join(value.split()).replace("|", r"\|")


def _error_message(exc: BaseException, limit: int = 1000) -> str:
    """Keep useful exception text while removing common credential leaks."""
    message = str(exc).replace("\r", " ").replace("\n", " ")
    message = re.sub(r"(?i)(https?://)([^/@\s:]+):([^/@\s]+)@", r"\1[redacted]@", message)
    message = re.sub(r"(?i)(token|cookie|password|passwd|secret)(\s*[=:]\s*)\S+", r"\1\2[redacted]", message)
    return message[:limit] + ("..." if len(message) > limit else "")


def run(script: str) -> int:
    """Load dependencies inside the reporting boundary, then run the task once."""
    task = Path(script).stem
    options = sys.argv[1:sys.argv.index("--")] if "--" in sys.argv else sys.argv[1:]
    if "-h" in options or "--help" in options:
        return import_module(task).main()
    started = datetime.now().astimezone()
    tick = monotonic()
    code = 0
    with _diagnostics():
        try:
            result = import_module(task).main()
            if isinstance(result, int):
                code = result
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else int(exc.code is not None)
            if code:
                fail("Invalid command arguments" if code == 2 else "Task exited early")
        except KeyboardInterrupt:
            fail("Interrupted")
            code = 130
        except Exception as exc:
            print(f"{task}: {type(exc).__name__}", file=sys.stderr)
            print(f"Error | {type(exc).__name__}: {_error_message(exc)}", file=sys.stderr)
            if not _status.startswith("Failed:"):
                reasons = {
                    FileNotFoundError: "Required file or directory not found",
                    FileExistsError: "Output already exists",
                    ModuleNotFoundError: "Required dependency not installed",
                    ValueError: "Invalid configuration or input",
                }
                fail(reasons.get(type(exc), "Task execution failed"))
            code = 1
    if code and not _status.startswith("Failed:"):
        fail("Task did not complete successfully")
    finished = datetime.now().astimezone()
    print(f"Task: {task}\nBusiness date: {_business_date(started)}\n")
    print("| Item | Summary |\n| --- | --- |")
    rows = [
        ("Status", _status),
        ("Started", started.isoformat(timespec="seconds")),
        ("Finished", finished.isoformat(timespec="seconds")),
        ("Duration", f"{monotonic() - tick:.2f}s"),
    ]
    rows.extend((name, f"{path}; rows={count}") for name, (path, count) in _tables.items())
    for label, text in [*rows, *_notes.items()]:
        print(f"| {_cell(label)} | {_cell(text)} |")
    return code or int(_status.startswith("Failed:"))
