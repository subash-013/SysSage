# SysSage: current implementation and operations

This is an as-built reference, not the original build-agent instructions or a list of future
milestones. Executable schemas, configuration, scripts, and tests are linked instead of duplicating
their full contents. Deployment-dependent behavior is identified rather than presented as certified.
It is intended for maintainers and advanced administrators; ordinary users can start with the
[README](../README.md) and [question guide](QUESTIONS.md).

## 1. Product

SysSage records Linux health evidence and answers historical/current diagnostic questions through
a chat interface. A C++ collector writes SQLite; FastAPI queries evidence and coordinates Ollama;
React presents the conversation. The default Ollama endpoint is local. Configuring a remote model
endpoint changes where question/evidence data is sent.

Historical conclusions require recorded evidence. Collection cannot reconstruct periods before
installation, gaps, or detail that was never sampled. A model explanation is not proof of causation.

## 2. Scope

Implemented: minute metrics, notable events/snapshots, extended per-entity diagnostics, historical
queries/tables, validated live probes, streaming chat, session history/rename/delete, configuration
validation, managed startup, and selective uninstall.

Not implemented: automatic repair, arbitrary shell access, authentication/multi-user isolation,
multi-host monitoring, charts/media generation, exhaustive change/connection auditing, or learned
anomaly detection. Temperature, cgroup-v2, service-state, and NVIDIA history **are** implemented,
subject to source permissions/support and collection bounds.

## 3. Architecture and request flow

See the [component diagram and flows](ARCHITECTURE.md).

Questions are validated and saved, then routed. Historical requests resolve a time window/topics,
gather recorded evidence, and optionally use historical model tools. Current requests use a separate
live-tool loop. Python enforces tool arguments and limits; the model never supplies SQL or obtains
a shell. Some notices/tables are rendered directly. Completed answers and session state are saved
to the chat database and delivered through HTTP/SSE.

## 4. Repository

See the [repository map](../README.md#repository-structure). Important responsibilities:

- [daemon/](../daemon/): collection, event pipeline, events schema/migrations, retention.
- [backend/app/](../backend/app/): API, services, repositories, model clients, live validation.
- [frontend/src/](../frontend/src/): UI, API client, stream/session state.
- [deploy/](../deploy/): installer, systemd daemon unit, tmux launcher, tmpfiles, uninstaller.
- [start.sh](../start.sh): bootstrap, lifecycle entry point, development checks.
- [config.toml](../config.toml): initial application settings, with inline parameter descriptions.

Dependency/tool manifests are not duplicate application configuration.

## 5. SQLite data contracts

### 5.1 Ownership and timestamps

The daemon is the sole writer of `events.db`; the backend opens it with `mode=ro` and
`PRAGMA query_only=ON`. The backend owns writable `chat.db`. Both use SQLite WAL.

| Data | Timestamp representation |
|---|---|
| `events.ts`, `diagnostic_samples.ts` | UTC epoch milliseconds |
| `metrics_1m.ts_minute` | UTC epoch seconds, floored to a minute |
| Chat session/message timestamps | UTC epoch milliseconds |
| API `last_metric_ts`, `server_time` | UTC epoch seconds |
| SSE window start/end | ISO 8601 strings with timezone offsets |

### 5.2 Canonical DDL and migrations

The exact events DDL is in [storage/schema.cpp](../daemon/src/storage/schema.cpp).
Tables are `schema_meta`, `events`, `metrics_1m`, `inventory`, and `diagnostic_samples`;
`events_fts` and triggers index event text. Event columns include severity/topic/source/type,
optional unit/PID/process, message/count, and JSON fields/context.

Schema version **2** adds indexed extended diagnostic history. Diagnostic rows contain timestamp,
category, topic, entity, availability status, measured interval, and JSON values. This is a
database schema version, not the daemon's software release version.

Events migrations are transactional; a daemon rejects a database newer than it supports.
Chat migrations live in [db/migrations/](../backend/app/db/migrations/), use `PRAGMA user_version`,
and run transactionally on open; newer chat schemas are rejected. Back up databases consistently
before upgrades. Missing extended history is not backfilled.

### 5.3 Topics and availability

Topics are `cpu`, `memory`, `disk`, `network`, `services`, `kernel`, `process`, and `security`.
Severity is `info`, `warning`, `error`, or `critical`. Event types include journal classifications,
CPU/memory/PSI/disk triggers, lifecycle/collector notices, diagnostic thresholds, and observed
service transitions.

Extended availability states are `ok`, `warming_up`, `partial`, and `unavailable`. Missing or
unsupported measurements are not healthy zeros. See [exact sources/bounds](DATA_SOURCES.md).

### 5.4 Retention

Defaults: events and extended diagnostics 14 days; minute metrics 30 days. The writer runs
retention at startup and hourly. Backend historical windows are limited by configured
`[retention_days].events`, even when older minute rows remain. Retention does not guarantee
continuous data coverage.

## 6. Collector runtime

The daemon has no listening port. A reactor schedules collectors; a separate writer owns the
events SQLite connection. systemd readiness follows database initialization. The service has
watchdog notifications and restarts after unexpected termination.

SIGINT/SIGTERM request journal shutdown, partial-minute flush, a stopped event, and queue draining.
An explicit systemd stop does not trigger `Restart=always`; later boot/start can run it again.
See [daemon operation and internals](DAEMON.md).

## 7. Collection sources

Collection uses `/proc`, `/sys`, filesystem statistics, journal APIs, systemd D-Bus, and optional
NVIDIA NVML. The sole external collector command is the constant failed-unit fallback:

```bash
systemctl --failed --no-legend --plain 2>/dev/null
```

Default intervals are 5 seconds for basic samples, 10 for processes, 30 for failed units, and 60
for disk usage/extended diagnostics. Inventory refreshes at startup and daily. Exact sources,
categories, thresholds, permissions, and live command forms are in [DATA_SOURCES.md](DATA_SOURCES.md).

## 8. Aggregation and failure handling

Basic samples produce per-minute summaries and top-process lists. Triggers preserve contextual
snapshots; journal events are classified, deduplicated, and rate-limited. Extended samples retain
entity/time identity and actual observation intervals.

The bounded queue prefers dropping informational events. If it contains only non-droppable
records, an incoming non-droppable record can evict the oldest record. Therefore metrics and
warning/error records are **not guaranteed lossless**. Drop counts, write failures, and coverage
must be considered when interpreting evidence.

## 9. Collector build and checks

C++17, CMake >=3.16, SQLite with FTS5, libsystemd, and CMake-fetched dependencies are used.
The [CMake configuration](../daemon/CMakeLists.txt) defines warnings, tests, and optional sanitizers.
CI checks formatting and runs normal/sanitizer builds. There is no current deployment-wide CPU,
memory, or storage-growth certification.

## 10. Backend

### 10.1 Layers

HTTP routes delegate to services, which use repositories/model clients. Domain models carry
windows, evidence, and session state. Blocking SQLite calls run through `asyncio.to_thread`.

### 10.2 Configuration

Repository defaults: backend `0.0.0.0:9701`, advertised URL `http://127.0.0.1:9701`, optional Vite
port `9702`, timezone `Asia/Kolkata`, Ollama `http://127.0.0.1:11434`, model `llama3.3:70b`.
Choose an installed tool-calling model your hardware can run.

[config_file.py](../backend/app/config_file.py) validates application settings;
[config.py](../backend/app/config.py) constructs backend settings. Application sections reject
unknown keys, missing required keys, and invalid values. The daemon separately validates its
known tuning values and supplies defaults for omitted tuning keys. Relative paths resolve
against the configuration file's directory.
`SYSSAGE_CONFIG` selects a file for repository checks/manual processes. Managed start/restart uses
`/etc/syssage/config.toml`; reinstall preserves and uses that file.

Managed installation requires built frontend mode, automatic database setup, and database paths
`/var/lib/syssage/events.db` and `/var/lib/syssage/chat.db`. The installer initially sets installed
logs to `/var/log/syssage` and built assets to `/opt/syssage/frontend/dist`. Custom filesystem
locations need matching permissions/service policy, not just an edited path.

### 10.3 Events access

[EventsDb](../backend/app/db/sqlite.py) does not create missing events files. Repositories bind
values, whitelist selectable columns/JSON metrics, and issue read-only queries. Missing/unreadable
history is surfaced. Live tools do not require the events database.

### 10.4 Chat storage

Chat sessions/messages are persisted separately with cascading message deletion. User messages are
saved before answering; completed assistant messages include metadata. Cancelled or failed turns
need not contain a persisted partial assistant answer.

### 10.5 Time and topics

Rules, date parsing, and configured model-assisted extraction resolve windows in the application
timezone, validate them, and clamp to now/retention. Follow-ups can reuse or shift the previous
window. Exact missing-data and current/historical behavior is described in [QUESTIONS.md](QUESTIONS.md).

### 10.6 Model tools

Historical tools retrieve events, metrics, snapshots, searches, top processes, and diagnostics.
Live tools are `get_live_system` and `run_readonly_command`. They are offered in separate loops.
Default tool rounds: `[backend].max_tool_steps = 3`; live calls also have a six-call total budget.
Live subprocesses have a 5-second timeout, 200,000-byte output cap, and concurrency limit two.
Model-visible evidence has additional character/row bounds.

### 10.7 Prompts and model behavior

Prompts live in [llm/prompts.py](../backend/app/llm/prompts.py) and
[live_diagnostics.py](../backend/app/services/live_diagnostics.py). DSPy routing/time extraction
is enabled by default and can be disabled through `[llm].use_dspy`.
Prompts request evidence-grounded answers; backend validation, not prompting, authorizes tools.

### 10.8 HTTP API

[API.md](API.md) documents create/list/load/rename/delete sessions, chat, health, and HTTP errors.
No application API key/account is required or provided.

### 10.9 Streaming protocol

SSE over POST uses `status`, optional `meta`, `token`, optional `reset`, and terminal `done`/`error`.
Idle comments provide heartbeats. Client cancellation can interrupt terminal delivery.
See [API.md](API.md#sse) and [sse_frames](../backend/app/api/sse.py).

### 10.10 Backend validation

Pytest covers repositories, routing/time handling, evidence/tools, model errors, streaming, and
isolated lifecycle/uninstall behavior. Ruff and mypy provide lint/format/type checks. Mocked host
tests do not replace privileged installation/reboot verification.

The advertised website URL and Ollama endpoint require HTTP/HTTPS and a hostname, with a valid
port if supplied. Embedded credentials, whitespace, query strings, and fragments are rejected;
validation errors for these URL rules do not repeat the rejected URL.

## 11. Access and privacy

The default bind is all interfaces, **not loopback-only**, and there is no authentication.
Restrict access to a trusted network or provide an authenticated access layer. CORS is not access
control. Collector process snapshots omit arguments/environment, but diagnostic/journal text can
still contain sensitive information; protect databases, logs, and the UI.

Live execution uses reviewed argv validation, not an OS sandbox. It never uses sudo or a shell.
Installation/dependency fetching can access package registries; runtime model traffic uses the
configured Ollama host. Local-model defaults are not a claim that installation is offline.

## 12. Frontend

Routes are `/` and `/c/:sessionId`. Sessions are lazily created on first send; the sidebar provides
history and rename/delete. Markdown/GFM renders tables and event citation chips. Stop aborts the
client request; Retry sends another turn and can leave repeated user text in stored history.

Production assets are built by the installer and served by FastAPI with SPA fallback. There is no
separate production frontend process to stop. Optional Vite development settings come from
`[server]`; the development port defaults to 9702. No API-type generation command is provided.
The bootstrap's Node.js 18 minimum check is not sufficient for every locked development dependency;
see [tested tooling and compatibility](EVALUATION.md#tooling-compatibility).

## 13. Conversation memory

The default `[backend].history_turns_messages = 6` counts messages, not six user/assistant pairs.
Persisted session state supports historical follow-ups. Tool results/evidence bundles are not
stored as conversational turns; evidence is retrieved again. There is no vector database or
cross-session memory.

## 14. Logging and troubleshooting

Components log to the terminal and rotated files; production daemon output also reaches journald.
Defaults are `INFO`, 10MB per file, five backups. Backend logs are structured JSON.

| File/output | Location |
|---|---|
| Bootstrap early/stop logs | Repository `logs/start.log`, before configuration has been loaded |
| Bootstrap after config load | `<logging.directory>/start.log` for the selected file |
| Installed backend/daemon | `/var/log/syssage/backend.log`, `/var/log/syssage/daemon.log` |
| Boot launcher failure | System journal tag `syssage-backend-start` |

### Root-owned repository log error

`cannot write the log file .../logs/start.log` means logging failed, not that configuration was
validated. Older privileged invocations could create the directory/file as root, preventing the
normal project user from appending. The updated logger preserves repository-owner ownership for
the default project log directory/active startup log during privileged calls. It does not change
ownership of arbitrary configured log locations, and rejects direct startup-log symlinks.

To repair an existing root-owned default log using the updated script:

```bash
sudo ./start.sh check-config
./start.sh check-config
```

This validates the repository configuration and repairs the project log ownership through the
privileged invocation; it does not start/stop SysSage services. The repository must belong to the
intended development user. Do not solve this with `chmod 777`, recursive repository ownership
changes, or routine `sudo ./start.sh check`.

An isolated "Validating configuration ..." line is a step announcement, not a success result.
Look for `configuration OK` and exit status zero. Custom log-directory permission problems still
require an administrator to correct permissions for the appropriate account.

## 15. Installation and lifecycle

Run commands from the project directory, normally as the intended non-root user.
First setup requires sudo, systemd, an already active/enabled `cron.service`, and separately
configured Ollama/model. Bootstrap checks/builds dependencies and can install missing APT packages
when `[bootstrap].install_system_packages` permits. Existing installed configuration/databases
are preserved.

```bash
sudo ./start.sh
./start.sh status
curl -fsS http://127.0.0.1:9701/api/v1/health
```

URLs above assume the default port/bind. Set `[server].public_url` to the desired advertised
browser address; changing it alone does not change binding.

Only the daemon uses systemd (`syssage-daemon.service`). The backend runs as the installing user in
tmux server `syssage-managed`, with session name from `[bootstrap].tmux_session_name`.
`/etc/cron.d/syssage` starts it at reboot; the launcher waits up to 120 seconds for the daemon.
It does not restart later backend crashes. Runtime code/assets/environment live under
`/opt/syssage`; settings/ownership metadata under `/etc/syssage`.

The privileged Python installation stages the packaging file and application sources in a
temporary directory, removed on success or failure. This prevents its package builder from
creating root-owned metadata/build output in the user's repository. It does not repair metadata
left by older installers; do not run development checks with sudo to work around old permissions.

Before creating a backend tmux session, the launcher attempts to bind the configured address/port.
A conflict or invalid bind address fails with an actionable error. If a new session then fails
HTTP/events-database readiness, it is stopped and startup returns nonzero. Existing managed
sessions are not stopped just because a repeated readiness check fails. The preflight does not
reserve the port; a later bind race still fails through normal process/readiness checks.
Model reachability is not a startup-readiness requirement; unavailable models produce degraded
health and diagnostic-answer errors while the UI and stored chats remain accessible.

### Command meanings

| Command | Actual behavior |
|---|---|
| `sudo ./start.sh` | Install if necessary, otherwise start daemon and backend |
| `sudo ./start.sh stop` | Prompt to stop both, or ask separately about backend and daemon |
| `sudo ./start.sh restart` | Stop backend, restart daemon, then start backend |
| `./start.sh status` | Show daemon systemd status and the managed backend tmux session |
| `./start.sh logs` | Tail daemon/backend installed log files; Ctrl+C stops the viewer only |
| `./start.sh check-config` | Validate the selected repository/manual config and write startup logs |
| `./start.sh check` | Prepare development dependencies and run component checks |
| `sudo ./start.sh uninstall` | Remove managed installation with cleanup choices |

`check-config` validates application values and TOML structure; daemon-specific tuning is checked
by the daemon when loading the file. It does not test database freshness, model reachability,
port availability, or service health. Select the installed config explicitly when validating its
settings outside managed startup:

```bash
SYSSAGE_CONFIG=/etc/syssage/config.toml ./start.sh check-config
```

`check` runs backend Ruff lint/format, mypy, and pytest; frontend ESLint, TypeScript, Vitest, and
the production build; and daemon CMake build/CTest. It can recreate large environments, Node
packages, build outputs, and caches. It is not a quick health check, does not explicitly start the
application, and does not run the fault scripts. Neither check command starts a separate frontend
or Ollama.

### What stop does and does not do

First it asks "Stop both backend and daemon?" Yes selects both; No asks "Stop backend/website?"
and "Stop collector daemon?" separately. Enter means No, invalid answers retry, and EOF cancels
before any stop command. Selecting neither changes no service. All answers are collected first.

For a selected backend, the launcher sends SIGTERM to its verified managed pane process, waits
for exit, and removes the managed session if it remains. For a selected daemon, the lifecycle
script requests `systemctl stop syssage-daemon.service`. When both are selected, the backend stops
first; if its shutdown fails, the script reports failure and does not issue the daemon stop.
Restart remains a noninteractive restart of both components.

Because FastAPI serves the built UI, stopping the backend makes the website/API unavailable,
while an unselected daemon keeps recording. Stopping only the daemon leaves the website/API
running without new collection, creating a recording gap. Databases, configuration, logs,
dependencies, and builds remain. Ollama and unrelated host services remain running.

Stop does **not** disable daemon enablement or remove cron: SysSage is still configured to start
after reboot. Explicit stop is not undone by the daemon's `Restart=always`. To remove boot startup
and installation files, use uninstall and select what to retain.

`running: systemctl stop ...` is the command announcement; systemctl usually prints nothing on
success. Check the command's exit status immediately, then inspect state:

```bash
sudo ./start.sh stop
echo $?
./start.sh status
```

Exit zero means the selected stop commands succeeded, or nothing was selected. A subsequent status
command returns nonzero if either managed component is stopped. Status checks process/session
state, not evidence freshness.

### Uninstall

Uninstall always removes managed services/boot entries, installed daemon/launchers, and served UI.
It offers combined or individual removal for:

1. Collected events/metrics database.
2. Chat database.
3. Logs.
4. Python environments and Node packages.
5. Generated builds and test caches.
6. Installed configuration/settings and backend-user record.

Combined Yes removes all six; No retains all six and skips per-category questions. Individual
mode asks separately. A summary/final confirmation precedes removal; empty Yes/No answers mean No.
EOF cancels instead of assuming consent.

The installed-settings choice removes `/etc/syssage/config.toml` and `/etc/syssage/backend-user`;
repository configuration/source/manifests remain unchanged. Kept data stays in place, and accounts
needed for retained data/logs remain. The ownership marker remains when settings or installed files
remain, allowing safe reinstall. With full installed cleanup, the marker and empty settings directory
are removed. Reinstallation uses retained settings if present, otherwise the repository template.
`sudo ./start.sh uninstall --yes` removes all six categories without prompts, including installed
settings. Shared packages, Ollama/models, and system journals are never part of that cleanup.

## 16. Verification limits

See [EVALUATION.md](EVALUATION.md) for automated checks and deployment acceptance.
The health endpoint's overall `ok` requires readable events and an available configured Ollama
model, not a recent sample, every collector working, or a successful diagnostic answer.
Permissions, drivers, optional utilities, collection budgets, model quality, and storage errors
remain operational dependencies. No document can honestly guarantee all deployment combinations.
