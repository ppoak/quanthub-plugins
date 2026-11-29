"""Security-scoped QQ controls for an interactive Xueqiu relogin run.

The module deliberately depends only on callback callables and a small event shape. The
Hermes QQ adapter can adapt its existing ``set_interaction_callback`` API without this
plugin importing or modifying the Hermes installation.
"""

from __future__ import annotations

import inspect
import secrets
import time
from dataclasses import dataclass
from typing import Callable, Mapping


CALLBACK_PREFIX = "xueqiu_relogin"


class QQReloginRejected(RuntimeError):
    """A QQ action failed origin, identity, session, or freshness validation."""


@dataclass(frozen=True)
class QQReloginEvent:
    """Normalized data needed from a QQ interaction callback."""

    origin: str
    operator_openid: str
    session_key: str
    button_data: str


@dataclass
class QQReloginRun:
    """One relogin's private, run-scoped control state."""

    run_id: str
    account_id: str
    bound_openid: str
    session_key: str
    deadline: float
    refresh: Callable[[], object]
    cancel: Callable[[], object]
    active: bool = True

    def stale(self, now: float) -> bool:
        return not self.active or now >= self.deadline


@dataclass(frozen=True)
class QQReloginAction:
    """Validated action returned to the caller before its run callback is invoked."""

    run_id: str
    action: str


class QQReloginController:
    """Authorize QQ refresh/cancel actions against private, live runs only.

    Callbacks belong to the run instead of a process-global slot. Cancel removes
    the run before invoking its callback; refresh keeps the same run alive so a
    user can request another QR code without changing its fixed deadline.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._runs: dict[str, QQReloginRun] = {}

    def start(
        self,
        *,
        account_id: str,
        bound_openid: str,
        session_key: str,
        deadline: float,
        refresh: Callable[[], object],
        cancel: Callable[[], object],
        run_id: str | None = None,
    ) -> QQReloginRun:
        openid = str(bound_openid).strip()
        session = str(session_key).strip()
        if not openid:
            raise ValueError("QQ relogin requires a bound private OpenID")
        if not session:
            raise ValueError("QQ relogin requires a session key")
        if deadline <= self._clock():
            raise ValueError("QQ relogin deadline must be in the future")
        if not callable(refresh) or not callable(cancel):
            raise TypeError("QQ relogin callbacks must be callable")
        run = QQReloginRun(
            run_id=run_id or secrets.token_urlsafe(18),
            account_id=str(account_id),
            bound_openid=openid,
            session_key=session,
            deadline=float(deadline),
            refresh=refresh,
            cancel=cancel,
        )
        if run.run_id in self._runs:
            raise ValueError("Duplicate QQ relogin run id")
        self._runs[run.run_id] = run
        return run

    @staticmethod
    def button_data(run_id: str, action: str) -> str:
        if action not in {"refresh", "cancel"}:
            raise ValueError("Unsupported QQ relogin action")
        return f"{CALLBACK_PREFIX}:{run_id}:{action}"

    def controls(self, run: QQReloginRun) -> Mapping[str, object]:
        """Return adapter-neutral text/button data for a private QQ message."""
        return {
            "text": "雪球二维码已失效。请选择刷新二维码或取消本次续登。",
            "buttons": (
                {"label": "刷新二维码", "data": self.button_data(run.run_id, "refresh")},
                {"label": "取消续登", "data": self.button_data(run.run_id, "cancel")},
            ),
            "openid": run.bound_openid,
            "session_key": run.session_key,
            "run_id": run.run_id,
        }

    def finish(self, run_id: str) -> None:
        run = self._runs.pop(run_id, None)
        if run is not None:
            run.active = False

    def _parse(self, button_data: str) -> tuple[str, str]:
        prefix, separator, rest = str(button_data or "").partition(":")
        if prefix != CALLBACK_PREFIX or not separator:
            raise QQReloginRejected("Unknown QQ relogin callback")
        run_id, separator, action = rest.rpartition(":")
        if not separator or not run_id or action not in {"refresh", "cancel"}:
            raise QQReloginRejected("Malformed QQ relogin callback")
        return run_id, action

    def authorize(self, event: QQReloginEvent, *, now: float | None = None) -> tuple[QQReloginRun, QQReloginAction]:
        run_id, action = self._parse(event.button_data)
        run = self._runs.get(run_id)
        current = self._clock() if now is None else now
        if run is None or run.stale(current):
            if run is not None:
                self.finish(run_id)
            raise QQReloginRejected("QQ relogin callback is stale")
        if event.origin != "qqbot:c2c":
            raise QQReloginRejected("QQ relogin callback is not a private QQ message")
        if event.operator_openid.strip() != run.bound_openid:
            raise QQReloginRejected("QQ relogin callback user is not bound to this run")
        if event.session_key != run.session_key:
            raise QQReloginRejected("QQ relogin callback session does not match this run")
        self._runs[run_id] = run
        if action == "cancel":
            run.active = False
            self._runs.pop(run_id, None)
        return run, QQReloginAction(run_id, action)

    async def handle(self, event: QQReloginEvent, *, now: float | None = None) -> QQReloginAction:
        run, action = self.authorize(event, now=now)
        callback = run.refresh if action.action == "refresh" else run.cancel
        result = callback()
        if inspect.isawaitable(result):
            await result
        return action

    def active_run_ids(self) -> tuple[str, ...]:
        return tuple(self._runs)


class QQReloginInteractionBridge:
    """Turn the Hermes QQ adapter's event object into a validated controller event."""

    def __init__(
        self,
        controller: QQReloginController,
        *,
        session_key_for_event: Callable[[object], str],
    ) -> None:
        self._controller = controller
        self._session_key_for_event = session_key_for_event

    async def __call__(self, event: object) -> QQReloginAction:
        scene = str(getattr(event, "scene", ""))
        normalized = QQReloginEvent(
            origin=f"qqbot:{scene}",
            operator_openid=str(getattr(event, "operator_openid", "")),
            session_key=self._session_key_for_event(event),
            button_data=str(getattr(event, "button_data", "")),
        )
        return await self._controller.handle(normalized)
