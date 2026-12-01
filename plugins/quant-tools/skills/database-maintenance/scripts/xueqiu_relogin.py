"""QQ-assisted Xueqiu re-login helpers."""

from __future__ import annotations

if __name__ == "__main__":
    from common.report import run

    raise SystemExit(run(__file__))

import argparse
import hashlib
import os
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from common.project import load_env_file
from common import report

from xueqiu.accounts import XueqiuAccount, load_accounts, replace_account_token
from xueqiu.qq_delivery import send_qr, send_text
from xueqiu.login import (
    AccountIdentityMismatch,
    AuthenticationFailed,
    IdentityUnavailable,
    browser_proxy_options,
    capture_qr,
    clear_browser_session,
    open_qr_login,
    qr_expired,
    qr_state,
    refresh_qr,
    session_token,
    verify_token_account,
)


AUTH_ROOT = Path(".tmp/database-maintenance/xueqiu-auth")
DEFAULT_PROFILE_DIR = AUTH_ROOT / "browser"


class ReloginFailed(RuntimeError):
    """The login flow failed at a reported stage."""


def _report_account_failure(account: XueqiuAccount, reason: str) -> None:
    label = account.id
    print(f"xueqiu_account_result account={label} FAILED: {reason}", flush=True)


def check_accounts(
    *,
    env_path: str | Path = ".env", profile_dir: str | Path | None = None,
) -> bool:
    accounts = load_accounts(env_path)
    if not accounts:
        report.skip("No accounts configured; account verification was not performed")
        return True
    proxy = os.environ.get("XUEQIU_PROXY")
    validation_timeout = int(os.environ.get("XUEQIU_RELOGIN_VERIFY_TIMEOUT", "20"))

    success = True
    for account in accounts.values():
        print(f"xueqiu_account_check account={account.id}")
        try:
            if not account.token:
                raise AuthenticationFailed("Missing token")
            username = verify_token_account(
                account, proxy=proxy, timeout=validation_timeout,
            )
        except AuthenticationFailed as exc:
            reason = str(exc)
            try:
                print(f"xueqiu_relogin_start account={account.id} reason={reason}")
                username = playwright_relogin(
                    account, env_path=env_path, profile_dir=profile_dir,
                )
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


def _notify_qq(openid: str, text: str) -> None:
    try:
        send_text(openid, text)
    except Exception as exc:
        log_progress("qq_status_failed", error_type=type(exc).__name__)


def playwright_relogin(
    account: XueqiuAccount,
    *,
    env_path: str | Path = ".env",
    profile_dir: str | Path | None = None,
) -> str:
    qq_openid = (account.openid or "").strip()
    if not qq_openid:
        raise ReloginFailed("QQ relogin requires a bound private OpenID")
    from playwright.sync_api import sync_playwright


    accounts = load_accounts(env_path)
    if accounts.get(account.id) != account:
        raise ReloginFailed(f"{account.key} changed before browser login")
    log_progress("started", account=account.id, login_mode="qq")
    proxy = account.proxy_url or os.environ.get("XUEQIU_PROXY")
    browser_proxy = browser_proxy_options(proxy)
    profile_root = Path(profile_dir) if profile_dir is not None else Path(env_path).resolve().parent / DEFAULT_PROFILE_DIR
    account_key = hashlib.sha256(account.id.encode("utf-8")).hexdigest()
    account_profile = profile_root / f"account-{account_key}"
    account_profile.mkdir(parents=True, exist_ok=True)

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
                    context, account, timeout_ms=30_000, reject_session=True,
                )
            except AuthenticationFailed:
                stage = "discarding the existing session"
                clear_browser_session(context)
                verified = None
            session = "reused"
            if verified is None:
                session = "qr"
                stage = "opening QR login"
                page = context.pages[-1] if context.pages else context.new_page()
                open_qr_login(page)
                seen = set()
                for sequence in range(1, 6):
                    if seen:
                        stage = "refreshing the expired QR code"
                        refresh_qr(page)
                    stage = "capturing a fresh QR code"
                    with TemporaryDirectory(dir=account_profile.parent) as qr_dir:
                        qr_path, image = capture_qr(page, Path(qr_dir), sequence, seen)
                        stage = "sending the QR login QQ message"
                        _notify_qq(
                            qq_openid,
                            f"雪球登录状态已失效，请重新扫码验证。即将发送第 {sequence}/5 张二维码。",
                        )
                        send_qr(qq_openid, qr_path)
                    seen.add(image)
                    log_progress("qr_qq_sent", sequence=sequence)
                    next_poll = 0.0
                    while True:
                        stage = "waiting for QR login"
                        state = qr_state(page)
                        expired = state is not None and qr_expired(state)
                        if expired or state is None or time.monotonic() >= next_poll:
                            stage = "verifying the scanned account"
                            try:
                                verified = session_token(context, account, timeout_ms=15_000)
                            except IdentityUnavailable as exc:
                                # A transient identity endpoint failure must not abort a
                                # QR run before the user has finished scanning.
                                log_progress("identity_request_retry", error_type=type(exc).__name__)
                                verified = None
                            if verified is not None:
                                break
                            next_poll = time.monotonic() + 5
                        if expired:
                            log_progress("qr_expired", sequence=sequence)
                            if sequence == 5:
                                _notify_qq(
                                    qq_openid,
                                    "二维码未扫码，已连续 5 次过期，默认跳过本次重登录任务。",
                                )
                            break
                        page.wait_for_timeout(500)
                    if verified is not None:
                        break
                if verified is None:
                    raise ReloginFailed("All five QR codes expired; existing token was kept")

            token, username = verified
            stage = "saving the verified token"
            replace_account_token(env_path, account, token)
            _notify_qq(qq_openid, "雪球登录已成功，Token 已更新。")
            log_progress("completed", result="SUCCESS", session=session, token_saved=True)
            print("xueqiu_relogin_success=1", flush=True)
            return username
        except ReloginFailed:
            raise
        except Exception as exc:
            log_progress("completed", result="FAILED", stage_name=stage, error_type=type(exc).__name__)
            print("xueqiu_relogin_success=0", flush=True)
            detail = str(exc) if isinstance(exc, (AccountIdentityMismatch, IdentityUnavailable)) else type(exc).__name__
            raise ReloginFailed(f"{stage.capitalize()} failed: {detail}") from exc
        finally:
            try:
                context.close()
            except Exception as exc:
                log_progress("browser_cleanup_failed", error_type=type(exc).__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a QQ-assisted Xueqiu re-login.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--account", help="Registered XUEQIU_ACCOUNT_<ID> suffix")
    target.add_argument(
        "--check-accounts", action="store_true",
        help="Verify each account. Request QR login for missing or rejected tokens.",
    )
    parser.add_argument("--project-root", default=".", help="Target project directory.")
    parser.add_argument("--env-path", default=".env", help="Dotenv path relative to the project directory, or an absolute path.")
    parser.add_argument("--profile-dir", help="Root directory for persistent per-account login profiles")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    os.chdir(Path(args.project_root).expanduser())
    path = Path(args.env_path)
    load_env_file(path)
    try:
        if args.check_accounts:
            return 0 if check_accounts(
                env_path=path, profile_dir=args.profile_dir,
            ) else 1
        accounts = load_accounts(path)
        account = accounts.get(args.account)
        if account is None:
            raise ValueError("Xueqiu account is not registered in the project dotenv file")
        username = playwright_relogin(
            account, env_path=path, profile_dir=args.profile_dir,
        )
    except (ReloginFailed, ValueError) as exc:
        print(f"Xueqiu relogin failed: {exc}")
        return 1
    return 0 if username else 1
