#!/usr/bin/env bash
# SysSage bootstrap. Manages the systemd daemon and tmux backend.
#
#   sudo ./start.sh [start]     install and start daemon and backend
#   sudo ./start.sh stop | restart
#   ./start.sh status | logs
#   sudo ./start.sh uninstall   remove services; choose which data/artifacts to remove
#   ./start.sh check            lint, test and build the backend, frontend and daemon
#   ./start.sh check-config     validate config.toml and exit
#
# Any failing step stops the script at once, logs the cause to the terminal and to
# <logging.directory>/start.log, and exits with a non-zero status.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${SYSSAGE_CONFIG:-$ROOT/config.toml}"
export SYSSAGE_CONFIG="$CONFIG_FILE"
VIRTUAL_ENV_DIR="$ROOT/backend/.venv"
DAEMON_BUILD_DIR="$ROOT/daemon/build"
CONFIG_TOOL="$ROOT/backend/app/config_file.py"

# ---------------------------------------------------------------------------------------------
# Logging: every line goes to the terminal and to a size-rotated file.
# ---------------------------------------------------------------------------------------------
LOG_DIRECTORY="$ROOT/logs"   # until config.toml is read
LOG_LEVEL_NAME="INFO"
LOG_MAX_BYTES=$((10 * 1024 * 1024))
LOG_BACKUP_FILES=5
CURRENT_STEP="startup"
declare -A LEVEL_RANK=([DEBUG]=0 [INFO]=1 [WARN]=2 [ERROR]=3 [FATAL]=4)

rotate_log_file() {
  local log_file=$1 current_size index
  current_size=$(stat -c %s "$log_file" 2>/dev/null || echo 0)
  if (( current_size < LOG_MAX_BYTES )); then
    return 0
  fi
  local stem=${log_file%.log}
  for (( index = LOG_BACKUP_FILES - 1; index >= 1; index-- )); do
    if [[ -f "$stem.$index.log" ]]; then
      mv -f "$stem.$index.log" "$stem.$((index + 1)).log"
    fi
  done
  mv -f "$log_file" "$stem.1.log"
}

emit_log() {  # emit_log LEVEL COMPONENT MESSAGE
  local level=$1 component=$2 message=$3 line owner log_file="$LOG_DIRECTORY/start.log"
  if (( LEVEL_RANK[$level] < LEVEL_RANK[$LOG_LEVEL_NAME] )); then
    return 0
  fi
  printf -v line '%(%Y-%m-%dT%H:%M:%S%z)T' -1
  line="${line:0:-2}:${line: -2} [$level] [$component] $message"
  if [[ $level == ERROR || $level == FATAL ]]; then
    printf '%s\n' "$line" >&2
  else
    printf '%s\n' "$line"
  fi
  if [[ -L $LOG_DIRECTORY || -L $log_file ]]; then
    printf 'Refusing to write startup logs through a symlink: %s\n' "$log_file" >&2
    exit 1
  fi
  if ! { mkdir -p "$LOG_DIRECTORY" && rotate_log_file "$log_file" \
         && printf '%s\n' "$line" >> "$log_file"; } 2>/dev/null; then
    printf '%s\n' "cannot write the log file $log_file; check [logging] directory" >&2
    exit 1
  fi
  if (( EUID == 0 )) && [[ $LOG_DIRECTORY == "$ROOT/logs" ]]; then
    # Keep sudo lifecycle logging writable by the project's normal user.
    if ! owner=$(stat -c '%u:%g' "$ROOT") \
      || ! chown -- "$owner" "$LOG_DIRECTORY" "$log_file"; then
      printf 'Cannot preserve project log ownership: %s\n' "$log_file" >&2
      exit 1
    fi
  fi
}

log_info()  { emit_log INFO  start.sh "$*"; }
log_warn()  { emit_log WARN  start.sh "$*"; }
log_error() { emit_log ERROR start.sh "$*"; }
fail()      { emit_log FATAL start.sh "$*"; exit 1; }

on_unexpected_error() {
  emit_log FATAL start.sh "step '$CURRENT_STEP' failed unexpectedly (exit $1, line $2: $3)"
}
trap 'on_unexpected_error $? $LINENO "$BASH_COMMAND"' ERR

step() {
  CURRENT_STEP=$1
  log_info "== $1"
}

stream_to_log() {  # stream_to_log COMPONENT: log each stdin line
  local line
  while IFS= read -r line; do
    emit_log INFO "$1" "$line"
  done
}

run_logged() {  # run_logged COMPONENT COMMAND...: run, log its output, stop on failure
  local component=$1
  local -a statuses
  shift
  log_info "running: $*"
  if "$@" 2>&1 | stream_to_log "$component"; then
    return 0
  else
    statuses=("${PIPESTATUS[@]}")
    fail "command or logging failed (command exit ${statuses[0]}, logging exit ${statuses[1]}): $*"
  fi
}

run_logged_in() {  # run_logged_in DIRECTORY COMPONENT COMMAND...
  local directory=$1
  shift
  (cd "$directory" && run_logged "$@") || exit 1
}

# ---------------------------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------------------------
ensure_python() {
  if python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    return 0
  fi
  install_system_packages "python3 (3.11 or newer)" python3 python3-venv
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
    || fail "Python 3.11 or newer is required to read config.toml"
}

load_configuration() {  # load_configuration [quiet]
  local output line variable value
  if [[ ${1:-} != quiet ]]; then
    step "Validating configuration $CONFIG_FILE"
  fi
  ensure_python
  if ! output=$(python3 "$CONFIG_TOOL" shell "$CONFIG_FILE" 2>&1); then
    fail "${output#CONFIG ERROR: }"
  fi
  while IFS= read -r line; do
    variable=${line%%=*}
    value=${line#*=}
    [[ $variable =~ ^CFG_[A-Z0-9_]+$ && $line == *=* ]] \
      || fail "invalid configuration assignment from $CONFIG_TOOL"
    printf -v "$variable" '%s' "$value"
  done <<< "$output"
  LOG_DIRECTORY=$CFG_LOGGING_DIRECTORY
  LOG_LEVEL_NAME=$CFG_LOGGING_LEVEL
  LOG_BACKUP_FILES=$CFG_LOGGING_MAX_BACKUP_FILES
  local size_pattern='^([0-9]+)[[:space:]]*([KkMmGg][Bb])$'
  [[ $CFG_LOGGING_MAX_FILE_SIZE =~ $size_pattern ]] || fail "invalid [logging] max_file_size"
  case "${BASH_REMATCH[2]^^}" in
    KB) LOG_MAX_BYTES=$(( 10#${BASH_REMATCH[1]} * 1024 )) ;;
    MB) LOG_MAX_BYTES=$(( 10#${BASH_REMATCH[1]} * 1024 * 1024 )) ;;
    GB) LOG_MAX_BYTES=$(( 10#${BASH_REMATCH[1]} * 1024 * 1024 * 1024 )) ;;
  esac
  if [[ ${1:-} != quiet ]]; then
    log_info "configuration is valid; environment=$CFG_APPLICATION_ENVIRONMENT, logs in $LOG_DIRECTORY"
  fi
}

# ---------------------------------------------------------------------------------------------
# Prerequisites and dependencies
# ---------------------------------------------------------------------------------------------
install_system_packages() {  # install_system_packages DESCRIPTION PACKAGE...
  local description=$1 elevate=()
  shift
  local command_hint="sudo apt-get install -y $*"
  if [[ ${CFG_BOOTSTRAP_INSTALL_SYSTEM_PACKAGES:-true} != true ]] || ! command -v apt-get >/dev/null; then
    fail "missing prerequisite: $description. Install it with: $command_hint"
  fi
  if (( EUID != 0 )); then
    sudo -n true 2>/dev/null \
      || fail "missing prerequisite: $description. Run as root or install it with: $command_hint"
    elevate=(sudo -n)
  fi
  log_info "installing missing prerequisite: $description"
  run_logged apt "${elevate[@]}" apt-get update
  run_logged apt "${elevate[@]}" apt-get install -y "$@"
}

have_libsystemd_headers() {  # the same locations daemon/CMakeLists.txt searches
  local build_owner build_home
  if pkg-config --exists libsystemd 2>/dev/null \
    || [[ -f ${SYSSAGE_SYSROOT:-/nonexistent}/usr/include/systemd/sd-journal.h ]] \
    || [[ -f $HOME/.local/syssage-sysroot/usr/include/systemd/sd-journal.h ]] \
    || [[ -f /usr/include/systemd/sd-journal.h ]]; then
    return 0
  fi
  build_owner=$(stat -c '%U' "$ROOT") || fail "cannot identify the project owner for dependency checks"
  build_home=$(getent passwd "$build_owner" | cut -d: -f6) \
    || fail "cannot find the home directory of project owner $build_owner"
  [[ -n $build_home && -f $build_home/.local/syssage-sysroot/usr/include/systemd/sd-journal.h ]]
}

ensure_prerequisites() {
  local -a packages=()
  local missing=""
  step "Checking system prerequisites"
  note_missing() { missing+="$1 "; shift; packages+=("$@"); }
  python3 -c 'import ensurepip, venv' 2>/dev/null || note_missing "python3-venv" python3-venv
  command -v node >/dev/null && command -v npm >/dev/null || note_missing "node/npm" nodejs npm
  command -v cmake >/dev/null || note_missing "cmake" cmake
  command -v g++ >/dev/null || note_missing "g++" build-essential
  command -v git >/dev/null || note_missing "git" git
  command -v curl >/dev/null || note_missing "curl" curl
  command -v pkg-config >/dev/null || note_missing "pkg-config" pkg-config
  command -v tmux >/dev/null || note_missing "tmux" tmux
  command -v setfacl >/dev/null || note_missing "setfacl" acl
  have_libsystemd_headers || note_missing "libsystemd headers" libsystemd-dev
  if [[ ! -f /usr/include/sqlite3.h ]] && ! pkg-config --exists sqlite3 2>/dev/null; then
    note_missing "sqlite3 headers" libsqlite3-dev
  fi
  if [[ -n $missing ]]; then
    install_system_packages "$missing" "${packages[@]}"
  fi
  if command -v node >/dev/null; then
    local node_major
    node_major=$(node -p 'process.versions.node.split(".")[0]')
    (( node_major >= 18 )) || fail "Node.js 18 or newer is required, found $(node --version)"
  fi
  log_info "all system prerequisites are present"
}

ensure_backend_environment() {  # ensure_backend_environment [dev]
  local extras="" stamp_name="runtime" wanted_hash recorded_hash=""
  if [[ ${1:-} == dev ]]; then
    extras="[dev]"
    stamp_name="dev"
  fi
  local stamp="$VIRTUAL_ENV_DIR/.syssage-dependencies-$stamp_name"
  step "Installing backend dependencies"
  if [[ ! -x $VIRTUAL_ENV_DIR/bin/python ]]; then
    run_logged venv python3 -m venv "$VIRTUAL_ENV_DIR"
  fi
  wanted_hash=$(sha256sum "$ROOT/backend/pyproject.toml" | cut -d' ' -f1)
  if [[ -f $stamp ]]; then
    recorded_hash=$(<"$stamp")
  fi
  if [[ $recorded_hash == "$wanted_hash" ]]; then
    log_info "backend dependencies are already installed"
    return 0
  fi
  run_logged pip "$VIRTUAL_ENV_DIR/bin/pip" install --disable-pip-version-check -e "$ROOT/backend$extras"
  printf '%s' "$wanted_hash" > "$stamp"
}

ensure_frontend_dependencies() {
  local modules="$ROOT/frontend/node_modules"
  step "Installing frontend dependencies"
  if [[ -f $modules/.package-lock.json && $modules/.package-lock.json -nt $ROOT/frontend/package-lock.json ]]; then
    log_info "frontend dependencies are already installed"
    return 0
  fi
  run_logged npm npm --prefix "$ROOT/frontend" ci
}

# ---------------------------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------------------------
run_checks() {
  step "Checking the backend"
  run_logged_in "$ROOT/backend" ruff "$VIRTUAL_ENV_DIR/bin/ruff" check app tests
  run_logged_in "$ROOT/backend" ruff "$VIRTUAL_ENV_DIR/bin/ruff" format --check app tests
  run_logged_in "$ROOT/backend" mypy "$VIRTUAL_ENV_DIR/bin/mypy" --strict app
  run_logged_in "$ROOT/backend" pytest "$VIRTUAL_ENV_DIR/bin/pytest" -q
  step "Checking the frontend"
  run_logged npm npm --prefix "$ROOT/frontend" run lint
  run_logged npm npm --prefix "$ROOT/frontend" run typecheck
  run_logged npm npm --prefix "$ROOT/frontend" test
  run_logged npm npm --prefix "$ROOT/frontend" run build
  step "Checking the daemon"
  run_logged cmake cmake -S "$ROOT/daemon" -B "$DAEMON_BUILD_DIR" \
    -DCMAKE_BUILD_TYPE=Release -DSYSSAGE_BUILD_TESTS=ON
  run_logged cmake cmake --build "$DAEMON_BUILD_DIR" -j "$(nproc)"
  run_logged ctest ctest --test-dir "$DAEMON_BUILD_DIR" --output-on-failure
  log_info "all checks passed"
}

# ---------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------
ask_stop_yes_no() {
  local answer
  while true; do
    printf '%s [y/N]: ' "$1" >&2
    if ! IFS= read -r answer; then
      printf 'Input ended; stop cancelled. No stop commands were issued.\n' >&2
      exit 1
    fi
    case ${answer,,} in
      y|yes) return 0 ;;
      n|no|"") return 1 ;;
      *) printf 'Enter yes or no.\n' >&2 ;;
    esac
  done
}

stop_selected_components() {
  local stop_backend=false stop_daemon=false
  if ask_stop_yes_no "Stop both backend and daemon?"; then
    stop_backend=true
    stop_daemon=true
  else
    if ask_stop_yes_no "Stop backend/website?"; then
      stop_backend=true
    fi
    if ask_stop_yes_no "Stop collector daemon?"; then
      stop_daemon=true
    fi
  fi
  if [[ $stop_backend == false && $stop_daemon == false ]]; then
    log_info "Nothing selected; no stop commands were issued."
    return 0
  fi
  step "Stopping selected SysSage components"
  if [[ $stop_backend == true ]]; then
    run_logged backend run_backend stop
  fi
  if [[ $stop_daemon == true ]]; then
    run_logged systemd systemctl stop syssage-daemon.service
  fi
}

FOREGROUND=false
COMMAND=${1:-start}
if [[ ${2:-} == --foreground ]]; then
  FOREGROUND=true
fi

if [[ -f /etc/syssage/.managed-by-syssage && -f /etc/syssage/config.toml && \
      -f /etc/syssage/backend-user && -x /opt/syssage/bin/backend-tmux && \
      -f /etc/systemd/system/syssage-daemon.service ]]; then
  backend_owner=$(</etc/syssage/backend-user)
  run_backend() {
    if (( EUID == 0 )); then
      runuser -u "$backend_owner" -- /opt/syssage/bin/backend-tmux "$1"
    elif [[ $(id -un) == "$backend_owner" ]]; then
      /opt/syssage/bin/backend-tmux "$1"
    else
      printf 'Backend runs as %s; run this command as that user or as root.\n' "$backend_owner" >&2
      return 1
    fi
  }
  case $COMMAND in
    start)
      [[ $FOREGROUND == false ]] || fail "--foreground is not supported for systemd services"
      CONFIG_FILE=/etc/syssage/config.toml
      load_configuration
      step "Starting SysSage"
      run_logged systemd systemctl start syssage-daemon.service
      run_logged backend run_backend start
      log_info "advertised URL: $CFG_SERVER_PUBLIC_URL"
      exit
      ;;
    stop)
      stop_selected_components
      exit
      ;;
    restart)
      CONFIG_FILE=/etc/syssage/config.toml
      load_configuration
      step "Restarting SysSage"
      run_logged backend run_backend stop
      run_logged systemd systemctl restart syssage-daemon.service
      run_logged backend run_backend start
      log_info "advertised URL: $CFG_SERVER_PUBLIC_URL"
      exit
      ;;
    status)
      status=0
      systemctl status --no-pager syssage-daemon.service || status=1
      run_backend status || status=1
      exit "$status"
      ;;
    logs)
      exec tail -n 50 -F /var/log/syssage/daemon.log /var/log/syssage/backend.log
      ;;
  esac
fi

case $COMMAND in
  start|install-systemd)
    if (( EUID != 0 )); then
      printf 'System-wide startup requires administrator privileges. Run: sudo ./start.sh\n' >&2
      exit 1
    fi
    [[ $FOREGROUND == false ]] || fail "--foreground is not supported for systemd services"
    if [[ -f /etc/syssage/.managed-by-syssage && -f /etc/syssage/config.toml ]]; then
      CONFIG_FILE=/etc/syssage/config.toml
      export SYSSAGE_CONFIG="$CONFIG_FILE"
    fi
    load_configuration
    ensure_prerequisites
    run_logged install bash "$ROOT/deploy/install.sh"
    ;;
  uninstall)
    exec bash "$ROOT/deploy/uninstall.sh" "${@:2}"
    ;;
  stop|restart|status|logs)
    printf 'SysSage system services are not installed. Run: sudo ./start.sh\n' >&2
    exit 1
    ;;
  check)
    load_configuration
    ensure_prerequisites
    ensure_backend_environment dev
    ensure_frontend_dependencies
    run_checks
    ;;
  check-config)
    load_configuration
    log_info "configuration OK"
    ;;
  *)
    printf 'usage: %s [start|stop|restart|status|logs|uninstall|check|check-config]\n' "$0" >&2
    exit 2
    ;;
esac
