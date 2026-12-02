# Validation and deployment evaluation

For contributors, maintainers, and technical reviewers. Ordinary usage starts with the
[README](../README.md); this document separates recorded engineering evidence from deployment
acceptance that still needs to be performed.

Automated tests, a working installation, and fault-injection experiments establish different
things. This document does not certify fresh-machine installation, reboot behavior, every model,
or every hardware/permission combination from unit-test success.

## Automated validation

From the project directory, as its normal development user:

```bash
./start.sh check-config
./start.sh check
```

`check-config` validates the selected TOML file and logs the result; it is not a service health
check. `check` prepares development dependencies and runs backend lint/format/types/tests,
frontend lint/types/tests/production build, and daemon configure/build/tests. It does not start
the installed application, exercise a reboot, or run the fault scripts.

The [CI workflow](../.github/workflows/ci.yml) additionally checks shell syntax and C++ formatting,
and runs daemon sanitizer tests. Backend pytest enforces coverage in both workflows. These are
configured checks, not a claim that a particular hosted CI run has succeeded.

## Tooling compatibility

The recorded local environment used Python **3.12.3** and Node.js **20.19.1**. The backend declares
Python 3.11 or newer. The bootstrap currently checks only Node.js 18 or newer, which is weaker
than the requirements of some locked frontend development dependencies. For example, the locked
`jsdom` package requires Node.js `^20.19.0 || ^22.13.0 || >=24.0.0`.

Use Node.js 20.19.x, or another version satisfying the engines in
[package-lock.json](../frontend/package-lock.json), for the current frontend toolchain.
Passing bootstrap's version gate, or installing a distribution's default Node package, does
not by itself establish compatibility with every development check.

## Recorded local validation (16 November 2026)

The following results were recorded during the local redesign audit on **16 November 2026**.
They describe the source snapshot and environment exercised then, not a permanently current
test count, a hosted CI result, a benchmark of model accuracy, or a production certification.
Re-run the checks after source/dependency changes. Build/environment paths below stand for
isolated local validation directories, not installed production paths.

| Command/check | Purpose | Exit | Observed result |
|---|---|---|---|
| `./start.sh check-config` | Validate repository application configuration | 0 | Valid settings; no services started |
| `./start.sh check` | Exercise the actual development entry point, including dependency preparation | 0 | Backend 752 tests, 93.71% coverage; frontend 83 tests and production build; daemon 165 tests; configured lint/format/types passed |
| `clang-format --dry-run --Werror` over daemon headers/sources/tests | Enforce the existing C++ style | 0 after formatting | The initial run failed in 12 files; existing formatter applied without intentional behavior changes |
| `bash -n` for the entry point and deployment scripts | Shell syntax | 0 | All checked scripts parsed |
| `npm run format:check` | Frontend formatting | 0 | Existing formatting checks passed |
| CMake with `-DSYSSAGE_SANITIZE=ON`, build, then `ctest --output-on-failure` | Address/undefined-behavior sanitizer validation | 0 | All 165 daemon tests passed |
| Focused configuration/launcher/packaging/uninstall pytest selection | Failure boundaries and lifecycle regressions | 0 | 90 tests passed, including occupied port, failed-start cleanup, temporary-package cleanup, and configuration removal |
| `pip wheel --no-deps --wheel-dir <temporary-output> <staged-package>` | Exercise the actual production packaging inputs without privileged installation | 0 | Built wheel contains application/migrations; repository metadata unchanged; temporary files cleaned |
| Isolated real-process HTTP/logging smoke harness | Actual collector, backend, assets, databases, and failures | 0 | Workflows listed below passed; Ollama protocol test double clearly used |
| Initial `npm run lint`, then `npm ci --no-fund --no-audit` | Restore absent local frontend dependencies after the missing-dependency failure | 2, then 0 | Initial lint used an incompatible system ESLint; all subsequent local frontend checks passed |
| `npm audit --omit=dev --json` | Production dependency advisory check | 1 | Two moderate affected package entries: `react-router` and `react-router-dom`; offered fix requires a major-version upgrade |
| `./start.sh` without sudo on an uninstalled host | Check privilege failure boundary | 1 (expected) | Actionable administrator-privilege error; not a successful installation test |

Real-process smoke verification used temporary writable database/log/config paths and loopback
ports, never installed services or production databases. It exercised:

- Events/chat schema creation twice without destructive changes.
- Missing/invalid configuration returning nonzero.
- Actual collector sampling, persisted minute metrics, SIGTERM queue draining, and notification
  order `collecting` -> `stopping` -> `stopped`.
- Actual Uvicorn HTTP health, built UI/assets, SPA deep links, and unknown API 404.
- An actual approved `free --bytes --wide` subprocess whose parsed evidence reached the local
  Ollama-protocol test double, followed by terminal SSE success.
- A computed historical CPU table using the real collector's recorded data without model invention.
- Chat creation/history/rename, persistence across graceful backend restart, delete, and missing
  session 404.
- Model failure producing degraded health and an SSE error, not a successful fabricated answer.
- Missing history producing degraded health without recreating the daemon-owned database.
- Backend/daemon rotated files with two configured backups. The actual bootstrap logging functions
  were also exercised against temporary logs for timestamp/level/component output, rotation, and
  nonzero propagation of a deliberately failing child command.

No system-wide install/uninstall, real reboot, disruptive fault test, real-model answer quality,
or hardware-specific telemetry was certified. The recorded production dependency audit reported
two moderate affected package entries; its suggested major React Router upgrade was not applied.
Python dependencies retain lower-bound constraints rather than a fully locked environment.
Managed installed configuration remains authoritative rather than being overwritten from the
repository template on every start. Startup intentionally permits
unavailable models in a visible degraded state; it does not certify model readiness.
Validation-created repository environments, dependencies, build output, metadata, and test caches
were removed afterward; existing source, configuration, and logs were preserved. Setup/check
commands recreate the generated artifacts they need.

The [movie-access walkthrough](QUESTIONS.md#example-investigation-interrupted-movie-access)
uses the affected server's preserved collector database, transferred to the GPU-equipped Linux
machine for Ollama analysis. Its incident findings are separate from the runtime smoke test
above and do not constitute a measured root-cause-detection accuracy score. The temporary smoke
harness used an Ollama-protocol test double; the maintained automated regression tests are in
the component test directories.

## Installed-system acceptance

Use the [setup/lifecycle instructions](../README.md#getting-started) on an authorized test host.
Check daemon status, tmux backend status, UI access, and health JSON separately.
Also compare `last_metric_ts` with `server_time`; health `ok` alone does not prove fresh collection.

Before calling a deployment verified, exercise:

- Fresh installation with the intended user, journal access, Ollama model, and supported hardware.
- Live and historical chat, event citations, tables, session reload/rename/delete, and Stop.
- Backend/daemon restart with persisted databases; clean shutdown and a visible recording gap.
- Reboot startup and manual backend-crash recovery.
- Selective uninstall/reinstall for all six categories, including installed settings: check that
  combined Yes and `--yes` remove installed configuration/backend-user, while individual choices
  preserve only selected categories. Verify that the repository template remains, that a full
  installed cleanup removes the ownership marker, and that retained installed files keep the
  marker for safe reinstall. With settings removed, reinstall must use the repository template.

Isolated lifecycle and mocked-privilege ownership tests do not alter a real installation.
They do not certify privileged install/uninstall, ownership repair on a root-owned installation,
reboot, or disruptive fault experiments. Those require separate acceptance on an authorized host;
this document does not record a certified fresh-install/reboot/fault-injection result.

## Fault scripts: isolated disposable hosts only

Do not run these on a shared or production machine. They deliberately consume resources or create
failing units; their comments describe intended observations, not guaranteed outcomes.

| Script | Actual behavior and caveats |
|---|---|
| [cpu_hog.sh](../scripts/fault/cpu_hog.sh) | Saturates CPUs for the requested duration (default 120 seconds), using stress-ng or Python workers. A trigger also needs its configured sustained threshold. |
| [mem_hog.sh](../scripts/fault/mem_hog.sh) | Allocates memory in a user scope limited to 300M. A scope OOM need not produce host-wide low-memory pressure; journal access is needed for recorded OOM evidence. |
| [disk_fill.sh](../scripts/fault/disk_fill.sh) | Creates/mounts a 200M ext4 image and writes 185M, then waits 90 seconds and attempts cleanup. Requires root/mount tools; actual usage and collection determine a space trigger. |
| [kill_service.sh](../scripts/fault/kill_service.sh) | Crashes a temporary **user** unit, then resets its failed state. System-bus failed-unit polling does not cover that user manager; observation depends on visible journal events. |

Measure overhead, database growth, query latency, and missing-record counters at the configured
intervals with extended diagnostics enabled. Old measurements from a smaller collector are not a
current performance guarantee. Record the model, configuration, workload, evidence, and limitations
when reporting an evaluation result.
