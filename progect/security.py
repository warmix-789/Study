"""Password hashing and signed browser sessions for the schedule app."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import secrets
import time
from collections import OrderedDict, deque
from pathlib import Path
from threading import Lock
from typing import Optional

PASSWORD_ITERATIONS = 310_000
SESSION_TTL_SECONDS = 12 * 60 * 60
LOGIN_RATE_WINDOW_SECONDS = 15 * 60
LOGIN_ACCOUNT_MAX_FAILURES = 5
LOGIN_IP_MAX_FAILURES = 30
MAX_LOGIN_BUCKETS = 10_000
_LOGIN_CLEANUP_INTERVAL = 64
_LOGIN_FAILURES: OrderedDict[str, deque[float]] = OrderedDict()
_LOGIN_LOCK = Lock()
_LOGIN_RECORD_COUNT = 0
_LOGIN_BUCKET_SECRET = secrets.token_bytes(32)
_SECRET_PATH = Path(__file__).with_name(".session-secret")


def _login_bucket_keys(remote_addr: str, username: str) -> tuple[str, str]:
    remote_addr = str(remote_addr or "unknown")[:64]
    normalized_username = str(username or "").strip().casefold()[:120]
    account_digest = hmac.new(
        _LOGIN_BUCKET_SECRET,
        f"{remote_addr}:{normalized_username}".encode("utf-8", "replace"),
        hashlib.sha256,
    ).hexdigest()
    return f"ip:{remote_addr}", f"account:{account_digest}"


def _prune_login_buckets(now: float) -> None:
    expired_keys = []
    for key, bucket in _LOGIN_FAILURES.items():
        _prune_login_bucket(bucket, now)
        if not bucket:
            expired_keys.append(key)
    for key in expired_keys:
        _LOGIN_FAILURES.pop(key, None)
    while len(_LOGIN_FAILURES) > MAX_LOGIN_BUCKETS:
        _LOGIN_FAILURES.popitem(last=False)


def _prune_login_bucket(bucket: deque[float], now: float) -> None:
    while bucket and now - bucket[0] >= LOGIN_RATE_WINDOW_SECONDS:
        bucket.popleft()


def login_retry_after(remote_addr: str, username: str, *, now: Optional[float] = None) -> int:
    """Return seconds until another login attempt is allowed, or zero."""
    current = time.monotonic() if now is None else now
    keys = _login_bucket_keys(remote_addr, username)
    limits = (LOGIN_IP_MAX_FAILURES, LOGIN_ACCOUNT_MAX_FAILURES)
    with _LOGIN_LOCK:
        for key, limit in zip(keys, limits):
            bucket = _LOGIN_FAILURES.get(key)
            if bucket is None:
                continue
            _prune_login_bucket(bucket, current)
            if not bucket:
                _LOGIN_FAILURES.pop(key, None)
                continue
            _LOGIN_FAILURES.move_to_end(key)
            if len(bucket) >= limit:
                return max(1, int(LOGIN_RATE_WINDOW_SECONDS - (current - bucket[0])))
    return 0


def record_login_failure(remote_addr: str, username: str, *, now: Optional[float] = None) -> None:
    global _LOGIN_RECORD_COUNT
    current = time.monotonic() if now is None else now
    with _LOGIN_LOCK:
        _LOGIN_RECORD_COUNT += 1
        if _LOGIN_RECORD_COUNT % _LOGIN_CLEANUP_INTERVAL == 0 or len(_LOGIN_FAILURES) >= MAX_LOGIN_BUCKETS:
            _prune_login_buckets(current)
        for key in _login_bucket_keys(remote_addr, username):
            bucket = _LOGIN_FAILURES.setdefault(key, deque())
            _prune_login_bucket(bucket, current)
            bucket.append(current)
            _LOGIN_FAILURES.move_to_end(key)
        while len(_LOGIN_FAILURES) > MAX_LOGIN_BUCKETS:
            _LOGIN_FAILURES.popitem(last=False)


def clear_login_failures(remote_addr: str, username: str) -> None:
    with _LOGIN_LOCK:
        _LOGIN_FAILURES.pop(_login_bucket_keys(remote_addr, username)[1], None)


def _session_secret() -> bytes:
    configured = os.getenv("APP_SECRET_KEY")
    if configured:
        return configured.encode("utf-8")

    try:
        secret = _SECRET_PATH.read_bytes()
        if len(secret) >= 32:
            return secret
    except FileNotFoundError:
        pass

    secret = secrets.token_bytes(48)
    try:
        with _SECRET_PATH.open("xb") as secret_file:
            secret_file.write(secret)
        try:
            _SECRET_PATH.chmod(0o600)
        except OSError:
            pass
        return secret
    except FileExistsError:
        secret = _SECRET_PATH.read_bytes()
        if len(secret) >= 32:
            return secret
        raise RuntimeError("Session secret file is invalid; remove it and restart the app.")


def hash_password(password: str) -> str:
    """Create a salted, deliberately slow PBKDF2-SHA256 password hash."""
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
    derived_text = base64.urlsafe_b64encode(derived).decode("ascii").rstrip("=")
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt_text}${derived_text}"


def verify_password(password: str, stored_hash: Optional[str]) -> bool:
    """Verify current PBKDF2 hashes and legacy unsalted SHA-256 hashes."""
    if not stored_hash:
        return False

    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            _, rounds_text, salt_text, expected_text = stored_hash.split("$", 3)
            rounds = int(rounds_text)
            if rounds < 100_000 or rounds > 2_000_000:
                return False
            salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
            expected = base64.urlsafe_b64decode(expected_text + "=" * (-len(expected_text) % 4))
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
            return hmac.compare_digest(actual, expected)
        except (ValueError, TypeError, binascii.Error):
            return False

    # Existing accounts use this format; it is accepted only so successful logins
    # can be upgraded automatically to PBKDF2 without resetting everyone's password.
    legacy = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy, stored_hash)


def needs_password_rehash(stored_hash: Optional[str]) -> bool:
    return not bool(stored_hash and stored_hash.startswith("pbkdf2_sha256$"))


def _credential_marker(credential_version: Optional[str]) -> str:
    if credential_version is None:
        return "-"
    return hmac.new(
        _session_secret(), credential_version.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:24]


def create_session_token(
    user_id: int,
    *,
    credential_version: Optional[str] = None,
    now: Optional[int] = None,
) -> str:
    issued_at = int(time.time() if now is None else now)
    payload = (
        f"{int(user_id)}:{issued_at + SESSION_TTL_SECONDS}:"
        f"{_credential_marker(credential_version)}:{secrets.token_urlsafe(12)}"
    )
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")
    signature = hmac.new(_session_secret(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def read_session_token(
    token: Optional[str],
    *,
    credential_version: Optional[str] = None,
    now: Optional[int] = None,
) -> Optional[int]:
    if not token or len(token) > 512 or "." not in token:
        return None
    try:
        encoded, supplied_signature = token.rsplit(".", 1)
        expected_signature = hmac.new(
            _session_secret(), encoded.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(supplied_signature, expected_signature):
            return None
        payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
        user_id_text, expires_text, marker, _nonce = payload.split(":", 3)
        user_id, expires_at = int(user_id_text), int(expires_text)
        current_time = int(time.time() if now is None else now)
        if user_id <= 0 or expires_at <= current_time:
            return None
        if credential_version is not None and not hmac.compare_digest(
            marker, _credential_marker(credential_version)
        ):
            return None
        return user_id
    except (ValueError, UnicodeDecodeError, TypeError, binascii.Error):
        return None
