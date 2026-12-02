# SysSage

A Linux troubleshooting assistant that helps you understand what went wrong, when it happened, and what your system is doing now.

## Project Description

Movie playback from my server stopped, and its shared files became inaccessible. Rebooting restored access but did not explain the failure. I built SysSage to bring metrics, process activity, kernel messages, and service events into one timeline: "What happened before access failed?"

Historical questions use recorded time windows; current-state questions use restricted live probes. SysSage helps investigate causes, not automatically repair the machine. It cannot reconstruct periods the collector never recorded.

**Individual project:** I developed and integrated the collector, evidence/query backend, chat UI, configuration/deployment tooling, and tests using the open-source components listed below.

### Key Features

- Continuous CPU, memory, pressure, disk, network, process, and service collection.
- Time-window questions with historical evidence and event citations.
- Read-only live diagnostics through reviewed commands and argument validation.
- Streaming chat with persistent sessions, follow-up questions, rename, and delete.
- One application configuration file, managed startup, and selective uninstall.

**Built with:** C++17, SQLite, Python, FastAPI, DSPy, Ollama, React, TypeScript, and Vite.

## Demo

The following demonstrations showcase SysSage's capabilities through
a general system walkthrough and the real-world incident that inspired
its development.

### General System Walkthrough

Explore SysSage's end-to-end workflow, including system startup,
the interactive chat interface, live system queries, and historical
incident investigation using collected system evidence.



https://github.com/user-attachments/assets/66908d95-897a-457c-80f2-0eb61ca2bd7d



**[Download Original-Quality Video](demos/system-overview.mp4)**

### From Movie Playback to Root-Cause Investigation

This demonstration revisits the real-world incident that inspired
SysSage. An unexpected interruption in movie playback and loss of
access to shared files motivated the development of an intelligent,
evidence-driven Linux troubleshooting system.



https://github.com/user-attachments/assets/49eb4cfb-e60c-4bf4-a663-2488d9719e10



**Root Cause Identified:** Using collected system evidence, SysSage
identified memory exhaustion as the underlying cause, which led to
the kernel terminating the Samba process (`smbd`), making SMB file
sharing unavailable while SSH remained accessible.

**[Download Original-Quality Video](demos/movie-unreachable-incident.mp4)** 
<!-- | -->
<!-- **[Seven-Question Investigation](docs/QUESTIONS.md#example-investigation-interrupted-movie-access)** -->

---

The embedded videos are compressed for convenient playback.
Both original-quality and compressed recordings are available
in the [demos](demos/) directory.

## System Architecture

![SysSage architecture: system sources feed a collector and events database; the backend connects recorded evidence, chat storage, Ollama, and the browser UI.](docs/images/architecture.svg)

The collector and backend share SQLite data, not a daemon API. The backend combines recorded evidence with bounded live diagnostics.

| Component | Responsibility |
| --- | --- |
| C++ collector | Reads Linux sources and writes events/metrics. It has no network port. |
| FastAPI backend | Reads recorded evidence, runs restricted probes, coordinates the model, and serves the built UI/API. |
| React UI | Manages chat sessions and receives streamed answers over HTTP/SSE. |
| SQLite | Stores events/metrics in `events.db` and chats in `chat.db`. The backend opens events read-only. |
| Ollama | Runs the configured local tool-calling model; tools execute through backend validation. |

systemd supervises the daemon. The user-owned tmux backend starts at boot through cron but needs manual restart after a crash.

The collector reads kernel files/APIs, with one fixed `systemctl --failed` fallback. Live commands such as `free`, `ps`, and `ss` use validated arguments, no shell/sudo, a five-second timeout, a 200,000-byte output limit, and at most two concurrent probes.

See [architecture and failure boundaries](docs/ARCHITECTURE.md), [design decisions](docs/DECISIONS.md), and [exact data sources/command restrictions](docs/DATA_SOURCES.md).

## Getting Started

### Prerequisites

- A Linux host with systemd, an enabled/running `cron.service`, and sudo access from your normal non-root account.
- Ollama running separately, with an installed tool-calling model your hardware can run.
- Node.js 20.19.x is the tested frontend toolchain; see [tooling compatibility](docs/EVALUATION.md#tooling-compatibility) before using another version.

### Setup

1. Download the project and enter its directory:

   ```bash
   cd syssage
   ```

2. Edit [config.toml](config.toml): select your timezone, Ollama host/model, and server settings. The default backend bind is `0.0.0.0:9701`; use `127.0.0.1` for local-only access. Set `public_url` to the browser address you want advertised.

   > **Note:** Set `[llm].ollama_host` to your Ollama URL and `[llm].ollama_model` to an installed tool-calling model. The default `http://127.0.0.1:11434` means this machine. Ollama must be running and reachable: the website can open without it, but model-powered answers cannot work.

3. Install/start from your normal account:

   ```bash
   sudo ./start.sh
   ```

   Bootstrap checks Python 3.11+, Node.js, and C++17/CMake dependencies, optionally installing missing APT packages. It installs the daemon/backend, builds the UI, and configures boot startup. No separate production frontend server is needed.

4. Open **http://127.0.0.1:9701**, or `http://<host-ip>:9701` from another machine when bound to all interfaces. Expose diagnostics only to a trusted network.

   ```bash
   ./start.sh status
   curl -fsS http://127.0.0.1:9701/api/v1/health
   ```

   Check daemon/backend status and the health JSON. Health `ok` alone does not establish fresh collection; see [health semantics](docs/API.md#health).

After installation, edit **`/etc/syssage/config.toml`** and restart; repository configuration is only the initial template. Databases live in `/var/lib/syssage`; installed logs live in `/var/log/syssage`.

### Status, Logs, and Shutdown

Run these from the project directory:

| Command | Purpose |
| --- | --- |
| `./start.sh status` | Check daemon and backend session status |
| `./start.sh logs` | Follow daemon and backend logs |
| `sudo ./start.sh stop` | Choose to stop both components or answer separately for each |
| `sudo ./start.sh restart` | Restart both components |
| `sudo ./start.sh uninstall` | Remove the installation with cleanup choices |
| `./start.sh check-config` | Validate repository TOML and log the result; does not start services |
| `./start.sh check` | Prepare development dependencies, then run component lint/type/tests and frontend/daemon builds |

`stop` offers both components or each separately. Enter means No; EOF cancels. Backend-only stop leaves collection running; daemon-only stop leaves the UI without new collection. Data/boot startup remain; Ollama is untouched.

Neither check command tests service health. Daemon tuning is validated by the daemon, not `check-config`. `check` can recreate large dependencies/builds. See [operations and troubleshooting](docs/SPEC.md#15-installation-and-lifecycle).

### Uninstall Choices

Uninstall offers **combined** or **individual** cleanup for six categories: collected events/metrics, chats, logs, Python/Node dependencies, builds/test caches, and installed settings/backend-user.

Combined **Yes** removes all six; **No** keeps all six. Individual mode asks separately. Review the summary/final confirmation. Services, boot entries, binaries/launchers, and served UI are always removed; repository source/template remain.

**Destructive:** `sudo ./start.sh uninstall --yes` removes all six without prompting, including installed configuration/backend-user. Shared system packages and Ollama remain. See [retention/reinstall details](docs/SPEC.md#uninstall).

### Validation Status

Recorded local results: **752 backend tests (93.71% coverage), 83 frontend tests, 165 daemon tests**; daemon tests also passed under sanitizers. This is not production/model-accuracy certification. Privileged install/reboot acceptance and dependency advisories remain open: [dated evidence and limitations](docs/EVALUATION.md#recorded-local-validation-16-november-2026).

## Repository Structure

```text
syssage/
|-- backend/       # FastAPI, evidence queries, chat, live probes, tests
|-- daemon/        # C++ collectors, SQLite writer, tests
|-- frontend/      # React UI and tests
|-- deploy/        # Installation, tmux lifecycle, systemd, uninstall
|-- scripts/       # Development and validation helpers
|-- docs/          # Architecture, data sources, API, troubleshooting
|   `-- images/    # Architecture diagram
|-- demos/         # Incident recording; general walkthrough planned
|-- config.toml    # Initial application configuration
`-- start.sh       # Main lifecycle entry point
```

Application settings belong in [config.toml](config.toml). The backend's [pyproject.toml](backend/pyproject.toml) defines Python packaging, dependencies, and tooling; it is not a second application configuration.

### Further Reading

| Reader | Documents |
| --- | --- |
| Users | [Supported questions and example investigation](docs/QUESTIONS.md), [evidence sources and limits](docs/DATA_SOURCES.md) |
| Technical reviewers | [Architecture](docs/ARCHITECTURE.md), [design decisions](docs/DECISIONS.md), [validation evidence](docs/EVALUATION.md) |
| Developers/administrators | [API](docs/API.md), [collector](docs/DAEMON.md), [implementation and operations reference](docs/SPEC.md) |
