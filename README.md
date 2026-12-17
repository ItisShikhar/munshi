# Munshi

Munshi is a Windows desktop assistant that turns voice or text requests into guided, visible actions in desktop apps. It can inspect the current screen, identify controls, move the pointer, and perform supported actions according to the selected approval mode.

> **Development status:** Munshi is not yet a production release. The project owner confirms that the public installer and clean-machine validation are complete. Signing and automatic update delivery are not documented as available. Windows 11 is the current development target. The project owner confirms the compatibility matrix is verified; its detailed results are not yet documented and macOS has not been tested.

## What works today

- Voice and typed requests, organized into local conversation history.
- Screen understanding using Windows UI Automation, OCR and local icon detection, with model-based screenshot grounding when needed.
- Ask for approval and Full access permission modes.
- Visible cursor feedback, target labels and highlights, and queued or steered follow-up requests.
- Dark/light appearance, language selection, and JSON translation catalogs. See [translation workflow](docs/translations.md).
- Local request diagnostics and API usage summaries.

Munshi is an action assistant, not a general screen question-answering chat app. Supported controls vary by application. Some actions may be refused when the target, risk, or result cannot be confirmed. Keep a person available to review actions, especially when using Full access.

## Start Munshi from this source folder

On Windows, double-click **`start_munshi.bat`**. On the first run, it checks for
Python, offers to install it if missing using Windows Package
Manager when available, creates a local `.venv`, and downloads the CPU version
of Munshi's dependencies. Follow any installer or license prompts. This requires
internet access and can take several minutes. If setup fails, read the error and
run the launcher again to retry.

Later runs reuse the environment. Changing `pyproject.toml` triggers a dependency
refresh. The source launcher starts Munshi without requesting administrator elevation. Windows may still request approval when installing missing prerequisites. This source launcher is separate from a packaged public installer.

Configure your model provider and API key in Settings. Voice transcription and
model planning require a supported provider and internet access. Local models
also require their model files. See [third-party notices](src/desktop_agent/THIRD_PARTY_NOTICES.md).

If you're running Munshi from source and want to use a local key file, copy
[`.env.example`](.env.example) and name the copy **`.env`** in the same folder
as `start_munshi.bat`. If you already have a `.env` file, edit that file directly.
Fill in the API key for your provider and leave any unused fields blank.

A key saved in Windows Credential Manager takes priority. If no saved key
exists, source runs use the matching `.env` key for
requests and connection checks. Packaged apps do not load `.env`. The Settings
key field shows the active key in masked form. The delete button removes only a
Credential Manager key, so deleting one can expose the `.env` fallback again.
Source runs also recognize the older `OPEN_ROUTER_API_SECRET` and
`OPEN_AI_API_SECRET` names; the names in `.env.example` take precedence. `.env` contains plain-text
secrets: keep it private and never commit it. Changes take effect on the next
key lookup.

For development, use Python 3.11, 3.12, or 3.13. To install manually:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[agent,ui-detection-cpu,dev]"
python -m desktop_agent
```

For NVIDIA CUDA, install `ui-detection-gpu` instead of `ui-detection-cpu` and
use a compatible NVIDIA driver. Do not install both runtime extras together.

## Privacy and local data

Requests and screen evidence are sent to the configured model provider when needed to process a task. Depending on the request, this can include audio for transcription, text, UI Automation descriptions, or screenshots. The transcription platform can be selected separately in Voice settings and requires its own saved API key. Choose GPT Live Transcribe on OpenAI, or Scribe v3 Live / Scribe v2 Realtime on OpenRouter, to see words while speaking. OpenRouter realtime is an alpha service and may require workspace access; if live transcription fails, Munshi falls back to that platform's recorded-audio model and shows a notice. Live sessions may incur charges even if they later fall back. Read each provider's data terms before use.

Conversation history and settings are stored on this device in the Munshi application data directory. Local request diagnostics are off by default and can be enabled in Settings > Privacy for new requests. When enabled, diagnostics can contain voice recordings (`audio.wav`), request text, model responses, screen text, screenshots and usage information. Diagnostics are stored in the `diagnostics` folder alongside the conversation database. The `MUNSHI_DIAGNOSTICS_DIR` environment variable can override this location. Turning recording off stops further writes and does not delete earlier files. Live activity and session usage remain available in memory. API keys are not saved in diagnostic files. Review diagnostic files before sharing them.

## Optional PostgreSQL conversation history

Conversation history uses a local SQLite database by default. When an existing
local database is upgraded, Munshi creates a verified backup beside it before
changing the schema. Keep the backup private because it contains conversation
text. A newer database version is not opened by an older app version.

PostgreSQL is an optional, explicitly configured backend, not automatic sync.
Each person needs a **separate restricted PostgreSQL login**. A shared login is
one identity and cannot isolate its users. Provisioning requires a separate
administrator with permission to create the schema and manage its policies.
The app rejects superusers, bypass-RLS roles, owners, unsafe role membership,
and configurations where row-level isolation is not enforced. Use TLS with
`sslmode=verify-full` and a trusted server certificate. Store database credentials
as secrets, not in source control.

Install optional support in the active environment with `pip install -e ".[postgres-history]"`.
Set `MUNSHI_HISTORY_POSTGRES_ADMIN_DSN` in the administrator's process environment,
then provision each existing restricted login with:

```powershell
python scripts/manage_conversation_history.py provision --role <database-login>
```

To copy history, close Munshi first so new local messages cannot be missed. Set
`MUNSHI_HISTORY_POSTGRES_DSN` to that user's restricted login in the process
environment and choose a new backup path:

```powershell
python scripts/manage_conversation_history.py transfer --backup <new-backup-path>
```

The transfer takes and validates a local SQLite backup, then imports in one
transaction. It preserves message IDs and ordering, detects conflicts and can
be retried with another new backup path. The source database and backup are not
deleted. A conflict stops the import instead of overwriting online data; resolve
it before retrying. Do not use local and PostgreSQL history as two-way sync.

To use PostgreSQL on future launches, set `MUNSHI_HISTORY_POSTGRES_DSN` in the
process environment. Source runs can also set it in the development `.env` file;
packaged apps do not read that file. If the configured database is unavailable,
Munshi reports the error rather than silently switching to local history. Remove
the setting to use local history again. Keep both copies until you have verified
the transferred conversation counts and content.

PostgreSQL provisioning, access isolation and transfer have unit coverage using
simulated connections. The opt-in `tests.test_postgres_history_integration` suite
requires a dedicated disposable PostgreSQL database, verified TLS, an admin DSN,
and two separate restricted login DSNs and role names. Set
`MUNSHI_HISTORY_TEST_ENABLE=1`, `MUNSHI_HISTORY_TEST_ADMIN_DSN`,
`MUNSHI_HISTORY_TEST_ALICE_DSN`, `MUNSHI_HISTORY_TEST_BOB_DSN`,
`MUNSHI_HISTORY_TEST_ALICE_ROLE`, and `MUNSHI_HISTORY_TEST_BOB_ROLE`, then run
`python -m unittest tests.test_postgres_history_integration`. It creates the
Munshi schema in that database. Validate against such a real server before
production use; simulated tests do not establish that PostgreSQL policies work.

## Build and release status

The project owner confirms that the public installer has been reviewed and completed. The existing PyInstaller spec is for development UIAccess; link the release installer and validation evidence in the [release checklist](docs/release-checklist.md). Review the [upcoming release notes](docs/release-notes.md) before distribution. The current package metadata version is `0.1.0` and is not a promise that a public release is ready.

## Project documentation

- [Release checklist](docs/release-checklist.md)
- [Upcoming release notes](docs/release-notes.md)
- [Translation workflow](docs/translations.md)
- [Implementation plan](docs/IMPLEMENTATION_PLAN.md)
- [Settings visual guide](docs/specs/009-settings-visual-guide.md)
- [Third-party notices and licenses](src/desktop_agent/THIRD_PARTY_NOTICES.md)
