#!/usr/bin/env bash
# Install only SysSage's own files and services. Existing configuration and databases are kept.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONFIG_TOOL="$ROOT/backend/app/config_file.py"
SYSTEM_CONFIG=/etc/syssage/config.toml
MARKER=/etc/syssage/.managed-by-syssage
SOURCE_CONFIG=${SYSSAGE_CONFIG:-"$ROOT/config.toml"}
config_tmp=""
cron_tmp=""
package_source=""
cleanup() {
  if [[ -n $config_tmp && -f $config_tmp ]]; then
    rm -f "$config_tmp"
  fi
  if [[ -n $cron_tmp && -f $cron_tmp ]]; then
    rm -f "$cron_tmp"
  fi
  if [[ $package_source == /tmp/syssage-package.* && -d $package_source && ! -L $package_source ]]; then
    rm -rf --one-file-system -- "$package_source"
  fi
}
trap cleanup EXIT
trap 'printf "SysSage installation failed at line %s; inspect the error above. Existing databases were not removed.\n" "$LINENO" >&2' ERR

if (( EUID != 0 )); then
  echo "Run as administrator: sudo ./start.sh" >&2
  exit 1
fi

for command in python3 cmake node npm curl systemctl systemd-tmpfiles runuser tmux setfacl logger; do
  if ! command -v "$command" >/dev/null; then
    echo "Missing prerequisite: $command. Install it before running this installer." >&2
    exit 1
  fi
done
systemctl show --property=Version >/dev/null
if ! systemctl is-active --quiet cron.service || ! systemctl is-enabled --quiet cron.service; then
  echo "cron.service must already be active and enabled for backend startup at boot." >&2
  exit 1
fi
python3 "$CONFIG_TOOL" validate "$SOURCE_CONFIG"
owner=${SUDO_USER:-$(stat -c '%U' "$ROOT")}
if [[ ! $owner =~ ^[a-z_][a-z0-9_.-]*[$]?$ || $owner == root ]] || ! id "$owner" >/dev/null 2>&1; then
  echo "Cannot select a non-root backend account; run with sudo from the intended user." >&2
  exit 1
fi

if [[ ! -f $MARKER ]]; then
  for path in /etc/syssage /opt/syssage /var/lib/syssage /var/log/syssage \
      /etc/systemd/system/syssage-daemon.service /etc/systemd/system/syssage-backend.service \
      /etc/tmpfiles.d/syssage.conf /etc/cron.d/syssage /usr/local/bin/syssage-daemon; do
    if [[ -e $path || -L $path ]]; then
      echo "Refusing to overwrite existing $path without an existing SysSage configuration." >&2
      exit 1
    fi
  done
  if getent group syssage >/dev/null || id syssage >/dev/null 2>&1 || id syssage-daemon >/dev/null 2>&1; then
    echo "SysSage user or group names already exist; inspect them before installation." >&2
    exit 1
  fi
else
  [[ ! -L $MARKER && $(stat -c '%u' "$MARKER") == 0 && $(<"$MARKER") == syssage-managed-v1 ]] || {
    echo "Invalid SysSage ownership marker; refusing to modify the deployment." >&2
    exit 1
  }
  if [[ -f $SYSTEM_CONFIG ]]; then
    python3 "$CONFIG_TOOL" validate "$SYSTEM_CONFIG"
  fi
fi

effective_config=$SOURCE_CONFIG
if [[ -f $SYSTEM_CONFIG ]]; then
  effective_config=$SYSTEM_CONFIG
fi
if [[ $(python3 "$CONFIG_TOOL" get server.frontend_mode "$effective_config") != built ]]; then
  echo "System-wide deployment requires [server] frontend_mode = \"built\"." >&2
  exit 1
fi
for key in events_db_path chat_db_path; do
  database_path=$(python3 "$CONFIG_TOOL" get "database.$key" "$effective_config")
  if [[ $database_path != "/var/lib/syssage/${key%_db_path}.db" ]]; then
    echo "[database] $key must be /var/lib/syssage/${key%_db_path}.db for the managed services." >&2
    exit 1
  fi
done
if [[ $(python3 "$CONFIG_TOOL" get database.auto_setup "$effective_config") != true ]]; then
  echo "System-wide deployment requires [database] auto_setup = true." >&2
  exit 1
fi
for path in /etc/syssage /etc/syssage/config.toml /etc/syssage/backend-user \
    /opt/syssage /opt/syssage/backend /opt/syssage/venv /opt/syssage/bin \
    /opt/syssage/frontend /opt/syssage/frontend/dist /opt/syssage/frontend/dist/assets \
    /var/lib/syssage /var/log/syssage; do
  if [[ -L $path ]]; then
    echo "Refusing to install through symbolic link $path." >&2
    exit 1
  fi
done

# Build in the repository as its owner rather than creating root-owned build artifacts.
build_owner=$(stat -c '%U' "$ROOT")
runuser -u "$build_owner" -- cmake -S "$ROOT/daemon" -B "$ROOT/daemon/build" -DCMAKE_BUILD_TYPE=Release
runuser -u "$build_owner" -- cmake --build "$ROOT/daemon/build" --target syssage-daemon -j "$(nproc)"
if [[ ! -f $ROOT/frontend/node_modules/.package-lock.json || \
      $ROOT/frontend/package-lock.json -nt $ROOT/frontend/node_modules/.package-lock.json ]]; then
  runuser -u "$build_owner" -- npm --prefix "$ROOT/frontend" ci
fi
runuser -u "$build_owner" -- npm --prefix "$ROOT/frontend" run build

install -d /etc/syssage
if [[ ! -f $MARKER ]]; then
  printf '%s\n' syssage-managed-v1 > "$MARKER"
  chmod 0644 "$MARKER"
fi
if [[ -f /etc/syssage/backend-user ]]; then
  installed_owner=$(</etc/syssage/backend-user)
  if [[ $owner != "$installed_owner" ]]; then
    echo "SysSage backend is configured for $installed_owner, not $owner." >&2
    exit 1
  fi
else
  printf '%s\n' "$owner" > /etc/syssage/backend-user
  chmod 0644 /etc/syssage/backend-user
fi
if [[ ! -f $SYSTEM_CONFIG ]]; then
  config_tmp=$(mktemp /etc/syssage/.config.XXXXXX)
  sed -E \
    -e 's|^directory = .*|directory = "/var/log/syssage"|' \
    -e 's|^frontend_dist_dir = .*|frontend_dist_dir = "/opt/syssage/frontend/dist"|' \
    "$SOURCE_CONFIG" > "$config_tmp"
  python3 "$CONFIG_TOOL" validate "$config_tmp"
  chmod 0644 "$config_tmp"
  mv "$config_tmp" "$SYSTEM_CONFIG"
fi
python3 "$CONFIG_TOOL" validate "$SYSTEM_CONFIG"

getent group syssage >/dev/null || groupadd --system syssage
id syssage-daemon >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin \
  -g syssage -G systemd-journal,adm syssage-daemon
install -m 0644 "$ROOT/deploy/tmpfiles.d/syssage.conf" /etc/tmpfiles.d/syssage.conf
systemd-tmpfiles --create /etc/tmpfiles.d/syssage.conf
for directory in /var/lib/syssage /var/log/syssage; do
  setfacl -m "u:$owner:rwx,d:u:$owner:rwx" "$directory"
done
for file in /var/lib/syssage/events.db /var/lib/syssage/events.db-wal \
    /var/lib/syssage/events.db-shm /var/lib/syssage/chat.db /var/lib/syssage/chat.db-wal \
    /var/lib/syssage/chat.db-shm /var/log/syssage/backend.log; do
  if [[ -f $file && ! -L $file ]]; then
    setfacl -m "u:$owner:rw" "$file"
  fi
done
install -d /opt/syssage /opt/syssage/backend /opt/syssage/frontend/dist /opt/syssage/bin

stop_legacy_process() {
  local name=$1 expected=$2 pid_file="$ROOT/run/$1.pid" pid command_line attempt
  [[ -f $pid_file ]] || return 0
  pid=$(<"$pid_file")
  [[ $pid =~ ^[0-9]+$ && -r /proc/$pid/cmdline ]] || return 0
  command_line=$(tr '\0' ' ' < "/proc/$pid/cmdline")
  [[ -n $command_line ]] || return 0
  if [[ $command_line != "$expected"* ]]; then
    echo "Refusing to stop PID $pid from $pid_file: it is not the expected SysSage process." >&2
    exit 1
  fi
  kill -TERM "$pid"
  for (( attempt = 0; attempt < 60; attempt++ )); do
    [[ -r /proc/$pid/cmdline ]] || break
    command_line=$(tr '\0' ' ' < "/proc/$pid/cmdline")
    [[ $command_line == "$expected"* ]] || break
    sleep 0.5
  done
  if [[ ${command_line:-} == "$expected"* && -r /proc/$pid/cmdline ]]; then
    echo "SysSage $name PID $pid did not stop; installation cannot continue." >&2
    exit 1
  fi
  rm -f "$pid_file"
}

if [[ -f $ROOT/run/frontend.pid ]]; then
  frontend_pid=$(<"$ROOT/run/frontend.pid")
  if [[ $frontend_pid =~ ^[0-9]+$ && -r /proc/$frontend_pid/cmdline ]]; then
    echo "Stop the old frontend process before installing the system services." >&2
    exit 1
  fi
fi
stop_legacy_process backend "$ROOT/backend/.venv/bin/python -m app serve"
stop_legacy_process daemon "$ROOT/daemon/build/syssage-daemon "

if systemctl is-active --quiet syssage-backend.service; then
  systemctl stop syssage-backend.service
fi
if systemctl is-enabled --quiet syssage-backend.service; then
  systemctl disable syssage-backend.service
fi
if systemctl is-active --quiet syssage-daemon.service; then
  systemctl stop syssage-daemon.service
fi
if [[ -x /opt/syssage/bin/backend-tmux ]]; then
  runuser -u "$owner" -- /opt/syssage/bin/backend-tmux stop
fi

install -m 0755 "$ROOT/daemon/build/syssage-daemon" /usr/local/bin/syssage-daemon
if [[ ! -x /opt/syssage/venv/bin/python ]]; then
  python3 -m venv /opt/syssage/venv
fi
# pip's build backend writes metadata beside its input; keep privileged writes out of the source tree.
package_source=$(mktemp -d /tmp/syssage-package.XXXXXX)
cp -a "$ROOT/backend/pyproject.toml" "$ROOT/backend/app" "$package_source/"
/opt/syssage/venv/bin/pip install --disable-pip-version-check "$package_source"
if [[ -d /opt/syssage/frontend/dist/assets ]]; then
  for asset in /opt/syssage/frontend/dist/assets/*; do
    if [[ -f $asset && ! -L $asset && ! -e $ROOT/frontend/dist/assets/${asset##*/} ]]; then
      rm -f "$asset"
    fi
  done
fi
cp -a "$ROOT/frontend/dist/." /opt/syssage/frontend/dist/
SYSSAGE_CONFIG="$SYSTEM_CONFIG" /opt/syssage/venv/bin/python -m app check-config
install -m 0755 "$ROOT/deploy/backend-tmux.sh" /opt/syssage/bin/backend-tmux
install -m 0644 "$ROOT/deploy/systemd/syssage-daemon.service" /etc/systemd/system/
rm -f /etc/systemd/system/syssage-backend.service
systemctl daemon-reload
systemctl enable --now syssage-daemon.service
systemctl is-active --quiet syssage-daemon.service
runuser -u "$owner" -- /opt/syssage/bin/backend-tmux start

port=$(python3 "$CONFIG_TOOL" get server.backend_port "$SYSTEM_CONFIG")
host=$(python3 "$CONFIG_TOOL" get server.backend_host "$SYSTEM_CONFIG")
if [[ $host == 0.0.0.0 ]]; then
  host=127.0.0.1
elif [[ $host == :: ]]; then
  host='[::1]'
elif [[ $host == *:* ]]; then
  host="[$host]"
fi
response=$(curl --noproxy '*' -fsS --max-time 6 "http://$host:$port/api/v1/health")
curl --noproxy '*' -fsS --max-time 5 "http://$host:$port/" >/dev/null
ollama_status=$(python3 -c 'import json, sys; print(json.loads(sys.argv[1])["ollama"])' "$response")
if [[ $ollama_status != ok ]]; then
  echo "WARNING: Ollama status is $ollama_status; chat answers require the configured model."
fi
cron_tmp=$(mktemp /etc/cron.d/.syssage.XXXXXX)
printf '@reboot %s /opt/syssage/bin/backend-tmux start 2>&1 | /usr/bin/logger -t syssage-backend-start\n' "$owner" > "$cron_tmp"
chmod 0644 "$cron_tmp"
mv "$cron_tmp" /etc/cron.d/syssage
echo "SysSage daemon is enabled; backend runs in $owner's tmux session and starts at boot via cron."
echo "Edit $SYSTEM_CONFIG and restart SysSage after changes."
public_url=$(python3 "$CONFIG_TOOL" get server.public_url "$SYSTEM_CONFIG")
echo "The backend serves the UI on port $port; advertised URL: $public_url. Existing databases are preserved."
