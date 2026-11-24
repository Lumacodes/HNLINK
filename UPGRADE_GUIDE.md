# HN-Link v2.0.0 Upgrade & Migration Guide

This guide details how to upgrade existing HN-Link installations from v1.x and v2.0.0-rc2 to **HN-Link v2.0.0 (Release Candidate 3)**.

---

## 📋 Overview of Changes

HN-Link v2.0.0 introduces critical security enhancements, database-level atomic idempotency, SQLite connection lifecycle management, race condition prevention, and **standard authenticated encryption using AES-256-GCM** for rotated OAuth credentials.

Upgrading preserves all existing posting history and automatically migrates legacy credential stores while creating a restricted-permission backup.

---

## ⚠️ Breaking Changes & Upgrades Checklist

1. **AES-256-GCM Credential Encryption (RC3)**: Rotated OAuth credentials are encrypted using AES-256-GCM with a fresh 12-byte random nonce per write and domain-bound Authenticated Additional Data (`HN-LINK-CREDENTIALS-V2`). Custom XOR keystream and HMAC constructions have been completely removed.
2. **Key Management & Fail-Closed Behavior**:
   - For headless deployments (Docker, Hugging Face Spaces, Linux servers without SecretService), you must set `HN_LINK_ENCRYPTION_KEY` in `.env`.
   - On desktop systems, `SecureCredentialStore` automatically creates and persists a master key in your secure OS Keyring (macOS Keychain, Linux SecretService, Windows Credential Manager).
   - Insecure keyring backends (e.g. `PlaintextKeyring`) are rejected, and the store fails closed if no secure key option is configured.
   - Generate a 32-byte key: `python3 -c "import secrets; print(secrets.token_hex(32))"`.
3. **Legacy Credential Migration**: When upgrading from RC2, `SecureCredentialStore` automatically detects the old envelope, preserves a restricted-permission backup (`.credentials_store.json.v1.bak`), decrypts in-memory, and writes the new version 2 envelope atomically. Existing refresh tokens stored under the old scheme may need rotation if the legacy key was lost.
4. **Telegram Allowlist**: You must configure `TELEGRAM_ALLOWED_USERS` in `.env`. If empty, all incoming commands and callback queries fail closed (rejected).
5. **Flask API Authentication & Required Identifiers**: All `/pipeline/*` endpoints require a Bearer token or `X-API-Key` matching `HN_LINK_API_KEY`. Tokens in query parameters (`?token=...`) are rejected with `HTTP 400`. `POST /pipeline/post-to-linkedin` strictly requires a positive `hn_id` or an `idempotency_key`.
6. **CLI Arguments**: `--publish` and `--dry-run` are mutually exclusive. Omitting both defaults to safe dry-run mode. Passing both returns exit code 2.

---

## 🛠 Step-by-Step Upgrade Procedure

### Step 1: Backup Your Existing Database & Credentials

```bash
# 1. Backup SQLite database
cp post_history.db post_history.db.v2.backup

# 2. Backup credential store if present
test -f .credentials_store.json && cp .credentials_store.json .credentials_store.json.bak
```

### Step 2: Pull Latest Code

```bash
git fetch origin
git checkout security-hardening # Or v2.0.0 release tag once published
```

### Step 3: Update Dependencies

Install the updated dependencies including `cryptography>=42.0.0` and `keyring>=24.0.0`:

```bash
source .venv/bin/activate
pip install -r requirements.txt
```

### Step 4: Configure Encryption Key

For containerized or headless environments, generate and add a 32-byte encryption key to your `.env`:

```bash
# Generate 32-byte hex key:
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Add to `.env`:
```env
HN_LINK_ENCRYPTION_KEY=your_generated_64_character_hex_key_here
```

### Step 5: Verify Automatic Migration

Run the credential store self-test to verify migration and database integrity:

```bash
python -c "
from src.credential_store import SecureCredentialStore
from src.history_tracker import HistoryTracker

tracker = HistoryTracker()
print('Database Integrity:', tracker.check_integrity())

store = SecureCredentialStore()
creds = store.load_credentials()
print('Credential store loaded successfully. Tokens present:', bool(creds))
"
```

---

## 🔄 Handling Ambiguous Publishing States

If an external network timeout occurs during LinkedIn publishing, the post status transitions to:
`reconciliation_needed`

This prevents duplicate publication across automatic retries. Verify your LinkedIn profile directly before manually resetting the post status.

---

## 🔍 Rollback Procedure

If you need to revert to an earlier version:

1. Restore your backed-up database:
   ```bash
   cp post_history.db.v2.backup post_history.db
   ```
2. Restore your credential store backup:
   ```bash
   test -f .credentials_store.json.v1.bak && cp .credentials_store.json.v1.bak .credentials_store.json
   ```
3. Checkout previous commit and restart.
