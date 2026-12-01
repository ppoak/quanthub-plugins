"""Send a login QR to its bound QQ user without starting a gateway.

The invoking process supplies QQ_APP_ID and QQ_CLIENT_SECRET. Never look for
credentials in Hermes profiles. The standalone Hermes sender can fall back to
posting in a group, which is not appropriate for a login QR.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
from pathlib import Path


_API = "api.sgroup.qq.com"


def _post(host: str, endpoint: str, body: dict, field: str, token: str = "") -> str:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"QQBot {token}"
    conn = http.client.HTTPSConnection(host, timeout=20)
    try:
        conn.request("POST", endpoint, body=json.dumps(body).encode(), headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"QQ did not confirm {field} (HTTP {response.status})")
        result = json.loads(response.read())
    except (ValueError, OSError, http.client.HTTPException):
        raise RuntimeError(f"QQ did not confirm {field}") from None
    finally:
        conn.close()
    if isinstance(result, dict) and result.get("code", 0) == 0:
        value = result.get(field)
        if isinstance(value, str) and value.strip():
            return value
    raise RuntimeError(f"QQ did not confirm {field}")


def _access_token() -> str:
    app_id = os.environ.get("QQ_APP_ID")
    secret = os.environ.get("QQ_CLIENT_SECRET")
    if not app_id or not secret:
        raise RuntimeError("QQ_APP_ID and QQ_CLIENT_SECRET must be provided by the environment")
    return _post("bots.qq.com", "/app/getAppAccessToken", {
        "appId": app_id, "clientSecret": secret,
    }, "access_token")


def send_text(openid: str, text: str) -> None:
    """Send one confirmed private text message to the bound QQ user."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", openid):
        raise ValueError("Invalid private QQ OpenID")
    if not text.strip():
        raise ValueError("QQ message must not be empty")
    token = _access_token()
    _post(_API, f"/v2/users/{openid}/messages", {
        "msg_type": 0, "content": text,
    }, "id", token)


def send_qr(openid: str, path: Path) -> None:
    """Return only after QQ supplies a message ID; never retry an ambiguous send."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", openid):
        raise ValueError("Invalid private QQ OpenID")
    png = path.read_bytes()
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Expected a local PNG image")
    token = _access_token()
    recipient = f"/v2/users/{openid}"
    file_info = _post(_API, f"{recipient}/files", {
        "file_type": 1, "file_data": base64.b64encode(png).decode("ascii"), "srv_send_msg": False,
    }, "file_info", token)
    _post(_API, f"{recipient}/messages", {
        "msg_type": 7, "media": {"file_info": file_info},
    }, "id", token)
