import hashlib
import os
import unittest
from unittest.mock import patch

from security import (
    LOGIN_RATE_WINDOW_SECONDS,
    _LOGIN_FAILURES,
    _LOGIN_LOCK,
    create_session_token,
    hash_password,
    login_retry_after,
    needs_password_rehash,
    read_session_token,
    record_login_failure,
    verify_password,
)


class PasswordSecurityTests(unittest.TestCase):
    def test_login_rate_limit_storage_is_bounded_and_account_keys_are_obscured(self):
        with _LOGIN_LOCK:
            _LOGIN_FAILURES.clear()
        try:
            with patch("security.MAX_LOGIN_BUCKETS", 12), patch("security._LOGIN_CLEANUP_INTERVAL", 1):
                for index in range(40):
                    record_login_failure(f"192.0.2.{index}", f"private-user-{index}", now=1000)
                self.assertLessEqual(len(_LOGIN_FAILURES), 12)
                self.assertFalse(any("private-user" in key for key in _LOGIN_FAILURES))
                for _ in range(5):
                    record_login_failure("192.0.2.39", "private-user-39", now=2000)
                self.assertEqual(login_retry_after("192.0.2.39", "private-user-39", now=2001), LOGIN_RATE_WINDOW_SECONDS - 1)
                record_login_failure("192.0.2.100", "new-user", now=2000 + LOGIN_RATE_WINDOW_SECONDS + 1)
                self.assertLessEqual(len(_LOGIN_FAILURES), 12)
        finally:
            with _LOGIN_LOCK:
                _LOGIN_FAILURES.clear()

    def test_salted_hash_verifies_without_storing_plaintext(self):
        stored = hash_password("correct horse battery staple")
        self.assertNotEqual(stored, "correct horse battery staple")
        self.assertTrue(verify_password("correct horse battery staple", stored))
        self.assertFalse(verify_password("wrong password", stored))
        self.assertFalse(needs_password_rehash(stored))

    def test_legacy_hash_is_verified_and_marked_for_upgrade(self):
        legacy = hashlib.sha256(b"legacy-demo-password").hexdigest()
        self.assertTrue(verify_password("legacy-demo-password", legacy))
        self.assertTrue(needs_password_rehash(legacy))


class SignedSessionTests(unittest.TestCase):
    def test_signed_session_is_valid_and_tampering_is_rejected(self):
        with patch.dict(os.environ, {"APP_SECRET_KEY": "test-secret-key-for-unit-tests-32-bytes-minimum"}):
            token = create_session_token(42, now=1_700_000_000)
            self.assertEqual(read_session_token(token, now=1_700_000_001), 42)
            self.assertIsNone(read_session_token(token + "x", now=1_700_000_001))
            self.assertIsNone(read_session_token("42", now=1_700_000_001))

    def test_expired_session_is_rejected(self):
        issued_at = 1_700_000_000
        with patch.dict(os.environ, {"APP_SECRET_KEY": "test-secret-key-for-unit-tests-32-bytes-minimum"}):
            token = create_session_token(7, now=issued_at)
            self.assertIsNone(read_session_token(token, now=issued_at + 12 * 60 * 60 + 1))

    def test_password_change_revokes_existing_session(self):
        with patch.dict(os.environ, {"APP_SECRET_KEY": "test-secret-key-for-unit-tests-32-bytes-minimum"}):
            old_password_hash = hash_password("old secure password")
            new_password_hash = hash_password("new secure password")
            token = create_session_token(8, credential_version=old_password_hash)
            self.assertEqual(read_session_token(token, credential_version=old_password_hash), 8)
            self.assertIsNone(read_session_token(token, credential_version=new_password_hash))


if __name__ == "__main__":
    unittest.main()
