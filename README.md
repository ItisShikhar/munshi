<div align="center">

<img src="src/desktop_agent/assets/branding/munshi-listening-icon.svg" width="112" alt="Munshi mascot">

<h1>Munshi</h1>

<p><strong>Your screen-aware desktop companion.</strong></p>

<p>Ask a question, get help finding a control, or guide a task with your voice or keyboard.</p>

<p>
  <a href="#getting-started">Get Started</a> ·
  <a href="#features">Features</a> ·
  <a href="#privacy-and-local-data">Privacy</a> ·
  <a href="#project-documentation">Documentation</a>
</p>

<p>Built by <a href="https://shikhar.dev">Shikhar Srivastava</a> · <a href="https://www.linkedin.com/in/ItisShikhar">LinkedIn</a> · <a href="https://github.com/ItisShikhar">GitHub</a> · <a href="https://huggingface.co/shikhar-cs-eng">Hugging Face</a></p>

</div>

## Meet Munshi

Munshi is a Windows desktop assistant that can answer questions and help you navigate apps. Ask it where to find a setting, describe a task, or select an area of the screen to give it context. Its cursor companion shows where it is looking and what it is doing.

Double-tap **Left Ctrl** to start a voice request from anywhere, or type in the app. Choose whether desktop actions require your approval.

## Features

- **Voice and text** - speak with live transcription or type your request. Review and edit a voice transcript before sending.
- **Screen-aware assistance** - select an area of the screen and use OCR, Windows UI Automation, local icon detection, and model-based vision as needed.
- **Visible guidance** - follow the cursor companion as it points out controls and carries out supported desktop actions.
- **Conversation and activity** - revisit local chat history, follow proposed plans and activity, and queue or steer follow-up requests.
- **Flexible model selection** - choose conversation, planner, and decision models from the composer, or use Auto.
- **Personal settings** - choose an approval mode, appearance, language, and motion preferences. Interface translations are maintained in [JSON catalogs](docs/translations.md).
- **Optional diagnostics** - enable local diagnostics when you want to inspect request details and usage.

## Getting started

Munshi is Windows-first and currently targets **Windows 11**. The project owner confirms that the compatibility matrix has been verified. Detailed results are not yet documented, and macOS has not been tested.

### Run from source

On Windows, double-click **`start_munshi.bat`**. On the first run, it checks for
Python, offers to install it if missing using Windows Package
Manager when available, creates a local `.venv`, and downloads the CPU version
of Munshi's dependencies. Follow any installer or license prompts. This requires
internet access and can take several minutes. If setup fails, read the error and
run the launcher again to retry.

Later runs reuse the environment. Changing `pyproject.toml` triggers a dependency
refresh. Munshi requests administrator privileges through Windows User Account Control when it starts. Windows may also request approval when installing missing prerequisites. This source launcher is separate from a packaged public installer.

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

### Manual setup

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

Review the [Munshi Terms of Service](src/desktop_agent/assets/onboarding/TERMS.md) before using Munshi.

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
