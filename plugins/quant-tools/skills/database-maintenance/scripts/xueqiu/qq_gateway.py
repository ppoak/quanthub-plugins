"""Bridge between the private relogin IPC socket and the live QQ adapter."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import socket
from contextlib import suppress
from pathlib import Path
from typing import Any

from .qq_transport import (
    _sign,
    GatewayRun, callback_data, callback_signature, default_socket_path,
    parse_callback_data,
)

logger = logging.getLogger(__name__)


class XueqiuQQGateway:
    """Own the private relogin IPC endpoint and native QQ callback route."""

    def __init__(self, adapter: Any, *, socket_path: str | Path | None = None) -> None:
        self.adapter = adapter
        self.socket_path = Path(socket_path).expanduser() if socket_path else default_socket_path()
        self._server: asyncio.AbstractServer | None = None
        self._clients = set()
        self._runs: dict[str, GatewayRun] = {}
        self._previous_callback = getattr(adapter, "_interaction_callback", None)

    async def start(self) -> None:
        if self._server is not None:
            return
        self.socket_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = self.socket_path.parent.stat()
        if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
            raise PermissionError("Unsafe socket directory")
        # Explicit bind: asyncio's path= mode may unlink a live Unix socket.
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(self.socket_path))
            os.chmod(self.socket_path, 0o600)
            self._inode = self.socket_path.lstat().st_ino
            self._server = await asyncio.start_unix_server(self._handle_client, sock=listener)
        except BaseException:
            listener.close()
            raise
        self.adapter.set_interaction_callback(self._interaction_callback)

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        await self._server.wait_closed()
        self._server = None
        for writer in tuple(self._clients):
            writer.close()
        self._runs.clear()
        try:
            if self.socket_path.lstat().st_ino == self._inode:
                self.socket_path.unlink()
        except FileNotFoundError:
            pass
        if self.adapter._interaction_callback == self._interaction_callback:
            self.adapter.set_interaction_callback(self._previous_callback)

    async def _receipt(self, writer, result):
        # Hermes can synthesize message_id locally when QQ omits id. Only acknowledge
        # the ID actually returned by QQ; never include adapter errors/credentials.
        raw = getattr(result, "raw_response", None)
        mid = raw.get("id") if isinstance(raw, dict) else None
        if result.success is not True or not isinstance(mid, str) or not mid.strip() or mid != result.message_id:
            await self._reply(writer, ok=False, error="QQ send not confirmed")
        else:
            await self._reply(writer, ok=True, message_id=mid)

    async def _reply(self, writer: asyncio.StreamWriter, **payload: Any) -> None:
        writer.write((json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        await writer.drain()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._clients.add(writer)
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    return
                if len(raw) > 65536:
                    await self._reply(writer, ok=False, error="request too large")
                    continue
                try:
                    request = json.loads(raw)
                except (ValueError, TypeError):
                    await self._reply(writer, ok=False, error="malformed JSON")
                    continue
                try:
                    await self._handle_request(request, writer)
                except ConnectionError:
                    return
                except Exception as exc:
                    logger.warning("Xueqiu QQ IPC request rejected: %s", type(exc).__name__)
                    await self._reply(writer, ok=False, error="request rejected")
                if isinstance(request, dict) and request.get("operation") == "close":
                    return
        finally:
            self._clients.discard(writer)
            for run_id, run in list(self._runs.items()):
                if run.writer is writer:
                    self._runs.pop(run_id, None)
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    async def _handle_request(self, request: dict[str, Any], writer: asyncio.StreamWriter) -> None:
        if request.get("kind") != "request":
            await self._reply(writer, ok=False, error="unsupported message kind")
            return
        operation = request.get("operation")
        openid = str(request.get("openid") or "").strip()
        if not openid:
            await self._reply(writer, ok=False, error="missing openid")
            return
        if operation in {"send_qr", "send_controls"} and self.adapter._guess_chat_type(openid) != "c2c":
            await self._reply(writer, ok=False, error="Private QQ route required")
            return
        if operation == "send_qr" or (operation == "send_controls" and request.get("callback_secret")):
            run_id = str(request.get("run_id") or "")
            session_key = str(request.get("session_key") or "")
            raw_secret = str(request.get("callback_secret") or "")
            if not run_id or not session_key or not raw_secret:
                await self._reply(writer, ok=False, error="missing relogin binding")
                return
            secret = base64.urlsafe_b64decode(raw_secret.encode())
            expected = {"run_id": run_id, "openid": openid, "session_key": session_key}
            if not hmac_compare(_sign(secret, expected), str(request.get("callback_signature") or "")):
                await self._reply(writer, ok=False, error="invalid relogin binding")
                return
            previous = self._runs.get(run_id)
            if previous and (previous.writer is not writer or previous.openid != openid or previous.session_key != session_key or previous.secret != secret):
                await self._reply(writer, ok=False, error="Run already bound")
                return
            if not previous:
                self._runs[run_id] = GatewayRun(run_id=run_id, openid=openid, session_key=session_key, secret=secret, writer=writer)
            if operation == "send_qr":
                result = await self.adapter.send_image_file(openid, str(request.get("qr_path") or ""), caption="雪球登录二维码")
                await self._receipt(writer, result)
                return
        if operation == "send_controls":
            run = self._runs.get(str(request.get("run_id") or ""))
            if run is None or run.writer is not writer or run.openid != openid or run.session_key != str(request.get("session_key") or ""):
                await self._reply(writer, ok=False, error="stale relogin run")
                return
            from plugins.platforms.qqbot.keyboards import _single_row_keyboard
            keyboard = _single_row_keyboard(
                "xueqiu_relogin",
                ("refresh", "刷新二维码", "已刷新", callback_data(run.run_id, "refresh"), 1),
                ("cancel", "取消续登", "已取消", callback_data(run.run_id, "cancel"), 0),
            )
            result = await self.adapter.send_with_keyboard(openid, "请选择刷新二维码或取消本次续登。", keyboard)
            await self._receipt(writer, result)
            return
        if operation == "close":
            run_id = str(request.get("run_id") or "")
            if run_id in self._runs and self._runs[run_id].writer is writer:
                self._runs.pop(run_id)
            await self._reply(writer, ok=True)
            return
        await self._reply(writer, ok=False, error="unsupported operation")

    async def _interaction_callback(self, event: Any) -> None:
        value = str(getattr(event, "button_data", ""))
        parsed = parse_callback_data(value)
        if parsed is None:
            if value.startswith("xueqiu_relogin:"):
                # A malformed/stale integration button must not reach the model.
                return
            # Other native buttons retain the adapter's normal behavior.
            if self._previous_callback is not None:
                await self._previous_callback(event)
            return
        run_id, action = parsed
        run = self._runs.get(run_id)
        if run is None or getattr(event, "scene", "") != "c2c" or str(getattr(event, "operator_openid", "")) != run.openid:
            return
        event_id = str(getattr(event, "id", "") or "")
        if not event_id or event_id in run.seen_clicks:
            return
        run.seen_clicks.add(event_id)
        await self._reply(run.writer, kind="callback", run_id=run_id, openid=run.openid,
                          session_key=run.session_key, action=action,
                          button_data=str(getattr(event, "button_data", "")),
                          signature=callback_signature(run, action))


def hmac_compare(left: str, right: str) -> bool:
    import hmac
    return hmac.compare_digest(left, right)


def install_xueqiu_gateway(adapter: Any, *, socket_path: str | Path | None = None) -> XueqiuQQGateway:
    """Create the gateway bridge; caller owns its async ``start``/``close`` lifecycle."""
    return XueqiuQQGateway(adapter, socket_path=socket_path)


__all__ = ["XueqiuQQGateway", "install_xueqiu_gateway"]