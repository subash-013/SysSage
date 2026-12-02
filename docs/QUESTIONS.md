# How SysSage answers questions

For users exploring what to ask and how to interpret answers. For data sources, approved commands
and tool contracts see [DATA_SOURCES.md](DATA_SOURCES.md); for the current implementation/operations
reference see [SPEC.md](SPEC.md).

## Example investigation: interrupted movie access

The project's motivation was interrupted movie playback and lost access to shared files on a
server. The author's investigation involved `smbd`, Samba's SMB file-sharing daemon. The collector
ran on that server; its preserved SQLite database was transferred to a GPU-equipped Linux
analysis machine to run Ollama. The [incident recording](../demos/movie-unreachable-incident.mp4)
analyzes that imported history. The findings below describe this incident, not expected answers
on another machine or a benchmark of model accuracy.

Ask these in one conversation so that follow-ups retain the historical incident context:

| Step | Question | Evidence discussed in the recording |
|---|---|---|
| 1 | "My movie playback from the server stopped last night and I couldn't reconnect until I rebooted. What went wrong?" | Memory pressure and a kernel OOM-kill event identify `smbd` as the affected file-sharing process. |
| 2 | "Did any service fail last night?" | `smbd.service` failed at 22:43 in the incident window, associated with the OOM kill. |
| 3 | "What is smbd and what does it do on this server?" | Samba provides SMB file sharing; losing that service explains unavailable shared files and interrupted playback. |
| 4 | "Which process was using the most memory last night, and how did its usage change over time?" | Recorded process snapshots show `smbd` reaching approximately 6.3 GB in this incident. |
| 5 | "How did memory usage change in the hours before 10:43 PM last night?" | Memory usage rises to approximately 98.6% and swap fills before the kill. |
| 6 | "Did the network or disk have any problems last night around the time the playback stopped?" | No corresponding network/disk fault appears in the recorded evidence; this is not exhaustive proof that those subsystems were fault-free. |
| 7 | "Why was SSH still working last night after the file sharing stopped?" | The failure affected `smbd`; SSH is a separate service, so loss of SMB access does not imply a whole-host crash. |

The demonstrated chain is **memory exhaustion -> OOM kill of `smbd` -> lost SMB file sharing**.
The recording does not by itself establish why memory grew, prove a memory leak, or show that
the entire host stopped. A top-process snapshot alone cannot establish causation; interpret it
alongside the memory/swap timeline and kernel/service events.

"Last night" is relative to the configured timezone and the date of the stored data. For an older
incident, use its actual date/time window. Follow-ups such as "What is smbd?" can retain the
previous historical scope; an explicit "Is smbd running now?" requests a live check instead.
Model wording can vary, and real answers depend on actual recording coverage and available tools.
When analyzing a transferred database, historical answers concern the original server.
Live commands run on the analysis machine and cannot establish the original server's current
state. This is offline historical analysis, not remote live monitoring.

## Time windows

A recognized question such as "past 10 days" resolves that requested period, subject to current
time and configured retention. Default event/extended history retention is 14 days
(`[retention_days] events`), while minute metrics are retained for 30 days; backend historical
windows are bounded by event retention. A longer request crossing that boundary is clamped and
the answer says so. This does not imply continuous recording throughout the retained window.
The built-in rules also resolve
explicit clock ranges ("between 10:40 PM and 10:50 PM last night", "from 12am to 6am today"),
open-ended "since 9am" / "after 10pm", "half an hour ago", "overnight", "last weekend" and day
parts such as "yesterday evening". A time in the future ("tomorrow", "next week") has no data: the
answer uses a recent window and says so. Phrases the built-in rules cannot parse are resolved by a
DSPy signature (`backend/app/llm/dspy_time.py`); set `[llm] use_dspy = false` to fall back to the
plain JSON prompt.

## Historical questions

Open-ended data answers are composed by the local model from the question and retrieved evidence,
including recording coverage and precomputed summaries. Explicit historical daily/hourly tables
and disk/network peak overviews can be rendered directly from Python-computed values rather than
rewritten by the model. Health reports and other composed answers must preserve values, missing
data, and limits. Capabilities, explicit refusals, and unavailable-data notices also have
deterministic paths. No data-source footer is requested.

Extended historical diagnostics are collected by the daemon every 60 seconds
(`[intervals_s] diagnostics`): CPU mode breakdown, paging/swap, per-device latency/IOPS/queues,
per-filesystem bytes/inodes, per-interface/TCP counters, selected process I/O/FDs, cgroup-v2
limits/throttling/OOM events, loaded service state/restarts/exits, supported temperatures/EDAC
memory errors and NVIDIA GPU telemetry. They use read-only kernel/API calls, not arbitrary
commands. The daemon applies an additive schema-v2 migration automatically; existing data is
preserved but missing historical detail cannot be backfilled. New samples follow event retention.
Permission, driver and support failures and collection limits are stored explicitly.

Historical reports and the `get_diagnostics` model tool use this evidence, including entity/time
identity and full-window peaks. Specific daily/hourly diagnostic tables preserve missing periods
rather than substituting other metrics. Basic inode/FD/thermal/OOM/EDAC threshold events and
observed service transitions are recorded; this is not exhaustive change auditing or learned
anomaly detection. See the
[collection bounds and deployment caveats](DATA_SOURCES.md#extended-historical-diagnostics-schema-version-2).

## Current-state questions

Questions such as "show details for PID 123", "which ports are listening?" and "status of
nginx.service" use a local-model tool loop: select an approved diagnostic or propose a validated
command, execute it without a shell, return the command, output or error to the model, then
retrieve more evidence or answer the original question. The catalog covers OS and hardware,
uptime, CPU sampling, memory and swap, pressure, processes, storage, network and services/logs.

* Mutation requests are refused. Unsupported tools, missing utilities, permissions and execution
  failures are explained in plain language rather than exposing raw command errors.
* When no live retrieval succeeds, a no-tool model turn explains why the check could not complete
  without claiming the monitored system stopped; an unavailable model uses the same honest
  limitation text.
* Graph, chart, image, audio and video generation and unrelated requests are rejected as outside
  scope. Diagnostic text and Markdown tables remain supported.
* Hardware evidence distinguishes physical cores from logical CPUs, and PCI GPU presence from
  driver-dependent telemetry. Compact tables are used for multi-finding reports and comparisons;
  collector coverage limits and large process snapshots are not labelled system faults.
* Live tools do not require the monitoring database and are never offered to the
  historical-analysis tool loop. A live answer requires an actual successful retrieval.
* With `[llm] use_dspy = true`, DSPy classifies current, historical and change requests before
  diagnostic planning; with it disabled, the built-in routing rules are used. Prompting and
  classification never authorise execution: the backend argument grammars do. Generated queries
  support established sockets, read-only `ip`/`ps` variants and GPU field/index selection.
* SSH remote-login questions can use `w --ip-addr` to retrieve visible login records and source
  addresses; these may be incomplete or stale and are not an exhaustive list of SSH TCP
  connections.

This is validation-based execution, not OS sandboxing or an arbitrary-command safety oracle. The
model cannot authorise a new executable or unknown option by labelling it read-only.

## Operational notes

* Back up the databases before deploying a daemon with a newer schema.
* Journal access and GPU driver problems need administrator action; chat diagnostics never change
  permissions, groups or drivers.
* Default-interval CPU overhead and 14-day storage/query performance with the extended diagnostics
  still need deployment benchmarking.
* `./start.sh check-config` validates application settings and TOML structure; the daemon checks
  its own tuning when loading the file. `./start.sh check` runs development checks/builds.
  Neither is a running-service health check. See [operations and log troubleshooting](SPEC.md).
