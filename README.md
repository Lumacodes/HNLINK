# HN-Link

[![Version](https://img.shields.io/badge/version-2.0.0--rc3-blue.svg)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg?logo=python&logoColor=white)](https://python.org)
[![Tests](https://img.shields.io/badge/tests-68%20passed-success.svg)](tests/)
[![Security](https://img.shields.io/badge/encryption-AES--256--GCM-green.svg)](src/credential_store.py)

> Automated Hacker News to LinkedIn publishing platform with AI ghostwriting, atomic deduplication, and flexible human-in-the-loop or machine-authorized publishing.

HN-Link discovers trending engineering discussions on Hacker News, extracts full article content and Open Graph media, drafts algorithm-optimized LinkedIn posts via OpenRouter AI models, and coordinates publication across interactive and programmatic interfaces.

---

## Publishing Authorization Models

HN-Link strictly separates discovery and drafting from publishing, supporting two distinct authorization models:

1. **Human-Approved Workflows (Interactive):**
   - **CLI Mode (`--publish`):** Requires an active interactive terminal (TTY) and prompts for explicit post-by-post human confirmation (`[y/N]`).
   - **Telegram Bot:** Sends drafts to authorized administrators on Telegram; posts are published only when an administrator taps `[ ✅ Post to LinkedIn ]`.
2. **Machine-Authorized Workflows (Programmatic):**
   - **Flask REST API (`/pipeline/post-to-linkedin`):** Programmatic endpoint that allows external services, microservices, and scripts to publish without interactive human prompting, provided they supply valid bearer authentication (`HN_LINK_API_KEY`) and an atomic idempotency key.
   - **n8n Automation Bridge:** Orchestrates scheduled, end-to-end publishing pipelines autonomously when configured with valid API tokens.

```mermaid
flowchart LR
    HN["Hacker News API\n(top & rising stories)"] --> Ingestion["HNFetcher\n(ThreadPool + Tenacity)"]
    Ingestion --> Extraction["ContentExtractor\n(lxml + BeautifulSoup + OG Media)"]
    Extraction --> Generation["PostGenerator\n(OpenRouter LLM + Fallbacks)"]

    Generation --> Gate{Publishing Model}

    subgraph HumanApproved ["Human-Approved (Interactive)"]
        CLI["CLI Pipeline\n(Individual [y/N] prompt)"]
        TG["Telegram Bot\n(Inline tap approval)"]
    end

    subgraph MachineAuthorized ["Machine-Authorized (Programmatic)"]
        API["Flask REST API\n(Bearer / X-API-Key auth)"]
        N8N["n8n Workflow\n(Webhook bridge)"]
    end

    Gate -->|Manual Review| HumanApproved
    Gate -->|Authenticated Trigger| MachineAuthorized

    HumanApproved --> Publish["LinkedInPoster\n(UGC API v2)"]
    MachineAuthorized --> Publish

    Publish --> State[("HistoryTracker\n(SQLite WAL + Claims)")]
    Publish <--> Creds[("SecureCredentialStore\n(AES-256-GCM)")]
```

---

## Features

- **Automated Curation & Ingestion:** Concurrently samples top and fast-rising stories from the Hacker News Firebase REST API with exponential backoff retries.
- **Defensive Content Extraction:** Cleans and parses semantic article text with `lxml` and `BeautifulSoup`, resolving Open Graph images and handling paywalls gracefully.
- **AI Ghostwriting Engine:** Produces mobile-first LinkedIn copy with punchy hooks, takeaways, debate closers, and multi-tier hashtags using OpenRouter with automatic model fallback cascades.
- **Human-in-the-Loop Review Gate:** Supports multiple operational review interfaces:
  - **Interactive CLI:** Terminal preview by default; interactive prompt per post before publication.
  - **Telegram Bot:** Real-time mobile approval interface with inline buttons and image previews.
  - **Flask REST API:** Authenticated microservice with constant-time token verification.
  - **n8n Workflow:** Scheduled enterprise orchestration with webhook routing.
- **Atomic Concurrency & Deduplication:** SQLite database in WAL mode with persistent idempotency claims preventing duplicate posts or race conditions across concurrent reviewers.
- **Standard Authenticated Encryption:** Rotated LinkedIn OAuth tokens are encrypted at rest using AES-256-GCM with fresh 12-byte nonces and restricted owner-only permissions (`0600`).

---

## Prerequisites

- **Python:** Version 3.10 or higher.
- **OpenRouter API Key:** Required for AI content generation ([openrouter.ai](https://openrouter.ai)).
- **LinkedIn Developer Credentials:** Required for publishing (`LINKEDIN_ACCESS_TOKEN` and `LINKEDIN_PERSON_URN`).
- **Telegram Bot Token:** Required only when using the Telegram review bot interface.

---

## Getting Started

### 1. Installation

Clone the repository and set up an isolated virtual environment:

```bash
git clone https://github.com/shewiser/HNLINK.git
cd HNLINK
git checkout security-hardening

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Configuration

Initialize your local environment file:

```bash
cp .env.example .env
```

Edit `.env` to configure your API keys and security settings:

```env
# Required for AI generation:
OPENROUTER_API_KEY=sk-or-v1-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

# Required for LinkedIn publishing:
LINKEDIN_ACCESS_TOKEN=AQXxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
LINKEDIN_PERSON_URN=urn:li:person:xxxxxxxx

# Required for Flask REST API:
HN_LINK_API_KEY=generate_a_secure_32_character_token_here

# Required for Telegram bot mode:
TELEGRAM_BOT_TOKEN=123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ
TELEGRAM_ALLOWED_USERS=123456789

# Optional: Master encryption key for headless deployments (Docker, CI)
HN_LINK_ENCRYPTION_KEY=generate_a_secure_32_byte_hex_key_here
```

> [!TIP]
> Generate secure random tokens and keys with Python:
> ```bash
> python3 -c "import secrets; print(secrets.token_hex(32))"
> ```

### 3. Verification

Run the automated test suite to verify your environment:

```bash
pytest -v tests
```

---

## Operational Workflows

### Mode 1: Standalone CLI Pipeline

The standalone CLI is safe by default and will not contact LinkedIn without explicit flags.

```bash
# Preview drafts in terminal and save to pending_posts.json (Safe Default):
python -m scripts.run_pipeline --count 3

# Explicit dry run:
python -m scripts.run_pipeline --dry-run

# Interactive publishing (requires terminal TTY for individual post-by-post confirmation):
python -m scripts.run_pipeline --publish

# Check CLI version:
python -m scripts.run_pipeline --version
```

> [!IMPORTANT]
> The `--dry-run` and `--publish` flags are mutually exclusive. Passing both will raise an argument error. In non-interactive environments (e.g. cron, background pipes), `--publish` halts execution immediately to prevent unauthorized posting.

---

### Mode 2: Telegram Approval Bot

Run the dedicated human-in-the-loop review bot:

```bash
python src/telegram_bot.py
```

#### Bot Commands

| Command | Arguments | Description |
| :--- | :--- | :--- |
| `/start` | None | Displays bot information and available commands |
| `/fetch` | None | Fetches top stories and generates 3 drafts for review |
| `/fetch [N]`| `1 <= N <= 10` | Generates `N` drafts for review |
| `/pending` | None | Lists unapproved drafts with inline action buttons |
| `/status` | None | Reports bot uptime, database state, and credential status |
| `/history` | None | Displays count of published stories recorded in SQLite |

#### Concurrency & Race Protection
Each post includes inline `[ ✅ Post to LinkedIn ]` and `[ ⏭️ Skip ]` buttons. When an approved administrator clicks `Approve`, the post transitions atomically from `pending` to `publishing` in SQLite. Concurrently clicked buttons or replay attempts are rejected immediately.

---

### Mode 3: Flask REST API & Webhooks

Launch the authenticated microservice:

```bash
python api/app.py
```

Defaults to binding on `127.0.0.1:5000` with `debug=False`.

#### API Endpoints

| Method | Endpoint | Auth Required | Description |
| :--- | :--- | :---: | :--- |
| `GET` | `/health` | No | Health check returning status and version |
| `POST` | `/pipeline/fetch-and-generate` | Yes | Ingests stories, extracts content, and returns drafts |
| `POST` | `/pipeline/post-to-linkedin` | Yes | Atomically claims and publishes approved content |

#### Authentication
All `/pipeline/*` endpoints require header-based authentication:
- `Authorization: Bearer <HN_LINK_API_KEY>` or
- `X-API-Key: <HN_LINK_API_KEY>`

> [!WARNING]
> Authentication tokens supplied in URL query parameters (e.g., `?token=...`) are rejected with `HTTP 400 Bad Request` to prevent credential exposure in server and proxy access logs.

#### Example: Publish Approved Content

```bash
curl -X POST http://127.0.0.1:5000/pipeline/post-to-linkedin \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "hn_id": 40123456,
    "text": "Engineers are rethinking microservices architecture...\n\nKey takeaways:\n- Reduced latency\n- Simplified tracing",
    "article_url": "https://example.com/article",
    "article_title": "Rethinking Microservices"
  }'
```

- **HTTP 200:** Post published successfully with returned LinkedIn URN.
- **HTTP 400:** Missing body text, non-positive `hn_id`, or missing `idempotency_key`.
- **HTTP 409:** Post identifier is already claimed or published.
- **HTTP 504:** Outbound request to LinkedIn timed out. State is marked as `reconciliation_needed` to prevent duplicate publishing.

---

### Mode 4: Docker Deployment

Build and run the containerized service:

```bash
# Build Docker image:
docker build -t hnlink:latest .

# Run with local environment file and persistent database volume:
docker run -d \
  --name hnlink \
  --env-file .env \
  -p 7860:7860 \
  -v $(pwd)/post_history.db:/app/post_history.db \
  hnlink:latest
```

The container exposes port `7860`, which hosts an internal HTTP keep-alive health server compatible with Hugging Face Spaces and container orchestrators.

---

## Security Architecture

### 1. Authenticated Credential Encryption (AES-256-GCM)
Rotated OAuth tokens are persisted using `SecureCredentialStore` (`src/credential_store.py`):
- **Algorithm:** AES-256-GCM (NIST SP 800-38D) with standard 128-bit authentication tags.
- **Nonce Freshness:** Cryptographically fresh 12-byte random nonces (`os.urandom(12)`) per write operation.
- **Domain Separation:** Authenticated Additional Data (`HN-LINK-CREDENTIALS-V2`) binds ciphertext to the version 2 format.
- **Filesystem Permissions:** Restricts file access permissions to owner-only (`0600` / `S_IRUSR | S_IWUSR`) with atomic replacement via temporary files.
- **Key Management:**
  - In desktop environments, encryption keys are automatically generated and stored in genuine OS Keyrings (macOS Keychain, Linux SecretService, Windows Credential Manager).
  - In headless deployments (Docker, servers), keys are provided via `HN_LINK_ENCRYPTION_KEY`.
  - Insecure keyring backends are rejected, and the store fails closed if keys are unconfigured.

### 2. State & Concurrency Control
- **Database Engine:** Embedded SQLite in WAL mode (`PRAGMA journal_mode = WAL;`, `busy_timeout = 15000;`).
- **Connection Management:** Connection context managers ensure guaranteed `conn.close()` inside `finally` blocks, eliminating resource leaks.
- **Input Sanitization:** Enforces hard boundary truncation on external inputs:
  - Story Titles: 500 characters
  - Story URLs: 2,048 characters
  - Post Content: 25,000 characters
  - Error Strings: 2,000 characters
  - Idempotency Keys: 255 characters

---

## Configuration Reference

| Variable | Type | Default | Required For | Description |
| :--- | :--- | :--- | :---: | :--- |
| `OPENROUTER_API_KEY` | String | *None* | Yes | API key for OpenRouter AI inference |
| `OPENROUTER_MODEL` | String | `deepseek/deepseek-v4-flash:free` | No | Primary LLM model identifier |
| `LINKEDIN_ACCESS_TOKEN`| String | `""` | Publishing | OAuth 2.0 user access token (60-day expiry) |
| `LINKEDIN_PERSON_URN` | String | `""` | Publishing | LinkedIn member URN (`urn:li:person:<id>`) |
| `LINKEDIN_REFRESH_TOKEN`| String| `""` | Optional | OAuth refresh token for automated renewal |
| `LINKEDIN_CLIENT_ID` | String | `""` | Optional | LinkedIn Developer App Client ID |
| `LINKEDIN_CLIENT_SECRET`| String| `""` | Optional | LinkedIn Developer App Client Secret |
| `HN_LINK_CREDENTIALS_FILE`| Path | `.credentials_store.json`| No | Location of the encrypted credential store |
| `HN_LINK_ENCRYPTION_KEY`| String| `""` | Headless | 32-byte hex key for AES-256-GCM encryption at rest |
| `HN_LINK_API_KEY` | String | `""` | API Mode | Secret token for `/pipeline/*` HTTP endpoints |
| `FLASK_HOST` | String | `127.0.0.1` | No | Network interface for the Flask server |
| `FLASK_PORT` | Integer| `5000` | No | Port for the Flask server |
| `FLASK_DEBUG` | Boolean| `false` | No | Debug mode flag (enforces production safety) |
| `TELEGRAM_BOT_TOKEN` | String | `""` | Bot Mode | Telegram bot token from @BotFather |
| `TELEGRAM_ALLOWED_USERS`| String | `""` | Bot Mode | Comma-separated user IDs permitted to interact with the bot |
| `TELEGRAM_ALLOWED_CHATS`| String | `""` | Optional | Comma-separated group/channel IDs permitted |
| `HN_LINK_DB_PATH` | Path | `post_history.db` | No | Custom path override for the SQLite database |
| `HN_TOP_STORIES_COUNT`| Integer| `15` | No | Number of top stories sampled from Firebase |
| `HN_RANDOM_RISING_COUNT`| Integer| `5` | No | Number of rising stories sampled from Firebase |
| `HN_MIN_SCORE` | Integer| `50` | No | Minimum upvote threshold required for stories |
| `CONTENT_MAX_CHARS` | Integer| `8000` | No | Maximum characters parsed from target articles |
| `POSTS_TO_GENERATE` | Integer| `3` | No | Default count of drafts created per execution |
