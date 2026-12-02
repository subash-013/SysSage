# SysSage collector daemon

For administrators troubleshooting collection and developers working on the collector.
Ordinary setup is covered in the [README](../README.md#getting-started).

The C++17 `syssage-daemon` continuously records Linux health evidence in SQLite. It has no listening
port and does not change monitored configuration. Collection uses direct files/APIs except one
constant `systemctl --failed` fallback when failed-unit D-Bus discovery fails.

See [architecture](ARCHITECTURE.md), [exact data sources/bounds](DATA_SOURCES.md), and the
[current implementation reference](SPEC.md).

## Managed operation

Run lifecycle commands from the project directory:

```bash
sudo ./start.sh
./start.sh status
./start.sh logs
```

The first command installs if needed, otherwise starts the installed system. Installation requires
sudo from the intended non-root user, an active/enabled `cron.service`, and separate Ollama/model
setup. The daemon uses systemd; the backend uses user-owned tmux with cron boot startup.
There is no managed `run/daemon.pid` or `run/daemon.log`.

Daemon-only inspection:

```bash
systemctl status --no-pager syssage-daemon.service
sudo journalctl -u syssage-daemon.service -n 50 --no-pager
```

Installed daemon logs also live at `/var/log/syssage/daemon.log`.
Startup logs `ready`; the default five-minute heartbeat reports records written, write failures,
drops, queue depth, and database size. These are measurements to inspect, not fixed healthy
CPU/memory promises.

The daemon reports systemd status text `collecting` while running, `stopping` during graceful
shutdown, then `stopped` after the writer exits (or `stopped after event loop failure`).
The systemd `Active` state remains authoritative; forced termination cannot send a final message.

### Check collection freshness

The default backend health URL is:

```bash
curl -fsS http://127.0.0.1:9701/api/v1/health
```

`last_metric_ts` is the latest stored minute's epoch-second timestamp; compare with `server_time`.
The health endpoint does not mark a readable stale database unhealthy solely because of age.
Minute timestamps are floored; startup/partial minutes and failures affect their interpretation.

An optional read-only database check, using an account authorized for the installed data:

```bash
python3 - <<'PY'
import sqlite3
import time

with sqlite3.connect("file:/var/lib/syssage/events.db?mode=ro", uri=True) as db:
    last = db.execute("SELECT MAX(ts_minute) FROM metrics_1m").fetchone()[0]
    print("latest metric:", last)
    print("age in seconds:", None if last is None else int(time.time()) - last)
    print("recent events:", db.execute(
        "SELECT id,topic,severity,type,message FROM events ORDER BY id DESC LIMIT 5"
    ).fetchall())
PY
```

No sample is not a healthy zero. Investigate stale timestamps alongside daemon status, journal,
drop/write-failure counters, and collection errors.

## Stop and restart

```bash
sudo ./start.sh stop
sudo ./start.sh restart
```

Stop asks "Stop both backend and daemon?" Yes stops both, backend first. No asks separately about
the backend/website and collector daemon. Enter means No; EOF cancels before any stop command.
All choices are collected before stopping anything. Restart still restarts both without prompts.
The website/API stops only when the backend is selected; collection stops only when the daemon is
selected. Data, dependencies, configuration, and boot startup remain; Ollama and unrelated
services are untouched. The components can start again after reboot.

For intentional daemon-only maintenance:

```bash
sudo systemctl stop syssage-daemon.service
sudo systemctl start syssage-daemon.service
```

An explicit systemd stop is not automatically undone by `Restart=always`. Stopping only the daemon
leaves the backend running but prevents new collection. SIGINT/SIGTERM trigger journal shutdown,
partial-minute aggregation, a stopped event, and queue draining. Forced termination, queue
overload, or storage failures can lose records; there is no fixed maximum-loss guarantee.

For removal, `sudo ./start.sh uninstall` offers combined or individual choices across six
categories, including installed settings. Combined Yes and `--yes` remove installed
`/etc/syssage/config.toml` and the backend-user record as well as databases, logs, dependencies,
and builds/caches. The repository template remains. Retained installed files keep the ownership
marker for safe reinstall; a full installed cleanup removes it. See [uninstall details](SPEC.md#uninstall).

## Build and manual execution

The managed bootstrap builds the production binary. For collector development:

```bash
cmake -S daemon -B daemon/build -DCMAKE_BUILD_TYPE=Release -DSYSSAGE_BUILD_TESTS=ON
cmake --build daemon/build -j
ctest --test-dir daemon/build --output-on-failure
```

Requirements: C++17 compiler, CMake >=3.16, SQLite with FTS5, and libsystemd headers/libraries.
CMake uses installed spdlog, nlohmann/json, and toml++ packages where found, fetching missing ones.
GoogleTest is used/fetched only when tests are enabled.
It can use `SYSSAGE_SYSROOT` or `~/.local/syssage-sysroot` for libsystemd discovery.
`-DSYSSAGE_SANITIZE=ON` enables the configured sanitizer build.

CLI: `syssage-daemon [--config PATH] [--init-db] [--version] [--help]`.
The default config path is `/etc/syssage/config.toml`. `--init-db` initializes/migrates the events
schema and exits.

For manual foreground execution, first use a separate test configuration pointing to writable
test database/log paths, and ensure no managed collector writes the same database. Then run the
binary with `--config` pointing to that file. Do not launch a second collector against the
production events database.

## Configuration and service account

The managed daemon reads `/etc/syssage/config.toml`, initially derived from the repository
[template](../config.toml), not a daemon-local settings file. Relative paths resolve against the
selected file. Edit installed settings and use the managed restart command to apply changes.
The application `check-config` command parses TOML and checks shared/backend settings;
the daemon validates its own collector tuning when it loads the file.

| Section | Purpose/defaults |
|---|---|
| `[database]` | Events database; managed path `/var/lib/syssage/events.db` |
| `[logging]` | Level, directory, file size, backups; installed log directory `/var/log/syssage` |
| `[daemon]` | Proc/sys roots; optional queue capacity and heartbeat interval |
| `[intervals_s]` | Basic samples 5s, processes 10s, disk usage 60s, failed units 30s, diagnostics 60s |
| `[retention_days]` | Events/diagnostics 14 days, minute metrics 30 days |
| `[triggers]` | Sustained CPU/memory/PSI thresholds and disk/cooldown settings |
| `[network]`, `[disk]` | Basic interface exclusions and device-mapper inclusion |
| `[journal]` | Deduplication, per-unit rate limits, security identifiers |

CPU thresholds are machine-wide percentages; process CPU can exceed 100% across multiple cores.
Threshold choice should reflect the workload and host, not be lowered merely to call a test passed.

The [systemd unit](../deploy/systemd/syssage-daemon.service) uses `Type=notify`,
`WatchdogSec=30`, `Restart=always`, and the dedicated `syssage-daemon` account. It declares journal
groups, `MemoryMax=150M`, `NoNewPrivileges`, filesystem restrictions, and write paths for data/logs.
The memory limit is a service cap, not measured normal usage.

The authorized installer creates the daemon's journal memberships and configures data/log access
for the installing backend user through ACLs. Backend live-journal permissions are separate.
Chat never changes memberships, permissions, or drivers. A journal access failure is recorded as
a collector limitation while other collection can continue.

## Internal pipeline

- **Reactor:** epoll, timerfds, journald readiness, and signalfd for shutdown.
- **Collectors:** CpuMem, Psi, Disk, Network, Processes, FailedUnits, Inventory, Diagnostics,
  plus the event-driven Journal collector. Inventory refreshes at startup and daily.
- **Aggregation/triggers:** minute summaries, sustained threshold events, context snapshots,
  journal classification/deduplication/rate limits, and bounded extended history.
- **Writer:** sole SQLite writer; migrations before readiness, batched transactions, retention.

The queue defaults to 10,000 records. It drops eligible informational records first, but when
none can be dropped, an incoming non-droppable record can evict the oldest record. No class of
record has an absolute delivery guarantee. The writer reports drops and write failures.

Tables are `schema_meta`, `events`/FTS, `metrics_1m`, `inventory`, and `diagnostic_samples`.
Events schema version 2 is additive; older retained data remains, but new detail is not backfilled.
WAL, normal synchronous mode, foreign keys, busy timeout, and shared-file permissions support
the backend reader. Schema definitions are in [schema.cpp](../daemon/src/storage/schema.cpp).

Collection is bounded and permission-dependent. See [DATA_SOURCES.md](DATA_SOURCES.md) for exact
sources, extended per-entity caps/statuses, threshold semantics, and the constant command fallback.
