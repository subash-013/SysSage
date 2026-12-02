from __future__ import annotations

import logging
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from app.__main__ import main
from app.config import load_settings
from app.config_file import ConfigError, load_config_file, parse_size, validate
from app.errors import StartupError

REPOSITORY_CONFIG = Path(__file__).resolve().parents[3] / "config.toml"
CONFIG_FILE_MODULE = Path(__file__).resolve().parents[2] / "app" / "config_file.py"
START_SCRIPT = REPOSITORY_CONFIG.parent / "start.sh"


def valid_config_text(base: Path) -> str:
    """The repository's real config.toml, with its data and log paths moved under ``base``."""
    text = REPOSITORY_CONFIG.read_text()
    for key, value in (
        ("events_db_path", "run/events.db"),
        ("chat_db_path", "run/chat.db"),
        ("directory", "logs"),
    ):
        text = re.sub(rf'^{key} = "[^"]*"', f'{key} = "{value}"', text, flags=re.MULTILINE)
    return text


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(valid_config_text(tmp_path))
    return path


@pytest.fixture
def bootstrap_script(tmp_path: Path) -> Path:
    script = tmp_path / "start.sh"
    script.write_text(START_SCRIPT.read_text())
    module = tmp_path / "backend/app/config_file.py"
    module.parent.mkdir(parents=True)
    shutil.copyfile(CONFIG_FILE_MODULE, module)
    return script


def replace_in_config(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def test_repository_config_is_valid_and_loads_into_settings() -> None:
    settings = load_settings(str(REPOSITORY_CONFIG))
    assert settings.bind_port == 9701 and settings.log_max_bytes == 10 * 1024 * 1024
    assert Path(settings.events_db_path).is_absolute()
    assert settings.cors_origins == ["http://localhost:9702"]


def test_relative_paths_resolve_against_the_config_file_directory(config_path: Path) -> None:
    settings = load_settings(str(config_path))
    assert settings.chat_db_path == str(config_path.parent / "run" / "chat.db")
    assert settings.log_directory == str(config_path.parent / "logs")
    assert settings.serve_frontend_dir == str(config_path.parent / "frontend" / "dist")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("backend_port = 9701", "backend_port = 99999", "backend_port must be at most 65535"),
        ("backend_port = 9701", 'backend_port = "9701"', "backend_port must be of type int"),
        ('level = "INFO"', 'level = "LOUD"', "[logging] level must be one of"),
        ('max_file_size = "10MB"', 'max_file_size = "ten"', "is not a size"),
        ('max_file_size = "10MB"', 'max_file_size = "0KB"', "size must be between"),
        ("timeout_s = 300", "timeout_s = nan", "timeout_s must be finite"),
        ("max_backup_files = 5", "max_backup_files = 0", "max_backup_files must be at least 1"),
        ('timezone = "Asia/Kolkata"', 'timezone = "Mars/Base"', "not a known IANA zone"),
        ("frontend_dev_port = 9702", "frontend_dev_port = 9701", "ports must all differ"),
        ("auto_setup = true", "auto_setup = 1", "auto_setup must be of type bool"),
        ('ollama_model = "llama3.3:70b"', 'ollama_model = ""', "ollama_model must not be empty"),
        (
            'tmux_session_name = "syssage"',
            'tmux_session_name = "bad.name"',
            "tmux_session_name must be 1-64",
        ),
        (
            'tmux_session_name = "syssage"',
            'tmux_session_name = ""',
            "tmux_session_name must be 1-64",
        ),
        (
            "backend_port = 9701",
            "backend_port = 9701\nbackend_prot = 1",
            "unknown key 'backend_prot'",
        ),
    ],
)
def test_invalid_values_are_reported_with_their_location(
    config_path: Path, old: str, new: str, message: str
) -> None:
    replace_in_config(config_path, old, new)
    with pytest.raises(ConfigError, match=re.escape(message)):
        load_config_file(config_path)


def test_missing_section_and_missing_key_are_both_listed(config_path: Path) -> None:
    text = config_path.read_text().replace("[bootstrap]", "[bootstrap_typo]", 1)
    text = text.replace("heartbeat_s = 15", "", 1)
    config_path.write_text(text)
    with pytest.raises(ConfigError) as caught:
        load_config_file(config_path)
    message = str(caught.value)
    assert "section [bootstrap] is missing" in message
    assert "[backend] heartbeat_s is required" in message
    assert "unknown section [bootstrap_typo]" in message


def test_missing_and_malformed_files_explain_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        load_config_file(tmp_path / "absent.toml")
    broken = tmp_path / "broken.toml"
    broken.write_text("[server\nbackend_port = ")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_config_file(broken)
    with pytest.raises(StartupError, match="does not exist"):
        load_settings(str(tmp_path / "absent.toml"))


@pytest.mark.parametrize("section", ["server", "logging", "application", "bootstrap", "daemon"])
def test_non_table_section_is_a_configuration_error(section: str, config_path: Path) -> None:
    config = load_config_file(config_path)
    assert any(section in problem for problem in validate({**config, section: []}))


def test_database_paths_must_be_distinct(config_path: Path) -> None:
    replace_in_config(config_path, 'chat_db_path = "run/chat.db"', 'chat_db_path = "run/events.db"')
    with pytest.raises(ConfigError, match="different files"):
        load_config_file(config_path)


@pytest.mark.parametrize("section,key", [("server", "public_url"), ("llm", "ollama_host")])
@pytest.mark.parametrize(
    "value",
    [
        "localhost:11434",
        "ftp://localhost:11434",
        "http://localhost:99999",
        "http://localhost:0",
        "http://user:password@localhost:11434",
        "http://localhost:11434/?token=private",
        "http://localhost:11434/#fragment",
        "http://local host:11434",
        "http://[invalid",
    ],
)
def test_invalid_endpoint_urls_are_rejected_without_echoing_credentials(
    config_path: Path, section: str, key: str, value: str
) -> None:
    config = load_config_file(config_path)
    config[section][key] = value
    problems = validate(config)
    assert any(f"[{section}] {key} must be an HTTP(S) URL" in message for message in problems)
    assert all(value not in message for message in problems)


@pytest.mark.parametrize("valid", [True, False])
def test_bootstrap_config_validation_and_dual_logging(
    tmp_path: Path, valid: bool, bootstrap_script: Path
) -> None:
    config = tmp_path / "config.toml"
    text = valid_config_text(tmp_path)
    config.write_text(
        text.replace('max_file_size = "10MB"', 'max_file_size = "08MB"')
        if valid
        else text.replace("backend_port = 9701", "backend_port = 99999")
    )
    result = subprocess.run(  # noqa: S603 - isolated config-only bootstrap, no install
        ["/bin/bash", str(bootstrap_script), "check-config"],
        env=dict(os.environ, SYSSAGE_CONFIG=str(config)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) == valid
    expected = "configuration OK" if valid else "backend_port must be at most"
    assert expected in result.stdout + result.stderr
    assert expected in (tmp_path / "logs/start.log").read_text()
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("privileged", [False, True])
@pytest.mark.parametrize("custom_logs", [False, True])
def test_privileged_bootstrap_preserves_project_log_ownership(
    tmp_path: Path, bootstrap_script: Path, config_path: Path, privileged: bool, custom_logs: bool
) -> None:
    bootstrap_script.write_text(
        bootstrap_script.read_text().replace(
            'if (( EUID == 0 )) && [[ $LOG_DIRECTORY == "$ROOT/logs" ]]; then',
            f'if (( {int(privileged)} )) && [[ $LOG_DIRECTORY == "$ROOT/logs" ]]; then',
        )
    )
    if custom_logs:
        replace_in_config(config_path, 'directory = "logs"', 'directory = "custom-logs"')
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    chown = bin_dir / "chown"
    chown.write_text('#!/bin/bash\nprintf "%s\\n" "$@" >> "$CHOWN_CALLS"\n')
    chown.chmod(0o755)
    trace = tmp_path / "chown-calls"
    result = subprocess.run(  # noqa: S603 - isolated bootstrap with mocked ownership updates
        ["/bin/bash", str(bootstrap_script), "check-config"],
        env=dict(
            os.environ,
            SYSSAGE_CONFIG=str(config_path),
            PATH=f"{bin_dir}:{os.environ['PATH']}",
            CHOWN_CALLS=str(trace),
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "configuration OK" in result.stdout
    if privileged:
        owner = tmp_path.stat()
        expected = [
            "--",
            f"{owner.st_uid}:{owner.st_gid}",
            str(tmp_path / "logs"),
            str(tmp_path / "logs/start.log"),
        ]
        calls = trace.read_text().splitlines()
        assert calls and len(calls) % len(expected) == 0
        assert all(
            calls[index : index + len(expected)] == expected
            for index in range(0, len(calls), len(expected))
        )
    else:
        assert not trace.exists()


@pytest.mark.parametrize("symlink_directory", [False, True])
def test_bootstrap_rejects_symlinked_startup_logs(
    tmp_path: Path, bootstrap_script: Path, config_path: Path, symlink_directory: bool
) -> None:
    target = tmp_path / "unrelated"
    target.mkdir()
    protected_file = target / "start.log"
    protected_file.write_text("unchanged\n")
    logs = tmp_path / "logs"
    if symlink_directory:
        logs.symlink_to(target, target_is_directory=True)
    else:
        logs.mkdir()
        (logs / "start.log").symlink_to(protected_file)
    result = subprocess.run(  # noqa: S603 - config-only bootstrap on temporary files
        ["/bin/bash", str(bootstrap_script), "check-config"],
        env=dict(os.environ, SYSSAGE_CONFIG=str(config_path)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "symlink" in result.stderr.lower()
    assert protected_file.read_text() == "unchanged\n"


def test_parse_size_units() -> None:
    assert parse_size("10MB") == 10 * 1024**2
    assert parse_size("512 kb") == 512 * 1024
    assert parse_size("1GB") == 1024**3
    with pytest.raises(ConfigError):
        parse_size("10 megabytes")


def run_config_script(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed interpreter and script under test
        [sys.executable, str(CONFIG_FILE_MODULE), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def test_script_mode_works_without_third_party_packages(config_path: Path) -> None:
    assert run_config_script("validate", str(config_path)).returncode == 0
    value = run_config_script("get", "server.backend_port", str(config_path))
    assert value.stdout.strip() == "9701"
    assert (
        run_config_script("get", "database.auto_setup", str(config_path)).stdout.strip() == "true"
    )
    replace_in_config(config_path, "backend_port = 9701", "backend_port = 0")
    failed = run_config_script("validate", str(config_path))
    assert failed.returncode == 1 and "CONFIG ERROR" in failed.stderr
    assert run_config_script("get", "server.nothing", str(config_path)).returncode == 1


def test_legacy_config_defaults_to_original_tmux_session(config_path: Path) -> None:
    config_path.write_text(
        re.sub(r"^tmux_session_name = .*\n", "", config_path.read_text(), flags=re.MULTILINE)
    )
    result = run_config_script("get", "bootstrap.tmux_session_name", str(config_path))
    assert result.returncode == 0
    assert result.stdout.strip() == "syssage"


def test_shell_assignments_preserve_literal_values(config_path: Path) -> None:
    replace_in_config(config_path, 'ollama_model = "llama3.3:70b"', 'ollama_model = "$HOME; value"')
    result = run_config_script("shell", str(config_path))
    assert result.returncode == 0
    assert "CFG_LLM_OLLAMA_MODEL=$HOME; value\n" in result.stdout


def test_shell_assignments_reject_multiline_values(config_path: Path) -> None:
    replace_in_config(
        config_path, 'ollama_model = "llama3.3:70b"', r'ollama_model = "first\nsecond"'
    )
    result = run_config_script("shell", str(config_path))
    assert result.returncode == 1
    assert "Cannot pass [llm] ollama_model" in result.stderr


@pytest.mark.skipif(
    Path("/usr/include/systemd/sd-journal.h").exists(),
    reason="system headers would mask the per-user fallback",
)
@pytest.mark.parametrize("headers_present", [True, False])
def test_sudo_prerequisites_check_project_owners_headers(
    tmp_path: Path, headers_present: bool
) -> None:
    owner_home = tmp_path / "owner"
    header = owner_home / ".local/syssage-sysroot/usr/include/systemd/sd-journal.h"
    header.parent.mkdir(parents=True)
    if headers_present:
        header.touch()
    function = START_SCRIPT.read_text().split("have_libsystemd_headers() {", 1)[1]
    function = "have_libsystemd_headers() {" + function.split("\n}\n", 1)[0] + "\n}\n"
    script = tmp_path / "check-headers.sh"
    script.write_text(
        "set -euo pipefail\n"
        "ROOT=$1\nHOME=$2\nOWNER_HOME=$3\nSYSSAGE_SYSROOT=$2\n"
        "pkg-config() { return 1; }\n"
        'getent() { printf "owner:x:1000:1000::%s:/bin/bash\\n" "$OWNER_HOME"; }\n'
        'fail() { printf "%s\\n" "$*" >&2; exit 2; }\n' + function + "have_libsystemd_headers\n"
    )
    result = subprocess.run(  # noqa: S603 - isolated prerequisite function with mocked lookup
        ["/bin/bash", str(script), str(tmp_path), str(tmp_path / "root"), str(owner_home)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if headers_present else 1), result.stderr


@pytest.mark.parametrize(
    ("answers", "operations", "success"),
    [
        ("yes\n", ["backend stop", "systemctl stop syssage-daemon.service"], True),
        ("no\nyes\nno\n", ["backend stop"], True),
        ("no\nno\nyes\n", ["systemctl stop syssage-daemon.service"], True),
        ("no\nyes\nyes\n", ["backend stop", "systemctl stop syssage-daemon.service"], True),
        ("no\nno\nno\n", [], True),
        ("\n\n\n", [], True),
        ("invalid\nY\n", ["backend stop", "systemctl stop syssage-daemon.service"], True),
        ("", [], False),
        ("no\nyes\n", [], False),
    ],
)
def test_stop_prompts_only_stop_selected_components(
    tmp_path: Path,
    bootstrap_script: Path,
    answers: str,
    operations: list[str],
    success: bool,
) -> None:
    system = tmp_path / "system"
    script = bootstrap_script.read_text()
    for prefix in ("/etc/", "/opt/"):
        script = script.replace(prefix, str(system / prefix.lstrip("/")) + "/")
    mocks = """
systemctl() { printf 'systemctl %s\\n' "$*" >> "$OPERATIONS"; }
runuser() { shift 3; "$@"; }
"""
    script = script.replace("set -Eeuo pipefail\n", "set -Eeuo pipefail\n" + mocks, 1)
    bootstrap_script.write_text(script)
    for relative in (
        "etc/syssage/.managed-by-syssage",
        "etc/syssage/config.toml",
        "etc/systemd/system/syssage-daemon.service",
    ):
        path = system / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (system / "etc/syssage/backend-user").write_text(pwd.getpwuid(os.getuid()).pw_name)
    backend = system / "opt/syssage/bin/backend-tmux"
    backend.parent.mkdir(parents=True)
    backend.write_text('#!/bin/bash\nprintf "backend %s\\n" "$*" >> "$OPERATIONS"\n')
    backend.chmod(0o755)
    trace = tmp_path / "operations"
    result = subprocess.run(  # noqa: S603 - isolated installed layout with mocked service commands
        ["/bin/bash", str(bootstrap_script), "stop"],
        input=answers,
        env=dict(os.environ, OPERATIONS=str(trace)),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert (result.returncode == 0) == success, result.stdout + result.stderr
    assert (trace.read_text().splitlines() if trace.exists() else []) == operations
    assert "Stop both backend and daemon?" in result.stderr
    if answers in ("yes\n", "invalid\nY\n"):
        assert "Stop backend/website?" not in result.stderr
    if not success:
        assert "stop cancelled" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="these tests must not invoke a privileged lifecycle")
@pytest.mark.parametrize("command", ["start", "uninstall"])
def test_system_lifecycle_requires_administrator(command: str, tmp_path: Path) -> None:
    if Path("/etc/syssage/.managed-by-syssage").exists() and command == "start":
        pytest.skip("the host already has system-wide SysSage services")
    script = tmp_path / "start.sh"
    script.write_text(START_SCRIPT.read_text())
    if command == "uninstall":
        deploy = tmp_path / "deploy"
        deploy.mkdir()
        (deploy / "uninstall.sh").write_text(
            (REPOSITORY_CONFIG.parent / "deploy" / "uninstall.sh").read_text()
        )
    result = subprocess.run(  # noqa: S603 - fixed script, no shell interpolation
        ["/bin/bash", str(script), command], capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "administrator" in result.stderr
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("unsafe_target", ["none", "symlink", "parent-symlink", "mount"])
def test_uninstall_cleans_only_generated_project_artifacts(
    tmp_path: Path, unsafe_target: str
) -> None:
    project = tmp_path / "project"
    generated = [
        "backend/.venv",
        "backend/build",
        "backend/syssage_backend.egg-info",
        "backend/.mypy_cache",
        "backend/.pytest_cache",
        "backend/.ruff_cache",
        "daemon/build",
        "frontend/node_modules",
        "frontend/dist",
        "run/.venv",
        "backend/app/__pycache__",
        "backend/tests/unit/__pycache__",
        "scripts/__pycache__",
    ]
    for relative in generated:
        directory = project / relative
        directory.mkdir(parents=True)
        (directory / "generated.txt").write_text("generated")
    preserved = [
        "backend/app/main.py",
        "backend/tests/test_app.py",
        "backend/pyproject.toml",
        "daemon/src/main.cpp",
        "frontend/src/App.tsx",
        "frontend/package-lock.json",
        "config.toml",
    ]
    for relative in preserved:
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("source")
    coverage = project / "backend/.coverage"
    coverage.write_text("generated coverage")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("unrelated")
    if unsafe_target == "symlink":
        shutil.rmtree(project / "backend/.venv")
        (project / "backend/.venv").symlink_to(outside, target_is_directory=True)
    elif unsafe_target == "parent-symlink":
        (project / "backend").rename(tmp_path / "saved-backend")
        (project / "backend").symlink_to(tmp_path / "saved-backend", target_is_directory=True)
    uninstall = (REPOSITORY_CONFIG.parent / "deploy/uninstall.sh").read_text()
    function = uninstall.split("cleanup_project_artifacts() {", 1)[1].split("\n}\n", 1)[0]
    script = tmp_path / "cleanup.sh"
    script.write_text(
        "set -euo pipefail\nROOT=$1\nTEST_MOUNT=$2\n"
        "declare -A REMOVE=([dependencies]=true [builds]=true [logs]=true)\n"
        'findmnt() { printf "%s\\n" "$TEST_MOUNT"; }\n'
        "cleanup_project_artifacts() {" + function + "\n}\ncleanup_project_artifacts\n"
    )
    mount = str(project / "daemon/build/nested") if unsafe_target == "mount" else "/"
    result = subprocess.run(  # noqa: S603 - cleanup restricted to temporary test project
        ["/bin/bash", str(script), str(project), mount],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) == (unsafe_target == "none"), result.stderr
    for relative in preserved:
        assert (project / relative).read_text() == "source"
    assert (outside / "keep.txt").read_text() == "unrelated"
    if unsafe_target == "none":
        assert all(not (project / relative).exists() for relative in generated)
        assert not coverage.exists()
    else:
        assert (project / "frontend/node_modules/generated.txt").exists()
        assert coverage.exists()


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
def test_backend_tmux_lifecycle_and_unmanaged_session_protection(
    tmp_path: Path, config_path: Path
) -> None:
    tmux_socket = f"syssage-test-{uuid.uuid4().hex[:12]}"
    deploy = REPOSITORY_CONFIG.parent / "deploy"
    launcher = tmp_path / "backend-tmux"
    fake_systemctl = tmp_path / "systemctl"
    fake_backend = tmp_path / "python"
    fake_curl = tmp_path / "curl"
    worker = tmp_path / "worker.py"
    stopped = tmp_path / "stopped"
    fake_systemctl.write_text("#!/bin/sh\nexit 0\n")
    fake_curl.write_text('#!/bin/sh\nprintf \'{"events_db":"ok"}\\n\'\n')
    worker.write_text(
        "import signal, sys, time\nfrom pathlib import Path\n"
        f"def stop(*_):\n    Path({str(stopped)!r}).touch()\n    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\ntime.sleep(30)\n"
    )
    fake_backend.write_text(
        f'#!/bin/sh\nif [ "$1" = "-m" ] && [ "$2" = "app.config_file" ]; then '
        f'shift 2; exec "{sys.executable}" '
        f'"{CONFIG_FILE_MODULE}" "$@"; fi\n'
        f'if [ "$1" = "-c" ]; then exec "{sys.executable}" "$@"; fi\n'
        f'exec "{sys.executable}" "{worker}"\n'
    )
    fake_systemctl.chmod(0o755)
    fake_backend.chmod(0o755)
    fake_curl.chmod(0o755)
    tmux = shutil.which("tmux")
    assert tmux is not None
    script = (deploy / "backend-tmux.sh").read_text()
    script = script.replace("socket=syssage-managed", f"socket={tmux_socket}")
    script = script.replace("/opt/syssage/bin/backend-tmux", str(launcher))
    script = script.replace("/opt/syssage/venv/bin/python", str(fake_backend))
    script = script.replace("/opt/syssage/backend", str(tmp_path))
    script = script.replace("/etc/syssage/config.toml", str(config_path))
    script = script.replace("SECONDS + 150", "SECONDS + 3")
    launcher.write_text(script)
    launcher.chmod(0o755)
    environment = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")

    def invoke(command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - controlled test launcher
            [str(launcher), command], env=environment, capture_output=True, text=True, check=False
        )

    try:
        with socket.socket() as available_port:
            available_port.bind(("127.0.0.1", 0))
            port = available_port.getsockname()[1]
        replace_in_config(config_path, "backend_port = 9701", f"backend_port = {port}")
        replace_in_config(config_path, 'tmux_session_name = "syssage"', 'tmux_session_name = "ops"')
        assert invoke("start").returncode == 0
        assert invoke("start").returncode == 0
        assert "ops is running" in invoke("status").stdout
        replace_in_config(config_path, 'tmux_session_name = "ops"', 'tmux_session_name = "new-ops"')
        assert "restart SysSage" in invoke("start").stderr
        assert invoke("stop").returncode == 0
        assert stopped.exists(), "stop must let the backend handle SIGTERM"
        assert invoke("start").returncode == 0
        assert "new-ops is running" in invoke("status").stdout
        replace_in_config(
            config_path, 'tmux_session_name = "new-ops"', 'tmux_session_name = "bad.name"'
        )
        assert "tmux_session_name" in invoke("start").stderr
        assert invoke("stop").returncode == 0
        replace_in_config(
            config_path, 'tmux_session_name = "bad.name"', 'tmux_session_name = "new-ops"'
        )
        assert invoke("start").returncode == 0
        subprocess.run(  # noqa: S603 - sends SIGINT only to the isolated test session
            [tmux, "-L", tmux_socket, "send-keys", "-t", "new-ops:0.0", "C-c"],
            env=environment,
            check=True,
        )
        for _ in range(50):
            if invoke("status").returncode != 0:
                break
            time.sleep(0.1)
        else:
            pytest.fail("the backend session did not stop after the process exited")
        assert invoke("start").returncode == 0
        assert invoke("stop").returncode == 0
        assert invoke("status").returncode != 0
        with socket.socket() as occupied_port:
            occupied_port.bind(("127.0.0.1", port))
            occupied_port.listen()
            failed = invoke("start")
            assert failed.returncode != 0 and "Cannot bind SysSage backend" in failed.stderr
            assert invoke("status").returncode != 0
        fake_curl.write_text("#!/bin/sh\nexit 7\n")
        failed = invoke("start")
        assert failed.returncode != 0 and "did not become ready" in failed.stderr
        assert invoke("status").returncode != 0, "failed startup must not leave a backend running"
        assert invoke("stop").returncode == 0
        fake_curl.write_text('#!/bin/sh\nprintf \'{"events_db":"ok"}\\n\'\n')
        result = subprocess.run(  # noqa: S603 - tmux with isolated random socket
            [tmux, "-L", tmux_socket, "new-session", "-d", "-s", "new-ops", "/bin/sleep", "30"],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert "not marked" in invoke("start").stderr
        assert invoke("stop").returncode == 0
        assert (
            subprocess.run(  # noqa: S603 - checking isolated test session
                [tmux, "-L", tmux_socket, "has-session", "-t", "=new-ops"],
                env=environment,
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )
    finally:
        subprocess.run(  # noqa: S603 - removes only the isolated test server
            [tmux, "-L", tmux_socket, "kill-server"],
            env=environment,
            capture_output=True,
            check=False,
        )


@pytest.mark.parametrize("installation_succeeds", [True, False])
def test_installer_packages_a_temporary_source_copy(
    tmp_path: Path, installation_succeeds: bool
) -> None:
    project = tmp_path / "project"
    backend = project / "backend"
    (backend / "app/db/migrations").mkdir(parents=True)
    (backend / "pyproject.toml").write_text("package manifest")
    (backend / "app/__init__.py").write_text("package source")
    (backend / "app/db/migrations/001_chat.sql").write_text("migration")
    metadata = backend / "syssage_backend.egg-info"
    metadata.mkdir()
    (metadata / "PKG-INFO").write_text("existing metadata")
    installer = (REPOSITORY_CONFIG.parent / "deploy/install.sh").read_text()
    cleanup = installer.split("cleanup() {", 1)[1].split("\n}\n", 1)[0]
    packaging = installer.split("package_source=$(mktemp", 1)[1].split(
        "\nif [[ -d /opt/syssage/frontend", 1
    )[0]
    trace = tmp_path / "staging-path"
    pip = tmp_path / "pip"
    pip.write_text(
        '#!/bin/bash\nstaging=${@: -1}\nprintf "%s" "$staging" > "$STAGING_TRACE"\n'
        'test -f "$staging/app/db/migrations/001_chat.sql" || exit 3\n'
        'mkdir "$staging/syssage_backend.egg-info"\n'
        'printf "generated" > "$staging/syssage_backend.egg-info/PKG-INFO"\n'
        f"exit {0 if installation_succeeds else 1}\n"
    )
    pip.chmod(0o755)
    packaging = packaging.replace("/opt/syssage/venv/bin/pip", f'"{pip}"')
    script = (
        'set -Eeuo pipefail\nROOT=$1\nconfig_tmp=""\ncron_tmp=""\npackage_source=""\n'
        "cleanup() {" + cleanup + "\n}\ntrap cleanup EXIT\n"
        "package_source=$(mktemp" + packaging
    )
    result = subprocess.run(  # noqa: S603 - isolated packaging with mocked pip, no host install
        ["/bin/bash", "-c", script, "test-packaging", str(project)],
        env=dict(os.environ, STAGING_TRACE=str(trace)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) == installation_succeeds, result.stderr
    assert (metadata / "PKG-INFO").read_text() == "existing metadata"
    assert not (backend / "build").exists()
    assert not Path(trace.read_text()).exists(), "temporary package tree must be cleaned on failure"


def test_serve_overrides_replace_only_the_given_settings(config_path: Path) -> None:
    from app.__main__ import build_parser, with_overrides

    base = load_settings(str(config_path))
    arguments = build_parser().parse_args(["serve", "--port", "9999", "--events-db", "/x/e.db"])
    changed = with_overrides(base, arguments)
    assert (changed.bind_port, changed.events_db_path) == (9999, "/x/e.db")
    assert changed.chat_db_path == base.chat_db_path and changed.ollama_model == base.ollama_model


def test_cli_check_config_and_init_db(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SYSSAGE_CONFIG", str(config_path))
    assert main(["check-config"]) == 0
    assert not (config_path.parent / "run" / "chat.db").exists()
    saved = logging.getLogger().handlers[:]
    try:
        assert main(["init-db"]) == 0
        assert main(["init-db"]) == 0  # repeating is safe
    finally:
        for handler in logging.getLogger().handlers:
            handler.close()
        logging.getLogger().handlers[:] = saved
    assert (config_path.parent / "run" / "chat.db").exists()
    replace_in_config(config_path, "backend_port = 9701", "backend_port = 0")
    assert main(["check-config"]) == 1
    assert "backend_port" in capsys.readouterr().err
