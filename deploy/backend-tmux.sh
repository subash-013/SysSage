#!/usr/bin/env bash
set -Eeuo pipefail
unset TMUX TMUX_TMPDIR
export LC_ALL=C

socket=syssage-managed
managed_session=""
trap 'printf "SysSage backend command failed at line %s; inspect /var/log/syssage/backend.log.\n" "$LINENO" >&2' ERR

wait_for_backend() {
  local host port response deadline=$((SECONDS + 150))
  host=$(/opt/syssage/venv/bin/python -m app.config_file get server.backend_host /etc/syssage/config.toml)
  port=$(/opt/syssage/venv/bin/python -m app.config_file get server.backend_port /etc/syssage/config.toml)
  case $host in
    0.0.0.0) host=127.0.0.1 ;;
    ::) host='[::1]' ;;
    *:*) host="[$host]" ;;
  esac
  while (( SECONDS < deadline )); do
    if ! tmux -L "$socket" has-session -t "$managed_session" 2>/dev/null; then
      echo "SysSage backend exited during startup; inspect /var/log/syssage/backend.log." >&2
      return 1
    fi
    if response=$(curl --noproxy '*' -fsS --max-time 6 "http://$host:$port/api/v1/health" 2>/dev/null) && \
        /opt/syssage/venv/bin/python -c \
          'import json, sys; sys.exit(json.loads(sys.argv[1]).get("events_db") != "ok")' "$response"; then
      echo "SysSage backend is ready on port $port."
      return 0
    fi
    sleep 1
  done
  echo "SysSage backend did not become ready; inspect /var/log/syssage/backend.log." >&2
  return 1
}

find_managed_session() {
  local sessions id marker
  if ! sessions=$(tmux -L "$socket" list-sessions -F '#{session_id} #{@syssage-managed}' 2>&1); then
    if [[ $sessions == "no server running on "* || \
          $sessions == "error connecting to "*" (No such file or directory)" ]]; then
      return 0
    fi
    echo "Cannot inspect the SysSage tmux server: $sessions" >&2
    return 1
  fi
  while read -r id marker; do
    if [[ $marker == v1 ]]; then
      if [[ -n $managed_session ]]; then
        echo "Multiple SysSage-managed tmux sessions exist; inspect them before continuing." >&2
        return 1
      fi
      managed_session=$id
    fi
  done <<< "$sessions"
}

check_backend_port() {
  /opt/syssage/venv/bin/python -c '
import socket
import sys
from app.config_file import load_config_file

settings = load_config_file("/etc/syssage/config.toml")["server"]
host, port = settings["backend_host"], settings["backend_port"]
try:
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    family, kind, protocol, _, address = addresses[0]
    with socket.socket(family, kind, protocol) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(address)
except OSError as exc:
    sys.exit(f"Cannot bind SysSage backend to {host}:{port}: {exc}. Check the address and port conflict.")
'
}

case ${1:-} in
  start)
    session=$(/opt/syssage/venv/bin/python -m app.config_file get \
      bootstrap.tmux_session_name /etc/syssage/config.toml)
    find_managed_session
    if [[ -n $managed_session ]]; then
      running_name=$(tmux -L "$socket" display-message -p -t "$managed_session" '#{session_name}')
      if [[ $running_name != "$session" ]]; then
        echo "SysSage backend is running in $running_name; restart SysSage to change its session name." >&2
        exit 1
      fi
      wait_for_backend
      exit 0
    fi
    if tmux -L "$socket" has-session -t "=$session" 2>/dev/null; then
      echo "The tmux session $session is not marked as managed by SysSage; refusing to change it." >&2
      exit 1
    fi
    check_backend_port
    tmux -f /dev/null -L "$socket" new-session -d -s "$session" /opt/syssage/bin/backend-tmux run
    session_id=$(tmux -L "$socket" display-message -p -t "=$session" '#{session_id}')
    tmux -L "$socket" set-option -t "$session_id" @syssage-managed v1
    managed_session=$session_id
    if ! wait_for_backend; then
      /opt/syssage/bin/backend-tmux stop
      exit 1
    fi
    ;;
  run)
    for (( attempt = 0; attempt < 120; attempt++ )); do
      if systemctl is-active --quiet syssage-daemon.service; then
        cd /opt/syssage/backend
        export SYSSAGE_CONFIG=/etc/syssage/config.toml
        exec /opt/syssage/venv/bin/python -m app serve
      fi
      sleep 1
    done
    echo "SysSage backend startup failed: daemon did not become active within 120 seconds." \
      | logger -t syssage-backend
    exit 1
    ;;
  stop)
    find_managed_session
    if [[ -n $managed_session ]]; then
      pane_pid=$(tmux -L "$socket" display-message -p -t "$managed_session" '#{pane_pid}')
      if [[ ! $pane_pid =~ ^[0-9]+$ ]] || (( pane_pid <= 1 )); then
        echo "Cannot identify the managed backend PID; refusing to stop it." >&2
        exit 1
      fi
      kill -TERM "$pane_pid"
      for (( attempt = 0; attempt < 30; attempt++ )); do
        if ! kill -0 "$pane_pid" 2>/dev/null; then
          break
        fi
        sleep 0.5
      done
      if kill -0 "$pane_pid" 2>/dev/null; then
        echo "SysSage backend PID $pane_pid did not stop; refusing further cleanup." >&2
        exit 1
      fi
      if tmux -L "$socket" has-session -t "$managed_session" 2>/dev/null; then
        tmux -L "$socket" kill-session -t "$managed_session"
      fi
      echo "SysSage backend stopped."
    else
      echo "SysSage backend is not running."
    fi
    ;;
  status)
    find_managed_session
    if [[ -n $managed_session ]]; then
      running_name=$(tmux -L "$socket" display-message -p -t "$managed_session" '#{session_name}')
      echo "SysSage backend tmux session $running_name is running."
    else
      echo "SysSage backend tmux session is not running." >&2
      exit 1
    fi
    ;;
  *)
    echo "Usage: $0 {start|stop|status}" >&2
    exit 2
    ;;
esac
