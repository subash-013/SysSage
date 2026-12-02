from __future__ import annotations

import os
import pty
import subprocess
from pathlib import Path

import pytest

UNINSTALL_SCRIPT = Path(__file__).resolve().parents[3] / "deploy/uninstall.sh"


@pytest.fixture
def uninstall_project(tmp_path: Path) -> tuple[Path, Path, dict[str, list[Path]]]:
    project = tmp_path / "project"
    system = tmp_path / "system"
    generated = {
        "events": [
            system / f"var/lib/syssage/events.db{suffix}"
            for suffix in ("", "-wal", "-shm", "-journal")
        ],
        "chat": [
            system / f"var/lib/syssage/chat.db{suffix}"
            for suffix in ("", "-wal", "-shm", "-journal")
        ],
        "logs": [system / "var/log/syssage/backend.log", project / "logs/start.log"],
        "dependencies": [
            project / "backend/.venv/bin/python",
            project / "backend/syssage_backend.egg-info/PKG-INFO",
            project / "frontend/node_modules/package/index.js",
            project / "run/.venv/bin/python",
            system / "opt/syssage/venv/bin/python",
        ],
        "builds": [
            project / "daemon/build/syssage-daemon",
            project / "frontend/dist/index.html",
            project / "backend/build/package.py",
            project / "backend/.pytest_cache/cache",
            project / "backend/.mypy_cache/cache",
            project / "backend/.ruff_cache/cache",
            project / "backend/app/__pycache__/main.pyc",
            project / "scripts/__pycache__/script.pyc",
            project / "backend/.coverage",
        ],
    }
    for paths in generated.values():
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("generated")
    preserved = [
        project / "config.toml",
        project / "backend/app/main.py",
        project / "frontend/package-lock.json",
        system / "etc/syssage/config.toml",
    ]
    for path in preserved:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("configuration or source")
    for relative in (
        "etc/systemd/system/syssage-daemon.service",
        "etc/tmpfiles.d/syssage.conf",
        "etc/cron.d/syssage",
        "usr/local/bin/syssage-daemon",
        "opt/syssage/bin/backend-tmux",
        "opt/syssage/backend/application.py",
        "opt/syssage/frontend/dist/index.html",
    ):
        path = system / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("installed")
    (system / "opt/syssage/bin/backend-tmux").chmod(0o755)
    (system / "etc/syssage/.managed-by-syssage").write_text("syssage-managed-v1\n")
    (system / "etc/syssage/backend-user").write_text("test-user\n")

    script = UNINSTALL_SCRIPT.read_text()
    root_guard = (
        "if (( EUID != 0 )); then\n"
        '  echo "Run as administrator: sudo ./start.sh uninstall" >&2\n'
        "  exit 1\nfi\n"
    )
    assert root_guard in script
    script = script.replace(root_guard, "", 1)
    script = script.replace(
        "$(stat -c '%u' \"$MARKER\") != 0",
        f"$(stat -c '%u' \"$MARKER\") != {os.geteuid()}",
    )
    for prefix in ("/etc/", "/opt/", "/var/lib/", "/var/log/", "/usr/local/"):
        script = script.replace(prefix, str(system / prefix.lstrip("/")) + "/")
    mocks = """
systemctl() { printf 'systemctl %s\\n' "$*" >> "$OPERATIONS"; }
runuser() { printf 'runuser %s\\n' "$*" >> "$OPERATIONS"; }
userdel() { printf 'userdel %s\\n' "$*" >> "$OPERATIONS"; }
groupdel() { printf 'groupdel %s\\n' "$*" >> "$OPERATIONS"; }
id() { return 0; }
getent() {
  case $1 in
    group) printf 'syssage:x:4242:\\n' ;;
    passwd) printf 'syssage-daemon:x:4241:4242::/nonexistent:/bin/false\\n' ;;
    *) return 1 ;;
  esac
}
findmnt() { printf '/\\n'; }
mountpoint() { return 1; }
"""
    script = script.replace("set -Eeuo pipefail\n", "set -Eeuo pipefail\n" + mocks, 1)
    deploy = project / "deploy"
    deploy.mkdir()
    (deploy / "uninstall.sh").write_text(script)
    return project, system, generated


def invoke_uninstall(
    project: Path, answers: str | None, *arguments: str
) -> subprocess.CompletedProcess[str]:
    command = ["/bin/bash", str(project / "deploy/uninstall.sh"), *arguments]
    environment = dict(os.environ, OPERATIONS=str(project / "operations.log"))
    if answers is None:
        return subprocess.run(  # noqa: S603 - all system paths and service commands are mocked
            command,
            stdin=subprocess.DEVNULL,
            env=environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(  # noqa: S603 - temporary filesystem with mocked services
            command, stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment
        )
        try:
            os.write(master, answers.encode())
            stdout, stderr = process.communicate(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        return subprocess.CompletedProcess(
            command, process.returncode, stdout.decode(), stderr.decode()
        )
    finally:
        os.close(master)
        os.close(slave)


@pytest.mark.parametrize(
    ("answers", "arguments", "removed"),
    [
        (
            "combined\nyes\nyes\n",
            (),
            {"events", "chat", "logs", "dependencies", "builds", "configuration"},
        ),
        ("combined\nno\nyes\n", (), set()),
        ("\n\nY\n", (), set()),
        (
            "individual\nyes\nno\nno\nno\nyes\nno\nyes\n",
            (),
            {"events", "builds"},
        ),
        (
            "individual\nno\nyes\nyes\nyes\nno\nyes\nyes\n",
            (),
            {"chat", "logs", "dependencies", "configuration"},
        ),
        (
            "individual\nyes\nyes\nyes\nyes\nyes\nno\nyes\n",
            (),
            {"events", "chat", "logs", "dependencies", "builds"},
        ),
        (None, ("--yes",), {"events", "chat", "logs", "dependencies", "builds", "configuration"}),
        ("invalid\ncombined\ninvalid\nno\nyes\n", (), set()),
    ],
)
def test_uninstall_choices_remove_only_selected_categories(
    uninstall_project: tuple[Path, Path, dict[str, list[Path]]],
    answers: str | None,
    arguments: tuple[str, ...],
    removed: set[str],
) -> None:
    project, system, generated = uninstall_project
    result = invoke_uninstall(project, answers, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr
    for category, paths in generated.items():
        for path in paths:
            assert path.exists() == (category not in removed), (category, path, result.stdout)
    assert (project / "config.toml").read_text() == "configuration or source"
    config = system / "etc/syssage/config.toml"
    backend_user = system / "etc/syssage/backend-user"
    assert config.exists() == ("configuration" not in removed)
    assert backend_user.exists() == ("configuration" not in removed)
    if config.exists():
        assert config.read_text() == "configuration or source"
        assert backend_user.read_text() == "test-user\n"
    assert (project / "backend/app/main.py").read_text() == "configuration or source"
    assert (project / "frontend/package-lock.json").exists()
    marker = system / "etc/syssage/.managed-by-syssage"
    full_cleanup = {"events", "chat", "logs", "dependencies", "configuration"}.issubset(removed)
    assert marker.exists() == (not full_cleanup)
    if marker.exists():
        assert marker.read_text() == "syssage-managed-v1\n"
    else:
        assert not (system / "etc/syssage").exists()
    assert not (system / "etc/cron.d/syssage").exists()
    assert not (system / "etc/systemd/system/syssage-daemon.service").exists()
    assert not (system / "opt/syssage/bin").exists()
    assert not (system / "opt/syssage/frontend").exists()
    operations = (project / "operations.log").read_text()
    assert "systemctl stop syssage-daemon.service" in operations
    assert ("userdel syssage-daemon" in operations) == {"events", "chat", "logs"}.issubset(removed)
    if answers is not None and not answers.startswith("individual"):
        assert "Remove collected events" not in result.stderr
        assert "Remove chat history" not in result.stderr


@pytest.mark.parametrize("answers", ["combined\nyes\nno\n", None])
def test_cancelled_or_noninteractive_uninstall_changes_nothing(
    uninstall_project: tuple[Path, Path, dict[str, list[Path]]], answers: str | None
) -> None:
    project, system, generated = uninstall_project
    result = invoke_uninstall(project, answers)
    assert result.returncode != 0
    assert all(path.exists() for paths in generated.values() for path in paths)
    assert (system / "etc/cron.d/syssage").exists()
    assert (system / "opt/syssage/bin/backend-tmux").exists()
    operations = (project / "operations.log").read_text()
    assert "systemctl stop" not in operations
    assert "runuser" not in operations
    assert "userdel" not in operations


def test_cleanup_input_eof_cancels_without_treating_it_as_no(tmp_path: Path) -> None:
    library = UNINSTALL_SCRIPT.read_text().split("if (( EUID != 0 )); then", 1)[0]
    script = tmp_path / "prompts.sh"
    script.write_text(library + "\nselect_cleanup\nprintf 'should not continue\\n'\n")
    result = subprocess.run(  # noqa: S603 - only prompt functions, no uninstall operations
        ["/bin/bash", str(script)],
        input="individual\nyes\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Input ended; uninstall cancelled" in result.stderr
    assert "should not continue" not in result.stdout


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_reinstall_bootstrap_uses_retained_or_repository_configuration(
    uninstall_project: tuple[Path, Path, dict[str, list[Path]]], answer: str
) -> None:
    project, system, _ = uninstall_project
    result = invoke_uninstall(project, f"combined\n{answer}\nyes\n")
    assert result.returncode == 0, result.stderr
    start = (UNINSTALL_SCRIPT.parent.parent / "start.sh").read_text()
    branch = start.split("\n  start|install-systemd)\n", 1)[1].split("\n    ;;", 1)[0]
    branch = branch.replace("if (( EUID != 0 )); then", "if false; then", 1)
    branch = branch.replace("/etc/syssage", str(system / "etc/syssage"))
    prefix = (
        "set -Eeuo pipefail\nROOT=$1\nCONFIG_FILE=$ROOT/config.toml\n"
        "SYSSAGE_CONFIG=$CONFIG_FILE\nFOREGROUND=false\n"
        'load_configuration() { printf "LOAD=%s\\n" "$CONFIG_FILE"; }\n'
        "ensure_prerequisites() { :; }\n"
        'run_logged() { printf "INSTALL=%s\\n" "$SYSSAGE_CONFIG"; }\n'
    )
    result = subprocess.run(  # noqa: S603 - bootstrap branch with mocked validation/install
        ["/bin/bash", "-c", prefix + branch, "test-reinstall", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    config = project / "config.toml" if answer == "yes" else system / "etc/syssage/config.toml"
    assert result.stdout.splitlines() == [f"LOAD={config}", f"INSTALL={config}"]
    assert config.read_text() == "configuration or source"
