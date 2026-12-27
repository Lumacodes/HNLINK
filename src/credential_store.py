"""
Secure Credential Store for HN-Link (v2.0.0-rc3).

Features:
- Authenticated symmetric encryption using AES-256-GCM (NIST SP 800-38D).
- Cryptographically strong 32-byte encryption key.
- Fresh 12-byte random nonce for every encryption operation (no nonce reuse).
- Authenticated Additional Data (AAD) binding ciphertext to the HN-Link format.
- Versioned storage format (version 2 envelope).
- Pluggable OS Keyring support with strict validation rejecting insecure/plaintext backends.
- Explicit externally managed key support (HN_LINK_ENCRYPTION_KEY / HN_LINK_SECRET_KEY)
  for headless and containerized deployments (Docker, Hugging Face Spaces).
- Strict POSIX owner-only file permissions (0600 / S_IRUSR | S_IWUSR).
- Atomic file writes using temporary files and os.replace to prevent corruption.
- Safe, non-destructive legacy migration from RC2 custom XOR/HMAC format.
- Fails closed when authentication fails (InvalidTag) or key is unconfigured.
- Never falls back to Base64 or plaintext storage.
- Never logs or exposes credentials.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import stat
from typing import Any, Dict, Optional, Tuple

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger(__name__)

FORMAT_VERSION = 2
ALGORITHM = "AES-256-GCM"
AAD_IDENTIFIER = b"HN-LINK-CREDENTIALS-V2"
KEY_SIZE_BYTES = 32
NONCE_SIZE_BYTES = 12


def resolve_default_credential_path() -> str:
    """Resolve the secure credentials file path."""
    env_path = os.environ.get("HN_LINK_CREDENTIALS_FILE", "").strip()
    if env_path:
        return os.path.abspath(env_path)

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(repo_root, ".credentials_store.json")


def is_secure_keyring_backend(kr=None) -> bool:
    """
    Validate whether the available keyring backend provides genuine operating system-level
    security (e.g., macOS Keychain, Windows Credential Manager, Linux SecretService).
    Rejects mock, fallback, plaintext, or file-based keyrings.
    """
    try:
        if kr is None:
            import keyring
            kr = keyring.get_keyring()
        if kr is None:
            return False

        cls_name = kr.__class__.__name__
        module_name = kr.__class__.__module__
        priority = getattr(kr, "priority", 0)

        # Must have positive priority
        if priority <= 0:
            return False

        # Reject known dummy, failing, or plaintext backends
        lower_cls = cls_name.lower()
        lower_mod = module_name.lower()

        insecure_indicators = (
            "fail",
            "null",
            "plaintext",
            "keyrings.alt",
            "chainer",
            "dummy",
            "memory",
        )
        if any(ind in lower_cls or ind in lower_mod for ind in insecure_indicators):
            return False

        # Recognized secure OS backends
        secure_backends = ("keyring", "winvaultkeyring", "secretservice", "kwallet")
        return any(b in lower_cls or b in lower_mod for b in secure_backends)
    except Exception:
        return False


def derive_32byte_key(raw_key: Any) -> Optional[bytes]:
    """
    Convert a raw key (bytes, hex string, base64, or passphrase string) into a
    strictly validated 32-byte (256-bit) cryptographic key.
    """
    if raw_key is None:
        return None

    if isinstance(raw_key, bytes):
        if len(raw_key) == KEY_SIZE_BYTES:
            return raw_key
        return hashlib.sha256(raw_key).digest()

    raw_str = str(raw_key).strip()
    if not raw_str:
        return None

    # Check 64-char hex string
    if len(raw_str) == 64:
        try:
            parsed = bytes.fromhex(raw_str)
            if len(parsed) == KEY_SIZE_BYTES:
                return parsed
        except ValueError:
            pass

    # Check 44-char standard base64 string
    if len(raw_str) == 44 and raw_str.endswith("="):
        try:
            parsed = base64.b64decode(raw_str)
            if len(parsed) == KEY_SIZE_BYTES:
                return parsed
        except Exception:
            pass

    # Check 32-char ASCII string
    raw_bytes = raw_str.encode("utf-8")
    if len(raw_bytes) == KEY_SIZE_BYTES:
        return raw_bytes

    # Deterministically derive 32 bytes using SHA-256 for non-32-byte passphrases
    return hashlib.sha256(raw_bytes).digest()


def generate_encryption_key() -> str:
    """Generate a cryptographically random 32-byte key formatted as a 64-character hex string."""
    return secrets.token_hex(KEY_SIZE_BYTES)


class SecureCredentialStore:
    def __init__(
        self,
        store_path: Optional[str] = None,
        encryption_key: Optional[Any] = None,
    ):
        self.store_path = os.path.abspath(store_path) if store_path else resolve_default_credential_path()
        self._explicit_key = derive_32byte_key(encryption_key)

    def _resolve_key(self) -> Optional[bytes]:
        """
        Resolve the 32-byte AES-256 encryption key in strict priority order:
        1. Explicit key passed to constructor.
        2. Environment variable HN_LINK_ENCRYPTION_KEY or HN_LINK_SECRET_KEY.
        3. OS Keyring if a verified secure backend is available.
        Fails closed (returns None) if no secure option is configured.
        """
        if self._explicit_key:
            return self._explicit_key

        env_key = (
            os.environ.get("HN_LINK_ENCRYPTION_KEY")
            or os.environ.get("HN_LINK_SECRET_KEY")
            or ""
        ).strip()
        if env_key:
            derived = derive_32byte_key(env_key)
            if derived:
                return derived

        # Fallback to OS Keyring if genuine secure backend exists
        if is_secure_keyring_backend():
            try:
                import keyring
                key_hex = keyring.get_password("hn_link", "aes_gcm_master_key")
                if key_hex:
                    derived = derive_32byte_key(key_hex)
                    if derived:
                        return derived

                # Generate new key and store in secure keyring
                new_key = os.urandom(KEY_SIZE_BYTES)
                keyring.set_password("hn_link", "aes_gcm_master_key", new_key.hex())
                return new_key
            except Exception as e:
                logger.warning("Could not access or initialize key in secure OS keyring: %s", e)

        return None

    def save_credentials(
        self,
        access_token: Optional[str] = None,
        refresh_token: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Securely encrypt and persist OAuth credentials using AES-256-GCM.
        Returns (success: bool, error_message: str).
        Fails closed if no encryption key is available.
        """
        key = self._resolve_key()
        if not key:
            err_msg = (
                "Encryption failed (fail-closed): No secure key management option is configured. "
                "Set HN_LINK_ENCRYPTION_KEY in .env or run in an environment with a secure OS Keyring."
            )
            logger.error(err_msg)
            return (False, err_msg)

        payload = {
            "access_token": (access_token or "").strip(),
            "refresh_token": (refresh_token or "").strip(),
        }

        try:
            parent_dir = os.path.dirname(self.store_path)
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)

            plaintext_bytes = json.dumps(payload).encode("utf-8")

            # AES-256-GCM with fresh 12-byte nonce
            nonce = os.urandom(NONCE_SIZE_BYTES)
            aesgcm = AESGCM(key)
            ciphertext = aesgcm.encrypt(nonce, plaintext_bytes, AAD_IDENTIFIER)

            envelope = {
                "version": FORMAT_VERSION,
                "algorithm": ALGORITHM,
                "nonce": base64.b64encode(nonce).decode("ascii"),
                "data": base64.b64encode(ciphertext).decode("ascii"),
            }
            content = json.dumps(envelope, indent=2)

            # Atomic write with 0600 (owner read/write only) permissions
            temp_path = f"{self.store_path}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            mode = stat.S_IRUSR | stat.S_IWUSR  # 0600

            fd = os.open(temp_path, flags, mode)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(content)
            except Exception:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
                raise

            # Atomic replacement
            os.replace(temp_path, self.store_path)
            try:
                os.chmod(self.store_path, 0o600)
            except OSError:
                pass

            # Optional OS keyring backup for refresh token if secure
            self._save_to_keyring(refresh_token)

            logger.info("Rotated credentials securely persisted to AES-256-GCM storage")
            return (True, "")

        except Exception as e:
            logger.error("Failed to persist credentials: %s", e)
            return (False, str(e))

    def load_credentials(self) -> Dict[str, str]:
        """
        Load and decrypt persisted credentials from secure storage using AES-256-GCM.
        Detects and migrates legacy RC2 format when encountered.
        Returns dict with 'access_token' and 'refresh_token'.
        Fails closed on authentication failure or missing key.
        """
        if not os.path.exists(self.store_path):
            return self._load_from_keyring()

        try:
            with open(self.store_path, "r", encoding="utf-8") as f:
                wrapper = json.load(f)

            # Detect legacy format (RC2 or older)
            if wrapper.get("version") != FORMAT_VERSION:
                logger.info("Legacy credential store format detected; initiating migration to AES-256-GCM")
                migrated, msg = self.migrate_legacy_store()
                if not migrated:
                    logger.warning("Legacy credential migration could not be completed: %s", msg)
                    return {}
                # Reload migrated store
                with open(self.store_path, "r", encoding="utf-8") as f:
                    wrapper = json.load(f)

            # Validate versioned envelope
            if wrapper.get("version") != FORMAT_VERSION or wrapper.get("algorithm") != ALGORITHM:
                logger.error("Unsupported credential store format or algorithm")
                return {}

            key = self._resolve_key()
            if not key:
                logger.error("Cannot decrypt credentials: No encryption key configured (fail-closed)")
                return {}

            nonce = base64.b64decode(wrapper["nonce"])
            ciphertext = base64.b64decode(wrapper["data"])

            aesgcm = AESGCM(key)
            plaintext_bytes = aesgcm.decrypt(nonce, ciphertext, AAD_IDENTIFIER)
            return json.loads(plaintext_bytes.decode("utf-8"))

        except InvalidTag:
            logger.error("Credential decryption failed: Authentication tag verification failed (wrong key or tampered ciphertext)")
            return {}
        except Exception as e:
            logger.warning("Could not read credential store: %s", e)
            return {}

    def migrate_legacy_store(self) -> Tuple[bool, str]:
        """
        Safely migrate legacy RC2 credentials (custom XOR/HMAC or base64) to AES-256-GCM.
        1. Preserves a restricted-permission backup (.v1.bak).
        2. Decrypts legacy payload in-memory only.
        3. Encrypts with AES-256-GCM.
        4. Verifies new ciphertext can be decrypted in-memory.
        5. Atomically replaces store file.
        6. Preserves original file if any step fails.
        """
        if not os.path.exists(self.store_path):
            return (False, "Store file does not exist")

        key = self._resolve_key()
        if not key:
            return (False, "Cannot migrate: No encryption key available for AES-256-GCM")

        backup_path = f"{self.store_path}.v1.bak"
        try:
            # 1. Read existing raw contents
            with open(self.store_path, "r", encoding="utf-8") as f:
                raw_content = f.read()
                wrapper = json.loads(raw_content)

            # If already version 2, no migration needed
            if wrapper.get("version") == FORMAT_VERSION:
                return (True, "Already up-to-date")

            # 2. Create restricted-permission backup (0600)
            fd = os.open(backup_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(raw_content)

            # 3. Decrypt legacy data in memory
            payload = self._decrypt_legacy_payload(wrapper)
            if not payload:
                return (False, "Failed to decrypt legacy credential payload")

            # 4. Re-encrypt with AES-256-GCM
            plaintext_bytes = json.dumps(payload).encode("utf-8")
            nonce = os.urandom(NONCE_SIZE_BYTES)
            aesgcm = AESGCM(key)
            ciphertext = aesgcm.encrypt(nonce, plaintext_bytes, AAD_IDENTIFIER)

            # 5. Verify round-trip in memory before touching disk
            verified = aesgcm.decrypt(nonce, ciphertext, AAD_IDENTIFIER)
            if json.loads(verified.decode("utf-8")) != payload:
                return (False, "In-memory verification of re-encrypted payload failed")

            new_envelope = {
                "version": FORMAT_VERSION,
                "algorithm": ALGORITHM,
                "nonce": base64.b64encode(nonce).decode("ascii"),
                "data": base64.b64encode(ciphertext).decode("ascii"),
            }
            new_content = json.dumps(new_envelope, indent=2)

            # 6. Atomic write and replacement
            temp_path = f"{self.store_path}.tmp"
            fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(new_content)

            os.replace(temp_path, self.store_path)
            try:
                os.chmod(self.store_path, 0o600)
            except OSError:
                pass

            logger.info("Successfully migrated legacy credential store to AES-256-GCM format")
            return (True, "")

        except Exception as e:
            logger.error("Legacy credential store migration failed: %s", e)
            return (False, str(e))

    def _decrypt_legacy_payload(self, wrapper: Dict[str, Any]) -> Optional[Dict[str, str]]:
        """Decrypt legacy RC2 payload in memory."""
        try:
            if wrapper.get("encrypted"):
                legacy_key_env = (
                    os.environ.get("HN_LINK_ENCRYPTION_KEY")
                    or os.environ.get("HN_LINK_SECRET_KEY")
                    or ""
                ).strip().encode("utf-8")
                if not legacy_key_env:
                    logger.warning("Legacy encrypted store found but HN_LINK_ENCRYPTION_KEY is unset")
                    return None

                mac = base64.b64decode(wrapper["mac"])
                raw_cipher = base64.b64decode(wrapper["data"])

                # Legacy XOR stream cipher
                key_hash = hashlib.sha256(legacy_key_env).digest()
                decrypted = bytearray(len(raw_cipher))
                for i, b in enumerate(raw_cipher):
                    decrypted[i] = b ^ key_hash[i % len(key_hash)]
                decrypted_bytes = bytes(decrypted)

                computed_mac = hmac.new(legacy_key_env, decrypted_bytes, hashlib.sha256).digest()
                if not hmac.compare_digest(mac, computed_mac):
                    logger.error("Legacy HMAC verification failed during migration")
                    return None
                return json.loads(decrypted_bytes.decode("utf-8"))
            elif "data" in wrapper:
                raw_bytes = base64.b64decode(wrapper["data"])
                return json.loads(raw_bytes.decode("utf-8"))
        except Exception as e:
            logger.warning("Error parsing legacy payload: %s", e)
        return None

    def _save_to_keyring(self, refresh_token: Optional[str]):
        """Attempt to backup refresh token to secure OS keyring if available."""
        if not refresh_token or not is_secure_keyring_backend():
            return
        try:
            import keyring
            keyring.set_password("hn_link", "linkedin_refresh_token", refresh_token)
        except Exception:
            pass

    def _load_from_keyring(self) -> Dict[str, str]:
        """Attempt to read refresh token from secure OS keyring if available."""
        if not is_secure_keyring_backend():
            return {}
        try:
            import keyring
            token = keyring.get_password("hn_link", "linkedin_refresh_token")
            if token:
                return {"access_token": "", "refresh_token": token}
        except Exception:
            pass
        return {}
