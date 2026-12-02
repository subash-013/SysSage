# SysSage: where every answer comes from

For readers checking evidence coverage and limitations, and contributors checking source/tool
contracts. Start with the [question guide](QUESTIONS.md) for a shorter usage-oriented explanation.

SysSage diagnostic tools read the following sources without changing monitored configuration,
services or files. The daemon and chat application still write their own SQLite databases.

1. **The daemon's own collection**: files under `/proc` and `/sys`, the systemd journal and the
   systemd D-Bus, written into `events.db` by the C++ daemon.
2. **`events.db`**, queried by the backend with fixed, parameterised SQL.
3. **Approved read-only live diagnostics** run by the backend (section 3).

The language model never gets a shell and never writes SQL. Data answers are composed from the
original question and retrieved evidence; prompts prohibit data-source footers and invented values.
Capabilities, explicit refusals and unavailable-data notices remain deterministic.

## 1. What the daemon collects (into `events.db`)

| Data | Read from | Interval | Stored in |
|---|---|---|---|
| CPU %, load average | `/proc/stat`, `/proc/loadavg` | 5 s, kept per minute | `metrics_1m` |
| Memory, swap | `/proc/meminfo` | 5 s | `metrics_1m` |
| Pressure (PSI) cpu / memory / io | `/proc/pressure/*` | 5 s | `metrics_1m`, `events` |
| Disk throughput and utilisation | `/proc/diskstats`, `/sys/block/*` | 5 s | `metrics_1m` |
| Disk space used | `/proc/mounts` + `statvfs()` | 60 s | `metrics_1m` |
| Network rx/tx, errors, drops | `/proc/net/dev` | 5 s | `metrics_1m` |
| Top processes by CPU and memory | `/proc/<pid>/stat` | 10 s | `metrics_1m` (top lists), event snapshots |
| Failed systemd units | systemd D-Bus `ListUnitsFiltered`, then `ListUnits` (fallback: `systemctl --failed`) | 30 s | `events` |
| Warning/error log events (OOM kills, disk I/O errors, segfaults, link up/down, SSH and sudo activity, service failures) | systemd journal (`sd_journal`, local only) | live | `events` |
| Host inventory (hostname, OS/kernel, logical CPU count, memory size, boot id/time) | `uname()`, `/etc/os-release`, `/proc/cpuinfo`, `/proc/meminfo`, `/proc/uptime`, boot-id file | startup and daily | `inventory` (latest values), `schema_meta` (boot/version metadata) |
| Daemon start/stop, collector errors | the daemon itself | on occurrence | `events` |

Trigger rules in the daemon (for example "CPU pressure above 40 % for 15 s") turn raw samples into
`events` rows. Retention is set in `[retention_days]` of `config.toml`: events 14 days, per-minute metrics 30
days. The backend reads at most `[retention_days] events` (14) days.

### Extended historical diagnostics (schema version 2)

The daemon additionally records these in `diagnostic_samples` every **60 seconds** by default
(`[intervals_s].diagnostics`, minimum 10). These are direct reads/library calls, **not additional
shell commands**. Existing five-second metrics continue unchanged.

| Category | Exact source | Recorded evidence |
|---|---|---|
| `cpu_modes` | `/proc/stat` aggregate `cpu` line | user, nice, system, idle, I/O-wait, IRQ, soft-IRQ, steal counters and interval percentages; guest time is not counted twice |
| `vm` | `/proc/vmstat`, page-size API | paging KiB, swap pages, page faults/major faults, supported reclaim/OOM counters and rates |
| `disk_device` | `/proc/diskstats`, `/sys/block` | device identity, raw read/write counts/sectors/times, IOPS, mean request latency, mean weighted queue depth, byte rates, in-flight I/O |
| `filesystem` | `/proc/mounts`, `statvfs()` | mount/device/type, total/free/available bytes, inode totals/free/usage |
| `interface` | `/proc/net/dev` | each visible interface's byte/error/drop counters and rates, including virtual interfaces within the cap |
| `tcp_snmp`, `tcp_netstat` | `/proc/net/snmp`, `/proc/net/netstat` | TCP retransmissions, connection failures/resets, timeouts, listen drops/overflows, supported segment counters and current established connections |
| `process_detail` | `/proc/PID/stat`, `io`, `status`, `limits`, directory entries in `fd` | PID plus start ticks (PID-reuse-safe), name/state/threads, interval CPU, RSS, I/O/fault counters and rates, selected memory gauges, observed descriptor count and soft/hard limits; no environment or command-line arguments |
| `file_handles` | `/proc/sys/fs/file-nr` | system allocated/unused file handles and limit |
| `cgroup` | `/sys/fs/cgroup` (v2) | path plus inode identity, `cpu.stat`, `cpu.max`, `memory.current`, `memory.max`, selected `memory.stat`, `memory.events`, `pids.current`, `pids.max`; CPU throttling/OOM counter rates |
| `temperature` | `/sys/class/hwmon/hwmon*/temp*_input`, available labels/max/critical/alarm files | sensor/chip identity, degrees C, exposed thresholds/alarms |
| `hardware_errors` | `/sys/devices/system/edac/mc/mc*/ce_count`, `ue_count` | supported corrected/uncorrected memory error counters and rates; other hardware failures still depend on kernel journal events |
| `gpu` | NVIDIA NVML (`libnvidia-ml.so.1`) read-only APIs | GPU UUID when available (otherwise index), name, utilization %, used/total memory bytes, temperature C |
| `service` | systemd D-Bus `ListUnits`, Service `GetAll` | loaded service state, MainPID, NRestarts, Result, main exit code/status, main start monotonic timestamp; observed changes emit `service_state_changed` with before/after evidence |

Each row contains `ts` (UTC epoch milliseconds), category, topic, entity, status, measured
`interval_ms`, and JSON values. Values also contain the configured `expected_interval_ms`. Numeric
counter rates are computed using **each entity's actual monotonic observation interval**, not an
assumed minute. First observations, counter resets and expired in-memory baselines prime the source
instead of producing a fabricated zero/rate. CPU I/O-wait can decrease on Linux; a decrease causes
that source to re-prime. Counter baselines are bounded to 8,192 keys and expire after 20 minutes.

Availability states are `ok`, `warming_up`, `partial`, and `unavailable`. Coverage rows and first/last
timestamps remain queryable even when an optional source fails. Missing permission, driver support,
files or sensor support is **not evidence of a healthy zero**. New collection failures emit
`collector_error`; repeated identical availability states are not logged every tick. Process
permission/exit limits remain in their records and aggregate scan coverage, without emitting one
error for every PID.

Additional conservative detection rules emit `diagnostic_threshold` evidence:

* inode usage >=90%;
* allocated system handles >=90% of the exposed limit;
* complete observed process FD count >=90% of its numeric soft limit;
* temperature at or above the device's exposed critical threshold;
* an increased cgroup OOM-kill counter;
* an increased EDAC uncorrected-memory-error counter.

Threshold events have a five-minute per-category/entity cooldown. They are simple evidence-backed
rules, **not learned anomaly baselines or proof of a root cause**. Existing CPU/memory/PSI/disk
triggers are unchanged. Service changes are polling observations, not an exhaustive audit trail.

Collection bounds (partial coverage is explicit):

* up to 128 block devices, eligible mounts, network interfaces and temperature sensors per tick;
  supported filesystem types are ext2/3/4, xfs, btrfs, vfat, f2fs, zfs, overlay and tmpfs;
* process scan: up to 4,096 PIDs / 150 ms, saving a union of top five I/O-rate, RSS and interval-CPU
  candidates (at most 15), not full per-PID history; FD enumeration stops at 4,096 entries;
* cgroup v2: root plus a rotating bounded sample (at most 128 groups), traversal depth six and a
  100 ms directory-walk budget; limits/events may be unavailable for root/delegated groups;
* loaded services: up to 256 per poll, 100 ms D-Bus call timeout and a 250 ms property-poll budget,
  continuing from an offset next poll; changing systemd list order makes rotation approximate
  under churn, and disappearing/unloaded units are not falsely called stopped;
* up to 16 NVIDIA GPUs; AMD/Intel GPU telemetry is not implemented. NVML errors, including driver
  mismatch, are persisted explicitly. Sensor/EDAC/NVML support is conditional.

These are local observations of resources visible to the daemon account/namespace. Reads of local
kernel files are bounded, but library/driver/filesystem calls are not a hard real-time guarantee.
Virtual/layered devices and nested cgroups can overlap: **do not sum them as independent totals**.
One-minute intervals can miss brief spikes/transitions. Increase collection only after measuring
overhead and database growth on the deployment.

Schema upgrade is additive and transactional: schema version 2 preserves existing events/metrics
and creates the indexed history table. An older daemon refuses a database marked with the newer
schema version; take a consistent database backup before deployment/downgrade. The backend can
still read version-1 databases, but explicitly reports that extended history has not begun.
Historical records are **not backfilled**. Extended rows follow event retention (14 days by
default), separately from the existing 30-day minute metrics.

Event snapshots include a timestamp/category reference to diagnostic history so the model can
retrieve evidence near an incident without copying every entity into every snapshot.

### Journal permissions

The daemon records a collector error if it cannot read the journal. The authorized managed
installer creates the dedicated daemon account with `systemd-journal`/`adm` memberships, and its
systemd unit declares supplementary groups. Chat tools never change account/group permissions.
For manual deployment or a remaining access failure, an administrator must inspect the actual
account/access policy and restart the daemon after any correction. Backend live journal access
depends on the installing user's permissions; the installer does not grant that user journal groups.

## 2. What the backend reads from `events.db`

All queries are read-only. Column names come from a whitelist.

| Used for | Query (summary) |
|---|---|
| Time-window evidence, per-day / per-hour tables | `SELECT ts_minute, <whitelisted columns> FROM metrics_1m WHERE ts_minute >= ? AND ts_minute < ?`, aggregated in Python |
| How long SysSage has been recording | `SELECT MIN(ts_minute), MAX(ts_minute), COUNT(*) FROM metrics_1m`, and `SELECT MAX(ts) FROM events WHERE type = 'daemon_started'` |
| Notable events for a window | `SELECT ... FROM events WHERE ts BETWEEN ? AND ? AND severity IN ('warning','error','critical')` |
| Event summary ("abnormal behaviour") | the same filter with `GROUP BY type, topic, severity, source` |
| Top processes at a minute | `SELECT top_cpu_json, top_mem_json FROM metrics_1m WHERE ts_minute = ?` |
| Full-text search | `events_fts` match on message, unit, process |
| Extended history and coverage | indexed half-open `diagnostic_samples` range, optional bound category/entity; numeric JSON paths come only from the backend whitelist |
| Extended metric peaks | sort all eligible numeric observations in the requested window, not a recent prefix; return value, entity, timestamp and measured interval |
| Extended per-day/hour tables | timezone-aware bucket boundaries joined to recorded samples; compute worst numeric observation in each bucket and preserve empty buckets as missing |

## 3. Every approved data-retrieval command

Backend commands and their argument rules are defined in `backend/app/services/system_probes.py`.
The fixed probes below accept only a validated PID, plain `.service` name and journal count.
The separate generated-command tool accepts additional reviewed argument forms described below.
Commands are launched directly, **without a shell or sudo**, using system executable
directories, `LC_ALL=C`, a 5-second timeout and a 200,000-byte output limit. A limit breach fails
explicitly and terminates the child. Cancellation also terminates/reaps the child. At most two
diagnostic subprocesses run concurrently per backend process.

| Probe | Exact command | Data retrieved |
|---|---|---|
| `system` | `uname -srm` | kernel name/release, architecture |
| `os` | `cat /etc/os-release` | distribution identity/version |
| `uptime` | `uptime` | OS uptime, user count, load averages; not daemon lifetime |
| `login_sessions` | `w --ip-addr` | visible logged-in user records, remote source addresses/hostnames and an sshd activity hint; current process command lines excluded from model evidence |
| `cpu` | `lscpu --json` | CPU hardware/topology, not utilization |
| `cpu_usage` | `vmstat -w 1 2` | second row samples one second; first row averages since boot |
| `temperature` | `sensors -j` | current visible hardware temperature sensors, labels and exposed high/critical thresholds in Celsius; requires `lm-sensors` |
| `memory` | `free --bytes --wide` | current RAM and swap figures in bytes |
| `pressure` | `grep -H . /proc/pressure/cpu /proc/pressure/memory /proc/pressure/io` | CPU/memory/I/O PSI values, labeled by file |
| `processes` | `ps -eo pid,ppid,comm,pcpu,pmem,rss,nlwp,stat --sort=-pcpu` | visible processes; CPU is lifetime average, RSS KiB |
| `process` | `ps -p PID -o pid,ppid,comm,pcpu,pmem,rss,nlwp,stat,etime` | one PID's state/resource details, not command-line arguments/environment |
| `disk_space` | `df -P -B1` | filesystem capacity/usage, bytes |
| `block_devices` | `lsblk --json --bytes --output NAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS,ROTA,RO` | device hierarchy, sizes, filesystem/mount metadata |
| `mounts` | `findmnt --json --output TARGET,SOURCE,FSTYPE` | mount targets, sources and filesystem types; no mount credentials/options |
| `interfaces` | `ip -j address show` | visible interface state and addresses |
| `network_stats` | `ip -j -s link show` | link counters, including bytes/errors/drops |
| `routes` | `ip -j route show` | main IPv4 routing table |
| `sockets` | `ss --listening --numeric --tcp --udp` | listening TCP/UDP sockets, not full connection history |
| `services_running` | `systemctl list-units --type=service --state=running --no-pager --plain --no-legend` | loaded running system service units |
| `failed_services` | `systemctl --failed --no-pager --plain --no-legend` | failed systemd units |
| `service` | `systemctl show --no-pager --property=Id,Description,LoadState,ActiveState,SubState,MainPID,Result,ExecMainStatus UNIT` | one system service's state and exit status; no execution/environment configuration |
| `journal` | `journalctl --boot --no-pager --output=json --lines=N --output-fields=__REALTIME_TIMESTAMP,PRIORITY,_SYSTEMD_UNIT,MESSAGE` | recent current-boot journal entries visible to the backend account |
| `gpu` | `nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits` | current NVIDIA GPU index/name/utilization/memory/temperature |
| `gpu_inventory` | `lspci -D -mm` | visible PCI VGA/3D/display controllers: PCI address, vendor and model; independent of NVIDIA driver telemetry |

GPU presence questions use `gpu_inventory`; failed NVIDIA telemetry is not evidence that GPUs
are absent. Basic display adapters are identified separately from compute/3D devices. PCI addresses
are not NVIDIA GPU indices. Empty inventory means no matching devices visible through PCI, not an
exhaustive proof of hardware absence. Missing `lspci`, malformed output and permission errors are
explicit collection limitations.

CPU hardware results include a normalized `cpu_topology` with logical CPUs, sockets, cores per
socket, threads per core and computed physical cores when both socket/core counts are available.
`CPU(s)` alone never establishes physical core count. VM/container results describe exposed topology.
Nested `lscpu` JSON is supported; missing topology is left unknown, not guessed.

Temperature readings are per sensor, not one overall system temperature. Missing sensors,
invalid readings and output truncation are reported rather than treated as healthy values.
The sensor command is optional and its absence is reported; no sensor configuration is changed.

`PID` must be an integer from 1 to 4,194,304 (booleans/strings rejected). `UNIT` must be a plain
`.service` name, not a path, wildcard, option or shell expression. Journal `N` is an integer 1-100
(default 50); optionally append the single validated argument `--unit=UNIT`. All unexpected arguments
are rejected before execution. No arbitrary paths, command text, scripts, command substitutions,
shell operators or privilege escalation are accepted by fixed probes.

### Generated read-only command proposals

`run_readonly_command(argv)` lets the model propose a command as an array, not shell text.
Every executable/argument is independently checked by `validate_readonly_command` before execution.
Accepted forms are the exact fixed probes above, their validated service/journal variants, and:

* `w` or `w --ip-addr`: read login-session records; no arbitrary options or user/file arguments.
* `ss`: reviewed TCP/UDP/numeric/listening/all/process/IPv4/IPv6/header flags (including safe compact
  flags such as `-tnp`), optional supported `state` including `established`, and optional
  `sport = :PORT` or `dport = :PORT`. Socket-kill and filter-file options are rejected.
* `ip`: optional JSON/statistics/IPv4/IPv6/details/brief flags, then
  `address|link|route|neigh [show|list]`; no add/delete/set/flush/batch operations.
* `ps`: all-process/no-header flags, validated PID lists, selected non-argument/non-environment
  output columns and sorting, in either `--sort FIELD` or `--sort=FIELD` form (likewise `--format`
  and `--pid`). `args`, environment output and unknown formats are rejected.
* `free`, `df`, `uname`, `hostname`, `uptime`: display flags only. **No operands are accepted**
  (no paths, no new hostname, no repeat interval), so they can only print.
* `nvidia-smi`: query-only allowlisted fields, fixed CSV format, optional numeric GPU index list.
  Includes temperature/utilization/memory/power readings; reset, configuration and output-file
  options are rejected.

For SSH remote-address questions, `login_sessions` reports the records visible to `w` and preserves
duplicate sessions. The source may be an IP, hostname, local display or unavailable. The `sshd`
activity flag is an indication from the currently displayed activity, not definitive proof of the
protocol or proof that other remote logins are not SSH. Login records can be stale or missing and
do not include all SSH TCP connections, port forwarding or noninteractive sessions. `w --ip-addr`
requests IP display where possible, not a guarantee of resolution. Socket/listener evidence is
separate; port 22 alone does not establish SSH service identity. Do not equate empty login records
with no network connections. Malformed output and command errors are reported explicitly.

Live output is compacted before it reaches the model (JSON is minified and padding whitespace is
collapsed) and is cut only as far as needed. A truncation notice appears only if rows were actually
omitted.

At most 32 nonempty argv elements of 256 characters each (2048 total characters) are accepted.
Whitespace inside arguments, shell operators/substitutions, control characters, executable paths,
interpreters, pipelines and scripts are rejected. The same timeout, output and concurrency limits
apply as for probes. Rejections are logged and returned to the model for another permitted approach.

This deployment uses **validation-based execution, not OS sandboxing**. DSPy/model safety judgments
are not trusted for execution permission. Unknown commands/options fail closed, even for an
apparently read-only question. Supporting another utility still requires reviewed rules and tests.
There is no unsandboxed unrestricted-command fallback.

The daemon has one additional constant command, used **only if systemd D-Bus fails**:

```sh
systemctl --failed --no-legend --plain 2>/dev/null
```

This existing daemon fallback uses `popen` (a shell) with a constant string and no user/model input.
All other daemon collection uses direct file reads/library calls, not shell commands.

### Question-to-tool flow and safety boundary

1. Obvious change requests are refused before any model or diagnostic call: "This is a read-only
   retrieval system..." The model is also instructed to refuse changes. This intent detection is
   helpful UX, **not the enforcement boundary**: even a misclassified request cannot access a
   mutation tool because none exists.
2. With DSPy enabled, a structured signature classifies current/historical/change/unsupported
   requests. Graph/chart/image/audio/video generation requests are also rejected by a preflight
   check, even when DSPy is disabled or the question asks for a shortened answer.
   Supported output is diagnostic text and Markdown tables, not media generation or unrelated tasks.
   Classification errors stop the turn explicitly; no command is run. Existing rule routing is
   used when DSPy is disabled. Neither router can bypass execution validation.
3. Current questions, including running-service/GPU questions, use the same local-model loop.
   The model chooses `get_live_system` or proposes `run_readonly_command` argv. The backend
   validates, executes, and returns the command, observation time and output/error. Structured
   probe output is parsed. Generated IP JSON and GPU CSV queries are also parsed; GPU columns are
   labeled from the executed query and mismatched columns fail explicitly. Other generated output
   is labeled text, not instructions. Supported TCP/UDP listings without process details also
   receive a backend-computed complete-output row count, distinct from SSH/session identity.
4. The original question stays in context. The model receives results as untrusted evidence and
   decides whether to request additional permitted evidence or answer. Tool activity appears in
   the chat status stream, and probe/argv/exit code are logged by the backend.
5. Unknown tools, invalid inputs, unavailable utilities, permission errors, malformed structured
   output, timeouts and output-limit breaches are recorded in server logs. The model receives
   a plain-language limitation instead of raw command/exception text. User-facing status messages
   do not include raw failures. Partial answers retain explicit check limitations.
   If all live retrieval fails, unsupported model guesses are suppressed and a separate no-tool
   model turn explains the sanitized reasons using the original question. If that model turn also
   fails or is empty, the same honest limitation text is used. A failed check is not evidence that
   the monitored system/service stopped. No successful retrieval means no claimed measurements.

Live turns allow at most six calls across the configured tool rounds. Model-visible results are
bounded to approximately 6,000 characters per call, with an explicit truncation notice when only a
prefix fits. Thus a large process/service/log listing is **not guaranteed complete**. Journal access
depends on the backend account; no automatic group changes or sudo are attempted. Tools inspect the
backend's visible host/container namespace, not inaccessible host resources.

Live readings do not establish past state. Explicit historical windows continue to use only the
recorded database; GPU history requires the new daemon and a working NVIDIA driver. Follow-ups to a live diagnostic stay live unless a
historical window is requested. Requests mixing past and present may need to be asked separately.
The model can propose new combinations only within reviewed command grammars; adding an executable
or an unknown option requires validation, tests and documentation.

One more check is not a command: the journald answer asks the operating system whether the account
running SysSage is `root` or in the `adm` / `systemd-journal` group (`os.getgroups()`).

## 4. Question types and how they are answered

DSPy classification and rules in `backend/app/services/intents.py` select evidence sources.
Historical and live tools remain in separate loops. The answering model receives the original
question together with evidence, rather than a generic preformatted live response.

| You ask | Answered by | Data used |
|---|---|---|
| "what are your capabilities", "what can you do", "help" | Python, no model | fixed description of what SysSage can answer and the data used for each |
| "for how many days are you running", "since when are you recording" | Python retrieval, model composition | `metrics_1m` first/last minute and count, latest `daemon_started` event |
| "what about the GPU", "temperature of GPU 1" | model live loop | validated NVIDIA query, model selects requested GPU/fields from actual evidence |
| "what about journald" | recorded collector evidence/model composition or live loop depending on scope | recorded journal/collector errors and group check, or permitted live journal query |
| "what services are running as daemon" | model live loop | validated `systemctl` probe |
| "highest cpu per day / per hour", "in a table" | Python computes buckets; explicit tables are rendered directly | recorded metrics/diagnostics; exact precomputed values and missing buckets |
| "highest disk and network usage" | Python renders peak throughput table | host-wide recorded disk read/write and network receive/transmit sample rates, peak minute and coverage |
| "any abnormal behaviour", "overall health", "what happened" | recorded evidence/model composition | time-window metrics, grouped events and extended diagnostics |
| "CPU usage now", "current SSH connections" | model live loop | permitted live diagnostic; SSH connection totals require identified endpoints and complete output, not merely a listening port |
| Anything with "why", "root cause", "explain", or other open questions | Language model with evidence | the evidence bundle below, plus the tools in section 5 |

Tables are used when requested and when they clarify multiple GPUs, CPU topology or comparisons.
Disk and network throughput peaks are in KiB/s, not kilobits/s. They sum monitored devices or
interfaces and are not individual-device peaks; virtual interface traffic can be counted more than
once. A format-only follow-up retains the previous historical window and topics.
Health reports use a qualified status and concise findings, separating observed service or system
events from monitoring limitations; collector errors are not counted as workload failures. A
service group's count can include multiple units. Its latest restart-counter change covers only
the two samples and is not the total number of restarts over the window; counters can reset.
Incomplete coverage or missing data cannot establish that the system is healthy. A top-process
RSS snapshot alone does not establish memory pressure, a leak or that process's full-window peak.
Supporting metrics/events are required before drawing those conclusions.

### Time window rules

* Recognized expressions such as "past 2 days", "last 10 days", "this week", "yesterday", and
  "between 1pm and 2pm" resolve a requested period, subject to current time and configured retention.
* A request crossing the retention boundary (for example "past 30 days" with the default 14-day
  event retention) is clamped, and the answer says so. Retention is an upper query bound, not a
  promise that every minute in that period was recorded.
* A request entirely older than the stored history returns "No data that old".
* No time given for historical/general troubleshooting: the last hour (the last 24 hours for
  overall / health questions). Current/detail diagnostics use a live snapshot instead.

## 5. Function calls the language model may make

For historical open questions, the model can call these tools; the backend validates every argument,
clamps the time range to the stored history, limits the rows and binds all values as SQL
parameters. A tool call is shown in the chat as "Looking up more data (name)…".

| Tool | What it reads |
|---|---|
| `get_events(start, end, topic?, severity_min?, unit?, limit?)` | `events` rows in a range, most severe first |
| `get_metrics(start, end, metrics[], resolution?)` | `metrics_1m` series (1m / 5m / 15m) and summary statistics |
| `get_context_snapshot(event_id)` | the process / pressure / log snapshot stored with one event |
| `search_logs(query, start?, end?, limit?)` | full-text search over event messages |
| `get_top_processes(ts)` | top CPU and memory processes for one minute |
| `get_diagnostics(start, end, category, entity?, metric?, group_by?, limit?)` | extended recorded samples/coverage, full-window numeric extremes, or day/hour buckets; fixed category/metric whitelists, <=50 returned records and character-budget truncation explicitly marked |

At most `[backend] max_tool_steps` (3) tool rounds happen per question. The evidence bundle the model
starts with is built from the same `events.db` queries as in section 2.

For live questions, tools are `get_live_system(probe, pid?, unit?, lines?)` and
`run_readonly_command(argv)` from section 3. Both count toward the same six-call budget.
Database tools and live tools are not mixed in the same model loop.

## 6. Language-model prompts

* Time and topic extraction for phrases the rules cannot parse uses a DSPy signature
  (`backend/app/llm/dspy_time.py`). Disable with `[llm] use_dspy = false`.
* The system prompt for open questions is `SYSTEM_PROMPT` in `backend/app/llm/prompts.py`.
* Live selection and explanation use `LIVE_SYSTEM_PROMPT` in
  `backend/app/services/live_diagnostics.py`.
