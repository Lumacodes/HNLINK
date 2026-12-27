"""
Unit and security tests for AES-256-GCM SecureCredentialStore.
Verifies:
- Encryption and decryption round-trip.
- Fresh 12-byte random nonces for every write.
- Wrong-key rejection (fails closed).
- Ciphertext tampering and invalid authentication tag detection.
- Missing encryption key fails closed (no plaintext fallback).
- Insecure keyring backend rejection.
- OS Keyring operation and key retrieval.
- Persistence across application restarts.
- Legacy RC2 credential store migration and failure recovery.
- Owner-only POSIX file permissions (0600).
- Atomic file writes without corruption.
- Zero credential leakage into application logs.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import shutil
import stat
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.credential_store import (
    SecureCredentialStore,
    derive_32byte_key,
    generate_encryption_key,
    is_secure_keyring_backend,
    AAD_IDENTIFIER,
    FORMAT_VERSION,
    ALGORITHM,
)


class TestCredentialStoreAESGCM(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.store_path = os.path.join(self.temp_dir, "test_credentials_store.json")
        self.test_key = generate_encryption_key()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_encryption_decryption_round_trip(self):
        """Standard save and load round-trip succeeds with identical credentials."""
        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        saved, err = store.save_credentials(
            access_token="access_token_12345",
            refresh_token="refresh_token_67890",
        )
        self.assertTrue(saved, f"Saving credentials failed: {err}")
        self.assertTrue(os.path.exists(self.store_path))

        loaded = store.load_credentials()
        self.assertEqual(loaded.get("access_token"), "access_token_12345")
        self.assertEqual(loaded.get("refresh_token"), "refresh_token_67890")

    def test_different_nonces_for_different_writes(self):
        """Every encryption operation must use a fresh, unique 12-byte nonce."""
        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)

        store.save_credentials("token_1", "refresh_1")
        with open(self.store_path, "r", encoding="utf-8") as f:
            envelope1 = json.load(f)

        store.save_credentials("token_1", "refresh_1")
        with open(self.store_path, "r", encoding="utf-8") as f:
            envelope2 = json.load(f)

        nonce1 = envelope1["nonce"]
        nonce2 = envelope2["nonce"]
        self.assertNotEqual(nonce1, nonce2, "Nonces must be unique across encryption operations")
        self.assertEqual(len(base64.b64decode(nonce1)), 12, "Nonce must be exactly 12 bytes")
        self.assertEqual(len(base64.b64decode(nonce2)), 12, "Nonce must be exactly 12 bytes")

    def test_wrong_key_rejection(self):
        """Attempting to decrypt with an incorrect key fails closed and returns empty credentials."""
        store1 = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        saved, _ = store1.save_credentials("secret_token_abc", "refresh_secret_xyz")
        self.assertTrue(saved)

        wrong_key = generate_encryption_key()
        store2 = SecureCredentialStore(store_path=self.store_path, encryption_key=wrong_key)
        loaded = store2.load_credentials()
        self.assertEqual(loaded, {}, "Wrong key must return empty dict (fail-closed)")

    def test_ciphertext_tampering_rejection(self):
        """Tampering with a single bit of ciphertext must cause authentication failure."""
        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        store.save_credentials("secret_token_abc", "refresh_secret_xyz")

        with open(self.store_path, "r", encoding="utf-8") as f:
            envelope = json.load(f)

        raw_data = bytearray(base64.b64decode(envelope["data"]))
        raw_data[0] ^= 0x01  # Flip one bit
        envelope["data"] = base64.b64encode(bytes(raw_data)).decode("ascii")

        with open(self.store_path, "w", encoding="utf-8") as f:
            json.dump(envelope, f)

        loaded = store.load_credentials()
        self.assertEqual(loaded, {}, "Tampered ciphertext must fail authentication and return empty dict")

    def test_invalid_authentication_tag_rejection(self):
        """Tampering with the GCM authentication tag must fail decryption."""
        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        store.save_credentials("secret_token_abc", "refresh_secret_xyz")

        with open(self.store_path, "r", encoding="utf-8") as f:
            envelope = json.load(f)

        raw_data = bytearray(base64.b64decode(envelope["data"]))
        # GCM tag is the last 16 bytes
        raw_data[-1] ^= 0xFF
        envelope["data"] = base64.b64encode(bytes(raw_data)).decode("ascii")

        with open(self.store_path, "w", encoding="utf-8") as f:
            json.dump(envelope, f)

        loaded = store.load_credentials()
        self.assertEqual(loaded, {}, "Tampered authentication tag must cause fail-closed rejection")

    def test_missing_encryption_key_fails_closed(self):
        """When no encryption key is available, save and load must fail closed without plaintext fallback."""
        with patch.dict(os.environ, {}, clear=True), patch("src.credential_store.is_secure_keyring_backend", return_value=False):
            store = SecureCredentialStore(store_path=self.store_path, encryption_key=None)

            saved, err = store.save_credentials("token", "refresh")
            self.assertFalse(saved, "Saving without key must fail")
            self.assertIn("fail-closed", err.lower())
            self.assertFalse(os.path.exists(self.store_path), "No file should be written when key is missing")

            loaded = store.load_credentials()
            self.assertEqual(loaded, {}, "Loading without key must return empty dict")

    def test_no_plaintext_or_base64_fallback(self):
        """File must never contain plaintext tokens or raw unencrypted JSON."""
        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        store.save_credentials("super_sensitive_token", "super_sensitive_refresh")

        with open(self.store_path, "r", encoding="utf-8") as f:
            raw_text = f.read()

        self.assertNotIn("super_sensitive_token", raw_text)
        self.assertNotIn("super_sensitive_refresh", raw_text)

        # Check envelope metadata
        envelope = json.loads(raw_text)
        self.assertEqual(envelope["version"], FORMAT_VERSION)
        self.assertEqual(envelope["algorithm"], ALGORITHM)
        self.assertTrue(envelope["nonce"])
        self.assertTrue(envelope["data"])

    def test_insecure_keyring_backend_rejection(self):
        """Insecure or mock keyring backends must be rejected."""
        mock_insecure = MagicMock()
        mock_insecure.__class__.__name__ = "PlaintextKeyring"
        mock_insecure.__class__.__module__ = "keyrings.alt.file"
        mock_insecure.priority = 1

        self.assertFalse(is_secure_keyring_backend(mock_insecure))

        mock_fail = MagicMock()
        mock_fail.__class__.__name__ = "Keyring"
        mock_fail.__class__.__module__ = "keyring.backends.fail"
        mock_fail.priority = 0

        self.assertFalse(is_secure_keyring_backend(mock_fail))

        # Secure backend
        mock_secure = MagicMock()
        mock_secure.__class__.__name__ = "Keyring"
        mock_secure.__class__.__module__ = "keyring.backends.macOS"
        mock_secure.priority = 5

        self.assertTrue(is_secure_keyring_backend(mock_secure))

    def test_os_keyring_key_resolution_and_operation(self):
        """When OS Keyring is available and secure, encryption keys can be managed automatically."""
        mock_keyring_store = {}

        def mock_get(service, username):
            return mock_keyring_store.get(f"{service}:{username}")

        def mock_set(service, username, password):
            mock_keyring_store[f"{service}:{username}"] = password

        with patch.dict(os.environ, {}, clear=True), \
             patch("src.credential_store.is_secure_keyring_backend", return_value=True), \
             patch("keyring.get_password", side_effect=mock_get), \
             patch("keyring.set_password", side_effect=mock_set):

            store1 = SecureCredentialStore(store_path=self.store_path)
            saved, _ = store1.save_credentials("keyring_token", "keyring_refresh")
            self.assertTrue(saved)

            # Master key must have been generated and stored in keyring
            self.assertIn("hn_link:aes_gcm_master_key", mock_keyring_store)

            # Read back with fresh store instance
            store2 = SecureCredentialStore(store_path=self.store_path)
            loaded = store2.load_credentials()
            self.assertEqual(loaded.get("access_token"), "keyring_token")
            self.assertEqual(loaded.get("refresh_token"), "keyring_refresh")

    def test_persistence_across_restarts(self):
        """Store can be opened by independent instances pointing to the same file and key."""
        store1 = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        store1.save_credentials("restart_token_1", "restart_refresh_1")

        del store1

        store2 = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        loaded = store2.load_credentials()
        self.assertEqual(loaded.get("access_token"), "restart_token_1")
        self.assertEqual(loaded.get("refresh_token"), "restart_refresh_1")

    def test_legacy_rc2_encrypted_migration(self):
        """Legacy RC2 store (custom XOR/HMAC) is safely migrated to AES-256-GCM with backup."""
        legacy_key = "legacy-passphrase-key"
        legacy_payload = {"access_token": "legacy_token_123", "refresh_token": "legacy_refresh_456"}
        raw_bytes = json.dumps(legacy_payload).encode("utf-8")

        # Create legacy RC2 format
        legacy_key_bytes = legacy_key.encode("utf-8")
        mac = hmac.new(legacy_key_bytes, raw_bytes, hashlib.sha256).digest()
        key_hash = hashlib.sha256(legacy_key_bytes).digest()
        xor_data = bytearray(len(raw_bytes))
        for i, b in enumerate(raw_bytes):
            xor_data[i] = b ^ key_hash[i % len(key_hash)]

        legacy_envelope = {
            "encrypted": True,
            "mac": base64.b64encode(mac).decode("ascii"),
            "data": base64.b64encode(bytes(xor_data)).decode("ascii"),
        }

        with open(self.store_path, "w", encoding="utf-8") as f:
            json.dump(legacy_envelope, f)

        # Run migration with legacy key configured in environment
        with patch.dict(os.environ, {"HN_LINK_ENCRYPTION_KEY": legacy_key}):
            store = SecureCredentialStore(store_path=self.store_path)
            loaded = store.load_credentials()

            self.assertEqual(loaded.get("access_token"), "legacy_token_123")
            self.assertEqual(loaded.get("refresh_token"), "legacy_refresh_456")

            # Verify backup was created
            backup_path = f"{self.store_path}.v1.bak"
            self.assertTrue(os.path.exists(backup_path))
            mode = stat.S_IMODE(os.stat(backup_path).st_mode)
            self.assertEqual(mode, 0o600)

            # Verify store file is now version 2 AES-256-GCM
            with open(self.store_path, "r", encoding="utf-8") as f:
                new_envelope = json.load(f)
            self.assertEqual(new_envelope["version"], FORMAT_VERSION)
            self.assertEqual(new_envelope["algorithm"], ALGORITHM)

    def test_legacy_rc2_unencrypted_migration(self):
        """Legacy RC2 unencrypted store (base64 JSON) is migrated to AES-256-GCM."""
        legacy_payload = {"access_token": "plain_token_abc", "refresh_token": "plain_refresh_xyz"}
        raw_bytes = json.dumps(legacy_payload).encode("utf-8")
        legacy_envelope = {
            "encrypted": False,
            "data": base64.b64encode(raw_bytes).decode("ascii"),
        }

        with open(self.store_path, "w", encoding="utf-8") as f:
            json.dump(legacy_envelope, f)

        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        loaded = store.load_credentials()

        self.assertEqual(loaded.get("access_token"), "plain_token_abc")
        self.assertEqual(loaded.get("refresh_token"), "plain_refresh_xyz")

        # Verify new format
        with open(self.store_path, "r", encoding="utf-8") as f:
            new_envelope = json.load(f)
        self.assertEqual(new_envelope["version"], FORMAT_VERSION)
        self.assertEqual(new_envelope["algorithm"], ALGORITHM)

    def test_migration_failure_preserves_original_file(self):
        """If legacy decryption fails (e.g. wrong key/corrupted), original file is preserved."""
        corrupted_legacy = {
            "encrypted": True,
            "mac": base64.b64encode(b"invalid_mac_32_bytes_long_123456").decode("ascii"),
            "data": base64.b64encode(b"corrupted_data").decode("ascii"),
        }

        with open(self.store_path, "w", encoding="utf-8") as f:
            json.dump(corrupted_legacy, f)

        with patch.dict(os.environ, {"HN_LINK_ENCRYPTION_KEY": "some-key"}):
            store = SecureCredentialStore(store_path=self.store_path)
            loaded = store.load_credentials()
            self.assertEqual(loaded, {})

            # Original file contents must be preserved
            with open(self.store_path, "r", encoding="utf-8") as f:
                current_data = json.load(f)
            self.assertEqual(current_data, corrupted_legacy)

    def test_file_permissions_are_0600(self):
        """Credential file must have owner-only 0600 permissions."""
        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        store.save_credentials("token", "refresh")

        file_stat = os.stat(self.store_path)
        mode = stat.S_IMODE(file_stat.st_mode)
        self.assertEqual(mode, 0o600, f"Expected 0600 mode, got {oct(mode)}")

    def test_atomic_file_replacement_cleans_tmp(self):
        """Temporary file is replaced atomically and does not leave leftover .tmp file."""
        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        store.save_credentials("token", "refresh")

        temp_path = f"{self.store_path}.tmp"
        self.assertFalse(os.path.exists(temp_path), "Temp file must be removed after atomic replace")

    def test_no_credential_leakage_into_logs(self):
        """Log records must never contain access or refresh token contents."""
        log_stream = []
        handler = logging.Handler()
        handler.emit = lambda record: log_stream.append(record.getMessage())
        logging.getLogger("src.credential_store").addHandler(handler)

        secret_token = "SECRET_LEAK_TOKEN_9999"
        secret_refresh = "SECRET_LEAK_REFRESH_8888"

        store = SecureCredentialStore(store_path=self.store_path, encryption_key=self.test_key)
        store.save_credentials(secret_token, secret_refresh)
        store.load_credentials()

        for log_msg in log_stream:
            self.assertNotIn(secret_token, log_msg)
            self.assertNotIn(secret_refresh, log_msg)


if __name__ == "__main__":
    unittest.main()
