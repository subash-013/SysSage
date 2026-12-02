#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
MARKER=/etc/syssage/.managed-by-syssage
trap 'printf "SysSage uninstall failed at line %s; inspect the error above.\n" "$LINENO" >&2' ERR

CATEGORIES=(events chat logs dependencies builds configuration)
declare -A REMOVE=([events]=true [chat]=true [logs]=true [dependencies]=true [builds]=true [configuration]=true)
declare -A CATEGORY_LABELS=(
  [events]="collected events and metrics database"
  [chat]="chat history database"
  [logs]="application logs"
  [dependencies]="Python environments and Node packages"
  [builds]="generated builds and test caches"
  [configuration]="installed configuration/settings and backend-user record"
)

ask_yes_no() {
  local answer
  while true; do
    printf '%s [y/N]: ' "$1" >&2
    if ! IFS= read -r answer; then
      echo "Input ended; uninstall cancelled. Nothing has been removed." >&2
      exit 1
    fi
    case ${answer,,} in
      y|yes) return 0 ;;
      n|no|"") return 1 ;;
      *) echo "Enter yes or no." >&2 ;;
    esac
  done
}

select_cleanup() {
  local mode category remove_all=false
  [[ ${1:-} != --yes ]] || return 0
  while true; do
    printf 'Cleanup mode: combined or individual? [combined]: ' >&2
    if ! IFS= read -r mode; then
      echo "Input ended; uninstall cancelled. Nothing has been removed." >&2
      exit 1
    fi
    case ${mode,,} in
      c|combined|all|1|"") mode=combined; break ;;
      i|individual|2) mode=individual; break ;;
      *) echo "Enter combined or individual." >&2 ;;
    esac
  done
  if [[ $mode == combined ]]; then
    if ask_yes_no "Remove all six categories (databases, logs, dependencies, builds/caches, installed settings)?"; then
      remove_all=true
    fi
    for category in "${CATEGORIES[@]}"; do
      REMOVE[$category]=$remove_all
    done
  else
    for category in "${CATEGORIES[@]}"; do
      if ask_yes_no "Remove ${CATEGORY_LABELS[$category]}?"; then
        REMOVE[$category]=true
      else
        REMOVE[$category]=false
      fi
    done
  fi
}

show_cleanup_summary() {
  local category action
  echo "Uninstall summary:"
  echo "  REMOVE: SysSage services, boot entries, daemon binary, launchers and served UI."
  for category in "${CATEGORIES[@]}"; do
    action=KEEP
    [[ ${REMOVE[$category]} != true ]] || action=REMOVE
    printf '  %s: %s\n' "$action" "${CATEGORY_LABELS[$category]}"
  done
  echo "  KEEP: repository configuration template, source code and dependency manifests."
  echo "  KEEP: ownership marker only when settings or installed files remain."
  echo "  KEEP: Ollama, models, shared system packages and system journal."
  echo "Preserved files stay in their existing locations and are reused on reinstall."
}

cleanup_project_artifacts() {
  local parent directory mount_path mounts cache_listing
  local coverage="$ROOT/backend/.coverage"
  local -a directories=()
  if [[ ${REMOVE[dependencies]} == true ]]; then
    directories+=("$ROOT/backend/.venv" "$ROOT/backend/syssage_backend.egg-info"
      "$ROOT/frontend/node_modules" "$ROOT/run/.venv")
  fi
  if [[ ${REMOVE[builds]} == true ]]; then
    directories+=("$ROOT/backend/build" "$ROOT/backend/.mypy_cache"
      "$ROOT/backend/.pytest_cache" "$ROOT/backend/.ruff_cache" "$ROOT/daemon/build"
      "$ROOT/frontend/dist")
  fi
  if [[ ${REMOVE[logs]} == true ]]; then
    directories+=("$ROOT/logs")
  fi
  (( ${#directories[@]} > 0 )) || return 0
  mounts=$(findmnt -rn -o TARGET)
  for parent in "$ROOT/backend" "$ROOT/daemon" "$ROOT/frontend" "$ROOT/run" "$ROOT/scripts"; do
    if [[ -L $parent || ( -e $parent && ! -d $parent ) ]]; then
      echo "Refusing project cleanup through a symlink or non-directory: $parent" >&2
      return 1
    fi
  done
  if [[ ${REMOVE[builds]} == true ]]; then
    for parent in "$ROOT/backend" "$ROOT/scripts"; do
      [[ -d $parent ]] || continue
      cache_listing=$(find "$parent" -xdev -type d \( -name .venv -o -name build \) -prune \
        -o -type d -name __pycache__ -print) || return 1
      while IFS= read -r directory; do
        [[ -n $directory ]] || continue
        directories+=("$directory")
      done <<< "$cache_listing"
    done
  fi
  if [[ ${REMOVE[builds]} == true && ( -L $coverage || ( -e $coverage && ! -f $coverage ) ) ]]; then
    echo "Refusing to remove a symlink or non-file: $coverage" >&2
    return 1
  fi
  for directory in "${directories[@]}"; do
    if [[ $(realpath -m "$directory") != "$directory" || -L $directory || \
          ( -e $directory && ! -d $directory ) ]]; then
      echo "Refusing to remove a symlink or non-directory: $directory" >&2
      return 1
    fi
    while IFS= read -r mount_path; do
      if [[ ( ${REMOVE[builds]} == true && $mount_path == "$coverage" ) || $mount_path == "$directory" || \
            $mount_path == "$directory/"* ]]; then
        echo "Refusing project cleanup at mount point $mount_path." >&2
        return 1
      fi
    done <<< "$mounts"
  done
  [[ ${1:-} != check ]] || return 0
  if [[ ${REMOVE[builds]} == true ]]; then
    rm -f -- "$coverage"
  fi
  for directory in "${directories[@]}"; do
    if [[ -d $directory ]]; then
      rm -rf --one-file-system -- "$directory"
    fi
  done
}

if (( EUID != 0 )); then
  echo "Run as administrator: sudo ./start.sh uninstall" >&2
  exit 1
fi
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --yes ) ]]; then
  echo "Usage: sudo ./start.sh uninstall [--yes]" >&2
  exit 2
fi
if [[ ! -f $MARKER || -L $MARKER || $(stat -c '%u' "$MARKER") != 0 || \
      $(<"$MARKER") != syssage-managed-v1 ]]; then
  echo "No verified SysSage-managed installation found; nothing was removed." >&2
  exit 1
fi
systemctl show --property=Version >/dev/null
mounts=$(findmnt -rn -o TARGET)

for directory in /etc/syssage /opt/syssage /var/lib/syssage /var/log/syssage; do
  if [[ -L $directory ]] || { [[ -e $directory ]] && mountpoint -q "$directory"; }; then
    echo "Refusing to remove a symlink or mount point: $directory" >&2
    exit 1
  fi
  if [[ -e $directory && ! -d $directory ]]; then
    echo "Expected a SysSage directory but found another file: $directory" >&2
    exit 1
  fi
  while IFS= read -r mount_path; do
    if [[ $mount_path == "$directory/"* ]]; then
      echo "Refusing to remove $directory because it contains mount point $mount_path." >&2
      exit 1
    fi
  done <<< "$mounts"
done
for file in /usr/local/bin/syssage-daemon /etc/tmpfiles.d/syssage.conf \
    /etc/systemd/system/syssage-daemon.service /etc/systemd/system/syssage-backend.service \
    /etc/cron.d/syssage /etc/syssage/config.toml /etc/syssage/backend-user /opt/syssage/bin/backend-tmux; do
  if [[ -L $file ]]; then
    echo "Refusing to remove a symlink: $file" >&2
    exit 1
  fi
done
for directory in /opt/syssage/backend /opt/syssage/bin /opt/syssage/frontend /opt/syssage/venv; do
  if [[ -L $directory || ( -e $directory && ! -d $directory ) ]]; then
    echo "Expected a SysSage directory, not a symlink or another file: $directory" >&2
    exit 1
  fi
done
for database in /var/lib/syssage/events.db /var/lib/syssage/chat.db; do
  for file in "$database" "$database-wal" "$database-shm" "$database-journal"; do
    if [[ -L $file || ( -e $file && ! -f $file ) ]]; then
      echo "Expected a database file, not a symlink or another file: $file" >&2
      exit 1
    fi
  done
done
backend_owner=""
if [[ -f /etc/syssage/backend-user ]]; then
  backend_owner=$(</etc/syssage/backend-user)
  if [[ ! $backend_owner =~ ^[a-z_][a-z0-9_.-]*[$]?$ || $backend_owner == root ]] || \
      ! id "$backend_owner" >/dev/null 2>&1; then
    echo "The configured backend account is invalid; refusing uninstall." >&2
    exit 1
  fi
elif [[ -e /etc/cron.d/syssage ]]; then
  echo "The backend account record is missing; refusing uninstall." >&2
  exit 1
fi
if [[ -n $backend_owner && ! -x /opt/syssage/bin/backend-tmux ]] && \
    runuser -u "$backend_owner" -- tmux -L syssage-managed list-sessions >/dev/null 2>&1; then
  echo "The backend launcher is missing while its tmux server has sessions; refusing uninstall." >&2
  exit 1
fi

if group_record=$(getent group syssage); then
  IFS=: read -r _ _ group_id group_members <<< "$group_record"
  other_users=$(getent passwd | awk -F: -v group_id="$group_id" \
    '$4 == group_id && $1 != "syssage" && $1 != "syssage-daemon" {print $1}')
  if [[ -n $group_members || -n $other_users ]]; then
    echo "The syssage group is used by other accounts; resolve this before uninstalling." >&2
    exit 1
  fi
fi

if [[ ${1:-} != --yes ]]; then
  if [[ ! -t 0 ]]; then
    echo "Cleanup choices require a terminal; --yes removes all six categories without prompting." >&2
    exit 1
  fi
fi
select_cleanup "${1:-}"
show_cleanup_summary
cleanup_project_artifacts check
if [[ ${1:-} != --yes ]] && ! ask_yes_no "Continue uninstalling SysSage services with these choices?"; then
  echo "Uninstall cancelled. Nothing has been removed."
  exit 1
fi
rm -f /etc/cron.d/syssage
if [[ -n $backend_owner && -x /opt/syssage/bin/backend-tmux ]]; then
  runuser -u "$backend_owner" -- /opt/syssage/bin/backend-tmux stop
fi
for unit in syssage-backend.service syssage-daemon.service; do
  if systemctl is-active --quiet "$unit"; then
    systemctl stop "$unit"
  fi
  if systemctl is-enabled --quiet "$unit"; then
    systemctl disable "$unit"
  fi
done

rm -f /etc/systemd/system/syssage-daemon.service /etc/systemd/system/syssage-backend.service \
  /etc/tmpfiles.d/syssage.conf /usr/local/bin/syssage-daemon
systemctl daemon-reload
for directory in /opt/syssage/backend /opt/syssage/bin /opt/syssage/frontend; do
  if [[ -d $directory ]]; then
    rm -rf --one-file-system -- "$directory"
  fi
done
if [[ ${REMOVE[dependencies]} == true && -d /opt/syssage/venv ]]; then
  rm -rf --one-file-system -- /opt/syssage/venv
fi
if [[ -d /opt/syssage ]]; then
  rmdir --ignore-fail-on-non-empty /opt/syssage
fi
if [[ ${REMOVE[events]} == true && ${REMOVE[chat]} == true ]]; then
  if [[ -d /var/lib/syssage ]]; then
    rm -rf --one-file-system -- /var/lib/syssage
  fi
else
  for category in events chat; do
    if [[ ${REMOVE[$category]} == true ]]; then
      database="/var/lib/syssage/$category.db"
      rm -f -- "$database" "$database-wal" "$database-shm" "$database-journal"
    fi
  done
fi
if [[ ${REMOVE[logs]} == true && -d /var/log/syssage ]]; then
  rm -rf --one-file-system -- /var/log/syssage
fi
if [[ ${REMOVE[events]} == true && ${REMOVE[chat]} == true && ${REMOVE[logs]} == true ]]; then
  for account in syssage-daemon syssage; do
    if id "$account" >/dev/null 2>&1; then
      userdel "$account"
    fi
  done
  if getent group syssage >/dev/null; then
    groupdel syssage
  fi
else
  echo "Keeping dedicated SysSage accounts/group to preserve database and log ownership."
fi
cleanup_project_artifacts
if [[ ${REMOVE[configuration]} == true ]]; then
  rm -f -- /etc/syssage/config.toml /etc/syssage/backend-user
  if [[ ! -e /opt/syssage && ! -e /var/lib/syssage && ! -e /var/log/syssage ]]; then
    rm -f -- "$MARKER"
    rmdir --ignore-fail-on-non-empty /etc/syssage
  else
    echo "Keeping the SysSage ownership marker for retained installed files and safe reinstall."
  fi
  echo "Installed configuration/settings and backend-user record removed."
else
  echo "Installed configuration/settings and backend-user record preserved."
fi
echo "SysSage services, launchers, daemon binary and served UI removed."
