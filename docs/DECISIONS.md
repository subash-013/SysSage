# Design decisions

For technical reviewers and contributors: these are current design choices and their trade-offs,
not a log of one developer machine's packages, permissions, model installations, or test scores.

## One application configuration

Repository [config.toml](../config.toml) is the initial template. The installed
`/etc/syssage/config.toml` is retained and authoritative for managed startup/reinstallation.
Python packaging/tool configuration in [pyproject.toml](../backend/pyproject.toml) is separate
metadata, not a second application settings file.

Keeping installed settings authoritative is deliberate: later template edits must not silently
replace a running installation's configuration. Early bootstrap logging has safe defaults before
configuration can be parsed, and stop remains available even if installed settings are broken.

## SQLite between collector and backend

The daemon owns events schema upgrades and writes. The backend uses `mode=ro` plus `query_only`
for events and a separate writable chat database. WAL and deployment permissions allow concurrent
collection and queries. Extended diagnostics use schema version 2; no missing history is backfilled.

## Different supervision for daemon and backend

systemd supervises the dedicated daemon account. The backend intentionally runs as the installing
user in a dedicated tmux server, with one cron `@reboot` entry. Backend crashes after startup need
manual restart; there is no backend systemd unit or continuous cron restart loop.

New backend sessions require a successful bind preflight and events-database readiness; failed
new startups are stopped. Model unavailability is reported as degraded health rather than
preventing access to the UI and existing chats.

## Isolated production packaging

The privileged installer stages Python packaging inputs in a temporary directory, builds/installs
from there, then removes it on success or failure. It does not run a privileged package build in
the user-owned source tree. Normal development checks still use a user-owned editable environment.

## Evidence retrieval, not automatic repair

Historical queries use backend-defined parameterized SQL. Live questions have a separate tool loop
with reviewed executable/argument grammars, time/output limits, and no shell or sudo.
This is validation-based execution, not OS sandboxing. The collector's single constant
`systemctl --failed` fallback is separate from model-selected live commands.

The model interprets evidence but cannot prove a root cause simply by producing an answer.
Explicit historical tables and some notices bypass model composition to preserve computed values.
Missing coverage, permissions, optional hardware, and collection limits must remain visible.

## Bounded collection

Minute aggregation and limited extended per-entity samples trade detail for bounded work.
Threshold events are fixed rules, not learned anomaly detection. The bounded writer queue favors
dropping informational events, but under overload can also evict other records. Dropped-record and
write-failure counters are not a zero-loss guarantee.

## Persistent data and selective removal

Uninstall always removes the managed runtime/boot entries, but lets the user retain six categories
of data/artifacts, including installed settings and the backend-user record. Combined Yes and
`--yes` remove all six; individual mode asks separately. The repository configuration template
remains. The ownership marker remains only when settings or installed files remain, and accounts
remain for retained data/logs. Ollama, models, host journal, and shared system packages are outside
uninstall scope.

## Chat-oriented frontend

The UI supports session creation/history, rename/delete, streaming, Markdown tables, and citations.
It is not a dashboard, settings editor, or media generator. Retry sends another request; Stop
aborts client streaming, so a partial answer should not be assumed persisted.
