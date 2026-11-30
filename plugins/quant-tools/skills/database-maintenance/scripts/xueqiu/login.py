"""Xueqiu identity verification and browser login primitives."""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import unquote

from .accounts import XueqiuAccount, parse_proxy_url
from .client import DEFAULT_USER_AGENT, build_xueqiu_opener


XUEQIU_ORIGIN = "https://www.xueqiu.com"
ACCOUNT_BIND_URL = f"{XUEQIU_ORIGIN}/account/bind/show.json"
USER_SHOW_URL = f"{XUEQIU_ORIGIN}/user/show.json"


class AuthenticationFailed(RuntimeError):
    """Xueqiu rejected the credentials."""


class AccountIdentityMismatch(AuthenticationFailed):
    """The authenticated account does not match the requested phone."""


class IdentityUnavailable(RuntimeError):
    """Identity could not be verified because the service or response failed."""


class NoIdentityRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _identity_payload(status: int, payload: object) -> dict:
    data = payload if isinstance(payload, dict) else {}
    code = str(data.get("error_code") or "0")
    if status == 401 or (
        (200 <= status < 300 or status in {400, 403}) and code in {"400013", "400016"}
    ):
        raise AuthenticationFailed(f"Identity endpoint rejected login (HTTP {status})")
    if not 200 <= status < 300:
        raise IdentityUnavailable(f"Identity endpoint returned HTTP {status}")
    if not isinstance(payload, dict) or code != "0":
        raise IdentityUnavailable("Identity endpoint returned an invalid response or API error")
    return data


def _request_json(
    url: str, token: str, *, proxy: str | None, timeout: float,
) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json",
            "Cookie": f"xq_a_token={token};xq-dj-token={token};xq_is_login=1",
        },
    )
    try:
        opener = build_xueqiu_opener(proxy, NoIdentityRedirect())
        with opener.open(request, timeout=timeout) as response:
            return _identity_payload(response.status, json.loads(response.read()))
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                payload = json.loads(exc.read())
            except (OSError, ValueError):
                payload = None
        return _identity_payload(exc.code, payload)
    except (OSError, ValueError) as exc:
        raise IdentityUnavailable(f"Identity request failed ({type(exc).__name__})") from exc


def _account_username(request_json: Callable[[str], dict], phone: str, phones: set[str]) -> str:
    telephone = str(request_json(ACCOUNT_BIND_URL).get("telephone") or "").strip()
    pattern = re.escape(telephone).replace(r"\*", r"\d")
    if not telephone or sum(char.isdigit() for char in telephone) < 4:
        raise IdentityUnavailable("Identity endpoint returned no usable phone")
    if not re.fullmatch(pattern, phone):
        raise AccountIdentityMismatch("Xueqiu account phone does not match the login target")
    candidates = phones | {phone}
    if sum(bool(re.fullmatch(pattern, candidate)) for candidate in candidates) > 1:
        raise IdentityUnavailable("Masked phone matches multiple configured accounts")
    profile = request_json(USER_SHOW_URL)
    username = str(profile.get("screen_name") or profile.get("name") or "").strip()
    if not username:
        raise IdentityUnavailable("Identity endpoint returned no username")
    return username


def request_timeout(timeout: float, deadline: float | None) -> float:
    remaining = timeout if deadline is None else min(timeout, deadline - time.monotonic())
    if remaining <= 0:
        raise IdentityUnavailable("Identity verification deadline reached")
    return remaining


def verify_token_account(
    account: XueqiuAccount, *, proxy: str | None, timeout: float, phones: set[str],
    deadline: float | None = None, candidate_token: str | None = None,
) -> str:
    token = account.token if candidate_token is None else candidate_token
    proxy = account.proxy_url or proxy

    def request_json(url: str) -> dict:
        return _request_json(url, token, proxy=proxy, timeout=request_timeout(timeout, deadline))

    return _account_username(request_json, account.phone, phones)


def _session_cookie(context) -> str:
    return next(
        (item["value"] for item in context.cookies([XUEQIU_ORIGIN]) if item["name"] == "xq_a_token"),
        "",
    )


def session_token(
    context, account: XueqiuAccount, *, timeout_ms: int, phones: set[str],
    deadline: float | None = None, reject_session: bool = False,
) -> tuple[str, str] | None:
    from playwright.sync_api import Error

    def request_json(url: str) -> dict:
        timeout = request_timeout(timeout_ms / 1000, deadline)
        try:
            response = context.request.get(url, timeout=timeout * 1000, max_redirects=0)
        except Error as exc:
            raise IdentityUnavailable("Browser identity request failed") from exc
        try:
            payload = response.json()
        except (Error, ValueError):
            payload = None
        return _identity_payload(response.status, payload)

    if not _session_cookie(context):
        return None
    try:
        _account_username(request_json, account.phone, phones)
        token = _session_cookie(context)
        if not token:
            return None
        username = verify_token_account(
            account, candidate_token=token, proxy=os.environ.get("XUEQIU_PROXY"),
            timeout=timeout_ms / 1000, deadline=deadline, phones=phones,
        )
    except AccountIdentityMismatch:
        raise
    except AuthenticationFailed:
        if reject_session:
            raise
        return None
    return token, username


def open_qr_login(page) -> None:
    page.goto(f"{XUEQIU_ORIGIN}/", wait_until="domcontentloaded", timeout=30_000)
    page.get_by_text("二维码登录", exact=True).filter(visible=True).first.click(timeout=30_000)


QR_WRAPPER = '[class*="index_qrcode__wrapper"]'
QR_EXPIRED = r"刷新二维码|已(?:经)?(?:失效|过期)|二维码(?:失效|过期)|^(?:失效|过期)$"


def qr_expired(state: str) -> bool:
    return re.search(QR_EXPIRED, state.strip()) is not None


# Read the visible canvas and capture its module grid in one browser operation.
# Comparing modules ignores PNG encoding, display size, margins and overlays.
_QR_SNAPSHOT = """({selector, expired, seen}) => {
    const wrapper = Array.from(document.querySelectorAll(selector)).reverse().find(
        el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
    if (!wrapper || new RegExp(expired).test(wrapper.innerText.trim())) return false;
    const canvas = wrapper.querySelector('canvas');
    if (!canvas || !canvas.getClientRects().length || !canvas.width || !canvas.height) return false;
    const {width: w, height: h} = canvas;
    const data = canvas.getContext('2d').getImageData(0, 0, w, h).data;
    const dark = (x, y) => {
        const i = 4 * (y * w + x);
        return data[i + 3] > 127 && data[i] < 128;
    };
    let left = w, right = -1, top = h, bottom = -1;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (dark(x, y)) {
        left = Math.min(left, x); right = Math.max(right, x);
        top = Math.min(top, y); bottom = Math.max(bottom, y);
    }
    if (right < left) return false;
    let run = 0;
    while (left + run <= right && dark(left + run, top)) run++;
    const width = right - left + 1, height = bottom - top + 1;
    const size = 17 + 4 * Math.round((7 * width / run - 17) / 4);
    if (!Number.isFinite(size) || size < 21 || size > 177) return false;
    const cell = (x, y) => dark(left + Math.floor((x + .5) * width / size),
                                 top + Math.floor((y + .5) * height / size));
    for (const [ox, oy] of [[0, 0], [size - 7, 0], [0, size - 7]]) {
        for (let y = 0; y < 7; y++) for (let x = 0; x < 7; x++) {
            const radius = Math.max(Math.abs(x - 3), Math.abs(y - 3));
            if (cell(ox + x, oy + y) !== (radius !== 2)) return false;
        }
    }
    let grid = '';
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) grid += cell(x, y) ? '1' : '0';
    if (seen.includes(grid)) return false;
    const image = document.createElement('canvas');
    image.width = image.height = Math.max(w, h) + 2 * Math.ceil(4 * width / size);
    const ctx = image.getContext('2d');
    ctx.fillStyle = 'white'; ctx.fillRect(0, 0, image.width, image.height);
    ctx.drawImage(canvas, (image.width - w) >> 1, (image.height - h) >> 1);
    return {grid, png: image.toDataURL('image/png').split(',')[1]};
}"""


def capture_qr(page, output_dir: Path, sequence: int, seen: set[str]) -> tuple[Path, str]:
    result = page.wait_for_function(
        _QR_SNAPSHOT, arg={"selector": QR_WRAPPER, "expired": QR_EXPIRED, "seen": list(seen)},
        polling=250, timeout=20_000,
    )
    try:
        snapshot = result.json_value()
    finally:
        result.dispose()
    path = output_dir / f"qrcode-{sequence}.png"
    path.write_bytes(base64.b64decode(snapshot["png"], validate=True))
    path.chmod(0o600)
    return path, snapshot["grid"]


def qr_state(page) -> str | None:
    from playwright.sync_api import TimeoutError

    wrapper = page.locator(QR_WRAPPER).filter(visible=True).last
    try:
        return wrapper.inner_text(timeout=5_000).strip()
    except TimeoutError:
        # A successful scan may remove the modal before the next identity poll.
        return None


def refresh_qr(page) -> None:
    from playwright.sync_api import TimeoutError

    refresh = page.get_by_text("点击刷新二维码", exact=True).filter(visible=True).last
    try:
        refresh.click(timeout=2_000)
    except TimeoutError:
        page.reload(wait_until="domcontentloaded", timeout=30_000)
        page.get_by_text("二维码登录", exact=True).filter(visible=True).last.click(timeout=30_000)


def browser_proxy_options(proxy: str | None) -> dict[str, str] | None:
    if not proxy:
        return None
    url = parse_proxy_url(proxy, "Xueqiu browser proxy")
    settings = {"server": f"{url.scheme}://{url.netloc.rsplit('@', 1)[-1]}"}
    if url.username is not None:
        settings.update(username=unquote(url.username), password=unquote(url.password or ""))
    return settings


def clear_browser_session(context) -> None:
    existing_pages = list(context.pages)
    page = context.new_page()
    for existing_page in existing_pages:
        existing_page.close()
    context.clear_cookies()
    devtools = context.new_cdp_session(page)
    try:
        for origin in (XUEQIU_ORIGIN, "https://xueqiu.com"):
            devtools.send("Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"})
    finally:
        devtools.detach()