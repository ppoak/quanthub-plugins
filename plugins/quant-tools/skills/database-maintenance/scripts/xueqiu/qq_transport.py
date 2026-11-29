"""Cross-process transport for private Xueqiu QQ relogin controls.

The CLI side is synchronous because Playwright's relogin flow is synchronous. The
QQ gateway side is asyncio-native and owns all QQ REST/WebSocket calls. Messages
are newline-delimited JSON over a profile-local AF_UNIX socket. The socket is
created with mode 0600; both sides also authenticate each callback with a
run-scoped HMAC token, so malformed/stale clicks never enter the normal message
pipeline.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import stat
import threading
import queue
import asyncio
from pathlib import Path
from typing import Any, Mapping


SOCKET_ENV = "XUEQIU_QQ_SOCKET"
SOCKET_RELATIVE = Path("xueqiu-qq-gateway.sock")
CALLBACK_PREFIX = "xueqiu_relogin:"
MAX_LINE = 64 * 1024


class QQTransportError(RuntimeError):
    """The local gateway transport is unavailable or rejected a message."""


def default_socket_path() -> Path:
    configured = os.environ.get(SOCKET_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    home = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()
    return home / "xueqiu" / SOCKET_RELATIVE


def _canonical(fields: Mapping[str, Any]) -> bytes:
    return json.dumps(dict(fields), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _sign(secret: bytes, fields: Mapping[str, Any]) -> str:
    return hmac.new(secret, _canonical(fields), hashlib.sha256).hexdigest()


def _write_line(sock: socket.socket, payload: Mapping[str, Any]) -> None:
    raw = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    sock.sendall(raw)


def _send_line(sock: socket.socket, payload: Mapping[str, Any]) -> dict[str, Any]:
    _write_line(sock, payload)
    data = bytearray()
    while len(data) <= MAX_LINE:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data.extend(chunk)
        if b"\n" in chunk:
            line = bytes(data).split(b"\n", 1)[0]
            try:
                result = json.loads(line)
            except (ValueError, TypeError) as exc:
                raise QQTransportError("gateway returned malformed JSON") from exc
            if not isinstance(result, dict):
                raise QQTransportError("gateway returned a non-object response")
            return result
    raise QQTransportError("gateway closed without a response")


class QQReloginChannel:
    """Synchronous CLI client implementing the relogin channel contract."""

    def __init__(self, sock: socket.socket, openid: str) -> None:
        self._sock = sock
        self._lock = threading.Lock()
        self._responses: queue.Queue[dict[str, Any]] = queue.Queue()
        self._controller: Any = None
        self.openid = openid
        self.session_key = secrets.token_urlsafe(24)
        self._callback_secret = secrets.token_bytes(32)
        self._run_id: str | None = None
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, name="xueqiu-qq-transport", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        buffer = bytearray()
        try:
            while not self._closed:
                chunk = self._sock.recv(4096)
                if not chunk:
                    break
                buffer.extend(chunk)
                while b"\n" in buffer:
                    line, _, remainder = bytes(buffer).partition(b"\n")
                    buffer[:] = remainder
                    message = json.loads(line)
                    if message.get("kind") == "callback":
                        self._handle_callback(message)
                    else:
                        self._responses.put(message)
        except (OSError, ValueError, TypeError):
            pass
        finally:
            if not self._closed:
                self._responses.put({"ok": False, "error": "QQ gateway connection closed"})

    def _handle_callback(self, message: Mapping[str, Any]) -> None:
        if self._controller is None or message.get("run_id") != self._run_id:
            return
        fields = {"run_id": self._run_id, "openid": self.openid,
                  "session_key": self.session_key, "action": message.get("action", "")}
        signature = str(message.get("signature") or "")
        if not hmac.compare_digest(_sign(self._callback_secret, fields), signature):
            return
        if message.get("openid") != self.openid or message.get("session_key") != self.session_key or parse_callback_data(str(message.get("button_data", ""))) != (self._run_id, fields["action"]):
            return
        from .qq_relogin import QQReloginEvent
        event = QQReloginEvent(
            origin="qqbot:c2c", operator_openid=self.openid,
            session_key=self.session_key, button_data=str(message.get("button_data") or ""),
        )
        try:
            asyncio.run(self._controller.handle(event))
        except Exception:
            # Invalid/stale callbacks are intentionally dropped, never model-routed.
            pass

    def _take_response(self) -> dict[str, Any]:
        try:
            return self._responses.get(timeout=10)
        except queue.Empty as exc:
            raise QQTransportError("QQ gateway response timed out") from exc

    def _request(self, operation: str, **payload: Any) -> dict[str, Any]:
        if self._closed:
            raise QQTransportError("QQ relogin channel is closed")
        message = {"kind": "request", "operation": operation, "openid": self.openid, **payload}
        with self._lock:
            _write_line(self._sock, message)
            try:
                result = self._take_response()
            except QQTransportError:
                self._closed = True
                self._sock.shutdown(socket.SHUT_RDWR)
                self._sock.close()
                raise
        if result.get("ok") is not True:
            raise QQTransportError(str(result.get("error") or "gateway rejected request"))
        return result

    def _send(self, operation, openid, run_id, session_key, **payload):
        if str(openid) != self.openid or session_key != self.session_key or not run_id:
            raise QQTransportError("QQ relogin channel identity changed")
        if self._run_id is not None and self._run_id != run_id:
            raise QQTransportError("QQ relogin run id changed")
        self._run_id = run_id
        binding = {"run_id": run_id, "openid": self.openid, "session_key": session_key}
        receipt = self._request(operation, **binding, **payload,
                                callback_secret=base64.urlsafe_b64encode(self._callback_secret).decode(),
                                callback_signature=_sign(self._callback_secret, binding))
        if not receipt.get("message_id"):
            raise QQTransportError("Missing QQ message receipt")
        return receipt

    def send_qr(self, openid: str, qr_path: Path, *, run_id: str, session_key: str) -> dict:
        return self._send("send_qr", openid, run_id, session_key, qr_path=str(qr_path.resolve()))

    def send_controls(self, payload: dict[str, object]) -> dict:
        return self._send("send_controls", payload.get("openid", self.openid),
                          payload.get("run_id") or self._run_id, payload.get("session_key", self.session_key))

    def bind_controller(self, controller: object) -> object:
        # Controller callbacks remain in the CLI process. The gateway only forwards
        # a signed native click; the controller performs final stale/identity checks.
        self._controller = controller
        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        finally:
            self._sock.close()


def connect_channel(openid: str, *, socket_path: str | Path | None = None, timeout: float = 5.0) -> QQReloginChannel:
    """Connect one Xueqiu account to the profile-local QQ gateway service."""
    value = str(openid).strip()
    if not value:
        raise ValueError("QQ relogin requires a non-empty OpenID")
    path = Path(socket_path).expanduser() if socket_path else default_socket_path()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        _verify_socket_owner(path)
        sock.connect(str(path))
        sock.settimeout(None)
        return QQReloginChannel(sock, value)
    except QQTransportError:
        sock.close()
        raise
    except OSError as exc:
        sock.close()
        raise QQTransportError(f"QQ gateway socket unavailable: {path}") from exc


def _verify_socket_owner(path: Path) -> None:
    st = path.lstat()
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
        raise QQTransportError("QQ gateway socket has unsafe owner, type, or permissions")


# Gateway-side helpers are isolated so importing xueqiu.qq_transport never imports
# Hermes. The adapter extension imports this module and calls these functions.
class GatewayRun:
    def __init__(self, *, run_id: str, openid: str, session_key: str, secret: bytes, writer: Any) -> None:
        self.seen_clicks: set[str] = set()
        self.run_id, self.openid, self.session_key, self.secret, self.writer = run_id, openid, session_key, secret, writer

    def verify(self, action: str, signature: str) -> bool:
        fields = {"run_id": self.run_id, "openid": self.openid, "session_key": self.session_key, "action": action}
        return hmac.compare_digest(_sign(self.secret, fields), signature)


def callback_signature(run: GatewayRun, action: str) -> str:
    return _sign(run.secret, {"run_id": run.run_id, "openid": run.openid, "session_key": run.session_key, "action": action})


def callback_data(run_id: str, action: str) -> str:
    if action not in {"refresh", "cancel"}:
        raise ValueError("unsupported Xueqiu action")
    return f"{CALLBACK_PREFIX}{run_id}:{action}"


def parse_callback_data(value: str) -> tuple[str, str] | None:
    if not isinstance(value, str) or not value.startswith(CALLBACK_PREFIX):
        return None
    run_id, sep, action = value[len(CALLBACK_PREFIX):].rpartition(":")
    return (run_id, action) if sep and run_id and action in {"refresh", "cancel"} else None


__all__ = [
    "CALLBACK_PREFIX", "GatewayRun", "QQReloginChannel", "QQTransportError",
    "callback_data", "callback_signature", "connect_channel", "default_socket_path",
    "parse_callback_data",
]