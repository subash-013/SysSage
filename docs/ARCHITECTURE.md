# Architecture

Technical overview for readers and contributors; [setup and everyday operation](../README.md#getting-started)
are documented separately.

![SysSage components and data flow](images/architecture.svg)

SysSage has three runtime parts. The collector and backend share an SQLite schema, not a network
API. The application writes its own databases/logs but does not change monitored resources.

## Collector

The [C++ daemon](../daemon/src/daemon.cpp) uses an epoll reactor with timerfds and signal handling.
It collects basic metrics, processes, journal events, failed units, inventory, and extended
diagnostics. Sources are kernel files and system APIs; a constant failed-unit `systemctl` fallback
is the only external collector command.

Samples feed minute aggregation, threshold detection, and incident snapshots. A bounded queue
connects the reactor to the sole events-database writer thread. The writer applies schema
migrations, batches records, and performs retention. Queue overload or storage failures can lose
records; counters and errors report these limitations.

## Backend and model

The [FastAPI backend](../backend/app/main.py) serves the built UI and the HTTP/SSE API:

1. Validate/save the question and resolve its diagnostic intent.
2. For historical questions, resolve the time window/topics and query recorded evidence.
3. For current questions, run a separate model loop offering only validated live tools.
4. Stream the answer and persist completed assistant messages with metadata/session state.

Historical and live tools are not mixed in one loop. Historical SQL is backend-defined; the model
does not supply SQL. Events access uses SQLite `mode=ro` and `query_only`; chats use a separate
read/write database. Blocking database work runs through `asyncio.to_thread`.

Ollama supplies the configured tool-calling model. DSPy routing/time extraction is enabled by
default; disabling `[llm].use_dspy` selects the non-DSPy paths. Python validates model-selected
arguments and owns the tool loop. Some capabilities, refusals, unavailable-data notices, and
precomputed historical tables are returned without model composition.

## Browser UI

The [React frontend](../frontend/src/) has a conversation sidebar and chat area. It supports
creation, history, rename/delete, Markdown tables/citations, streamed answers, Stop, and Retry.
Sessions are created lazily on first send. Streaming state is keyed by session, allowing navigation
without intentionally aborting another session's stream.

Production uses one backend port, `9701` by default, for API and UI. Vite's optional development
server uses `9702`; it is not a separate managed production service.

## Deployment and failure boundaries

- systemd manages only `syssage-daemon.service`, with watchdog/restart settings.
- The backend runs as the installing non-root user in the `syssage-managed` tmux server.
- Before creating a backend session, the launcher checks that the configured address/port can
  bind. A newly created session is stopped if readiness fails; an existing session is not removed
  merely because a repeated startup readiness check fails.
- `/etc/cron.d/syssage` starts the backend at reboot; the launcher waits for the daemon.
  It does not supervise later backend crashes.
- Ollama is a separately managed prerequisite. SysSage does not install its models or stop it.
- `stop` prompts to stop both or select each component separately; data and next-boot startup remain.
- Uninstall offers six cleanup categories, including installed configuration and backend-user.
  Combined Yes or `--yes` removes all six; the repository template remains. Retained installed
  files keep the ownership marker needed for safe reinstall.
- Live diagnostics use reviewed argument validation, not an OS sandbox.

The privileged installer builds the Python package from a temporary copy of its packaging file
and application sources. This keeps root-owned build/egg-info output out of the user's repository.
Managed settings remain authoritative in `/etc/syssage/config.toml`; the repository file is only
the initial template.

See [operations/configuration](SPEC.md), [API](API.md), [collector internals](DAEMON.md),
[question behavior](QUESTIONS.md), and [data sources/command rules](DATA_SOURCES.md).
