"""QQ-assisted Xueqiu re-login helpers."""

from __future__ import annotations

if __name__ == "__main__":
    from common.report import run

    raise SystemExit(run(__file__))

import argparse
import hashlib
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from common.project import load_env_file
from common import report

from xueqiu.accounts import XueqiuAccount, load_accounts, replace_account_token
from xueqiu.qq_relogin import QQReloginController
from xueqiu.login import (
    AccountIdentityMismatch,
    AuthenticationFailed,
    IdentityUnavailable,
    browser_proxy_options,
    capture_qr,
    clear_browser_session,
    open_qr_login,
    qr_state,
    refresh_qr,
    session_token,
    verify_token_account,
)


AUTH_ROOT = Path(".tmp/database-maintenance/xueqiu-auth")
DEFAULT_PROFILE_DIR = AUTH_ROOT / "browser"


class QQReloginChannel(Protocol):
    """Adapter boundary implemented by the installed Hermes QQ integration."""

    def send_qr(self, openid: str, qr_path: Path, *, run_id: str, session_key: str) -> object: ...

    def send_controls(self, payload: dict[str, object]) -> object: ...

    def bind_controller(self, controller: QQReloginController) -> object: ...

    def close(self) -> object: ...


def connect_bound_qq(openid: str) -> tuple[QQReloginChannel, str]:
    """Connect the configured QQ binding without importing the gateway eagerly."""
    try:
        from xueqiu.qq_transport import connect_channel
        channel = connect_channel(openid)
    except Exception as exc:
        raise ReloginFailed(f"QQ channel connection failed ({type(exc).__name__})") from exc
    session_key = str(getattr(channel, "session_key", "")).strip()
    if not session_key:
        try:
            channel.close()
        except Exception:
            pass
        raise ReloginFailed("QQ channel did not provide a session key")
    return channel, session_key


class _LoginController(QQReloginController):
    """Serialize cancel authorization and the browser's claim to save a token."""

    def __init__(self):
        super().__init__()
        self._lock = threading.RLock()

    def authorize(self, event, *, now=None):
        with self._lock:
            return super().authorize(event, now=now)

    def finish(self, run_id):
        with self._lock:
            super().finish(run_id)

    def claim_verified(self, run):
        with self._lock:
            if not run.active:
                raise ReloginFailed("QQ relogin cancelled or expired; existing token was kept")
            if run.stale(time.monotonic()):
                raise ReloginFailed("QR login timed out")
            self.finish(run.run_id)


class ReloginFailed(RuntimeError):
    """The login flow failed at a reported stage."""


def _report_account_failure(account: XueqiuAccount, reason: str) -> None:
    label = f"{account.id} ({account.phone[-4:]})"
    print(f"xueqiu_account_result account={label} FAILED: {reason}", flush=True)


def check_accounts(
    *, total_timeout_seconds: int = 600,
    env_path: str | Path = ".env", profile_dir: str | Path | None = None,
) -> bool:
    accounts = load_accounts(env_path)
    if not accounts:
        report.skip("No accounts configured; account verification was not performed")
        return True
    proxy = os.environ.get("XUEQIU_PROXY")
    validation_timeout = int(os.environ.get("XUEQIU_RELOGIN_VERIFY_TIMEOUT", "20"))
    phones = {account.phone for account in accounts.values()}
    success = True
    for account in accounts.values():
        print(f"xueqiu_account_check account={account.id} phone_suffix={account.phone[-4:]}")
        try:
            if not account.token:
                raise AuthenticationFailed("Missing token")
            username = verify_token_account(
                account, proxy=proxy, timeout=validation_timeout, phones=phones,
            )
        except AuthenticationFailed as exc:
            reason = str(exc)
            try:
                print(f"xueqiu_relogin_start account={account.id} reason={reason}")
                username = playwright_relogin(
                    account, env_path=env_path, profile_dir=profile_dir,
                    total_timeout_seconds=total_timeout_seconds,
                )
                if username is None:
                    raise ReloginFailed("QR login timed out")
            except Exception as exc:
                detail = str(exc) if isinstance(exc, ReloginFailed) else f"Browser setup or cleanup failed ({type(exc).__name__})"
                _report_account_failure(account, f"{reason}. Relogin: {detail}")
                success = False
                continue
        except Exception as exc:
            detail = str(exc) if isinstance(exc, IdentityUnavailable) else type(exc).__name__
            _report_account_failure(account, f"Account verification: {detail}")
            success = False
            continue
        print(f"xueqiu_account_check_success account={account.id} username={username}")
    if not success:
        report.fail("One or more Xueqiu accounts failed verification")
    return success


def log_progress(stage: str, **details: object) -> None:
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    fields = " ".join(f"{key}={value}" for key, value in details.items())
    print(f"{timestamp} stage={stage} {fields}".rstrip(), flush=True)


def playwright_relogin(
    account: XueqiuAccount,
    *,
    env_path: str | Path = ".env",
    profile_dir: str | Path | None = None,
    total_timeout_seconds: int = 600,
) -> str | None:
    qq_openid = (account.qq_openid or "").strip()
    if not qq_openid:
        raise ReloginFailed("QQ relogin requires a bound private OpenID")
    from playwright.sync_api import sync_playwright

    phone = account.phone
    accounts = load_accounts(env_path)
    if accounts.get(account.id) != account:
        raise ReloginFailed(f"{account.key} changed before browser login")
    phones = {item.phone for item in accounts.values()}
    log_progress("started", phone_suffix=phone[-4:], account=account.id,
                 timeout_seconds=total_timeout_seconds, login_mode="qq")
    if total_timeout_seconds <= 0:
        raise ValueError("Login timeout must be positive")
    proxy = account.proxy_url or os.environ.get("XUEQIU_PROXY")
    browser_proxy = browser_proxy_options(proxy)
    profile_root = Path(profile_dir) if profile_dir is not None else Path(env_path).resolve().parent / DEFAULT_PROFILE_DIR
    account_key = hashlib.sha256(phone.encode("utf-8")).hexdigest()
    account_profile = profile_root / f"account-{account_key}"
    account_profile.mkdir(parents=True, exist_ok=True)
    qq_channel = None
    qq_controller = _LoginController()
    qq_run = None
    qq_refresh_requested = threading.Event()
    qq_cancel_requested = threading.Event()

    with sync_playwright() as playwright:
        try:
            context = playwright.chromium.launch_persistent_context(
                str(account_profile),
                channel="chrome",
                headless=False,
                proxy=browser_proxy,
                args=None if browser_proxy else ["--no-proxy-server"],
            )
        except Exception as exc:
            raise ReloginFailed(f"Launching the browser profile failed ({type(exc).__name__})") from exc
        stage = "browser session verification"
        try:
            try:
                verified = session_token(
                    context, account, timeout_ms=30_000, phones=phones, reject_session=True,
                )
            except AuthenticationFailed:
                stage = "discarding the existing session"
                clear_browser_session(context)
                verified = None
            if verified is not None:
                token, username = verified
                stage = "saving the verified token"
                replace_account_token(env_path, account, token)
                log_progress("completed", result="SUCCESS", session="reused", token_saved=True)
                print("xueqiu_relogin_success=1", flush=True)
                return username

            stage = "connecting the QQ channel"
            qq_channel, session_key = connect_bound_qq(qq_openid)
            stage = "opening QR login"
            page = context.pages[-1] if context.pages else context.new_page()
            open_qr_login(page)
            sequence = 1
            qr_expired = False
            qr_started_at = time.monotonic()
            deadline = qr_started_at + total_timeout_seconds
            qq_run = qq_controller.start(
                account_id=account.id, bound_openid=qq_openid, session_key=session_key,
                deadline=deadline, refresh=qq_refresh_requested.set, cancel=qq_cancel_requested.set,
            )
            qq_channel.bind_controller(qq_controller)

            def send_qr():
                with TemporaryDirectory(dir=account_profile.parent) as qr_dir:
                    qr_path = capture_qr(page, Path(qr_dir), sequence, deadline=deadline)
                    if qq_run.stale(time.monotonic()):
                        raise ReloginFailed("QQ relogin cancelled or expired; existing token was kept")
                    qq_channel.send_qr(qq_openid, qr_path, run_id=qq_run.run_id, session_key=session_key)

            stage = "sending the QR login QQ message"
            send_qr()
            log_progress("qr_qq_sent", sequence=sequence, run_id=qq_run.run_id)
            next_identity_poll = 0.0
            last_identity_error = None
            while time.monotonic() < deadline:
                if qq_cancel_requested.is_set():
                    raise ReloginFailed("QQ relogin cancelled; existing token was kept")
                stage = "waiting for QR login"
                page.wait_for_timeout(min(250, max(0, (deadline - time.monotonic()) * 1000)))
                if time.monotonic() >= deadline:
                    break
                verified = None
                if time.monotonic() >= next_identity_poll:
                    stage = "verifying the scanned account"
                    try:
                        verified = session_token(
                            context, account, timeout_ms=15_000, phones=phones, deadline=deadline,
                        )
                        last_identity_error = None
                    except IdentityUnavailable as exc:
                        last_identity_error = str(exc)
                        log_progress("identity_request_retry", reason=last_identity_error)
                    next_identity_poll = time.monotonic() + 5
                if time.monotonic() >= deadline:
                    break
                if verified is not None:
                    token, username = verified
                    stage = "saving the verified token"
                    qq_controller.claim_verified(qq_run)
                    replace_account_token(env_path, account, token)
                    log_progress("completed", result="SUCCESS", session="qr", token_saved=True)
                    print("xueqiu_relogin_success=1", flush=True)
                    return username

                state = qr_state(page, deadline=deadline)
                if not qr_expired and ("刷新二维码" in state or "失效" in state):
                    qr_expired = True
                    log_progress("qr_expired", sequence=sequence,
                                 qr_age_seconds=round(time.monotonic() - qr_started_at, 1))
                    stage = "sending QQ relogin controls"
                    qq_channel.send_controls(dict(qq_controller.controls(qq_run)))

                if qq_refresh_requested.is_set() and not qq_run.stale(time.monotonic()):
                    qq_refresh_requested.clear()
                    stage = "refreshing the QQ QR login"
                    refresh_qr(page, deadline=deadline)
                    sequence += 1
                    send_qr()
                    qr_started_at = time.monotonic()
                    qr_expired = False
                    log_progress("qr_refresh_qq_sent", sequence=sequence, run_id=qq_run.run_id)

            log_progress("completed", result="FAILED", reason="qr_login_timeout", timeout_seconds=total_timeout_seconds)
            print("xueqiu_relogin_success=0", flush=True)
            if last_identity_error:
                raise ReloginFailed(f"QR login timed out. Identity verification: {last_identity_error}")
            return None
        except ReloginFailed:
            raise
        except Exception as exc:
            log_progress("completed", result="FAILED", stage_name=stage, error_type=type(exc).__name__)
            print("xueqiu_relogin_success=0", flush=True)
            detail = str(exc) if isinstance(exc, (AccountIdentityMismatch, IdentityUnavailable)) else type(exc).__name__
            raise ReloginFailed(f"{stage.capitalize()} failed: {detail}") from exc
        finally:
            if qq_run is not None:
                qq_controller.finish(qq_run.run_id)
            if qq_channel is not None:
                try:
                    qq_channel.close()
                except Exception as exc:
                    log_progress("qq_channel_cleanup_failed", error_type=type(exc).__name__)
            try:
                context.close()
            except Exception as exc:
                log_progress("browser_cleanup_failed", error_type=type(exc).__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a QQ-assisted Xueqiu re-login.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("phone", nargs="?", help="Registered Xueqiu login phone")
    target.add_argument("--account", help="Registered XUEQIU_ACCOUNT_<ID> suffix")
    target.add_argument(
        "--check-accounts", action="store_true",
        help="Verify each account. Request QR login for missing or rejected tokens or a phone mismatch.",
    )
    parser.add_argument("--project-root", default=".", help="Target project directory.")
    parser.add_argument("--env-path", default=".env", help="Dotenv path relative to the project directory, or an absolute path.")
    parser.add_argument("--profile-dir", help="Root directory for persistent per-account login profiles")
    parser.add_argument("--timeout", type=int, help="Maximum login wait in seconds (default: XUEQIU_RELOGIN_TIMEOUT or 600).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    os.chdir(Path(args.project_root).expanduser())
    path = Path(args.env_path)
    load_env_file(path)
    try:
        timeout = args.timeout if args.timeout is not None else int(os.getenv("XUEQIU_RELOGIN_TIMEOUT", "600"))
        if args.check_accounts:
            return 0 if check_accounts(
                total_timeout_seconds=timeout, env_path=path, profile_dir=args.profile_dir,
            ) else 1
        accounts = load_accounts(path)
        account = (
            accounts.get(args.account) if args.account is not None else
            next((item for item in accounts.values() if item.phone == args.phone), None)
        )
        if account is None:
            raise ValueError("Xueqiu account is not registered in the project dotenv file")
        username = playwright_relogin(
            account, env_path=path, profile_dir=args.profile_dir, total_timeout_seconds=timeout,
        )
    except (ReloginFailed, ValueError) as exc:
        print(f"Xueqiu relogin failed: {exc}")
        return 1
    return 0 if username else 1
