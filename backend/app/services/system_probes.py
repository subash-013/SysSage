"""Approved read-only diagnostics: fixed executables/options, no shell or arbitrary paths.

Everything else comes from ``events.db``. Each probe is documented in docs/DATA_SOURCES.md.
"""

from __future__ import annotations

import asyncio
import grp
import logging
import os
import re
import shlex
import shutil
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass

PROBE_TIMEOUT_S = 5.0
MAX_OUTPUT_BYTES = 200_000
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
logger = logging.getLogger(__name__)

PROBES: dict[str, tuple[str, ...]] = {
    "services_running": (
        "systemctl",
        "list-units",
        "--type=service",
        "--state=running",
        "--no-pager",
        "--plain",
        "--no-legend",
    ),
    "gpu": (
        "nvidia-smi",
        "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ),
    "gpu_inventory": ("lspci", "-D", "-mm"),
    "system": ("uname", "-srm"),
    "os": ("cat", "/etc/os-release"),
    "uptime": ("uptime",),
    "login_sessions": ("w", "--ip-addr"),
    "cpu": ("lscpu", "--json"),
    "cpu_usage": ("vmstat", "-w", "1", "2"),
    "temperature": ("sensors", "-j"),
    "memory": ("free", "--bytes", "--wide"),
    "pressure": (
        "grep",
        "-H",
        ".",
        "/proc/pressure/cpu",
        "/proc/pressure/memory",
        "/proc/pressure/io",
    ),
    "processes": ("ps", "-eo", "pid,ppid,comm,pcpu,pmem,rss,nlwp,stat", "--sort=-pcpu"),
    "disk_space": ("df", "-P", "-B1"),
    "block_devices": (
        "lsblk",
        "--json",
        "--bytes",
        "--output",
        "NAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS,ROTA,RO",
    ),
    "mounts": ("findmnt", "--json", "--output", "TARGET,SOURCE,FSTYPE"),
    "interfaces": ("ip", "-j", "address", "show"),
    "network_stats": ("ip", "-j", "-s", "link", "show"),
    "routes": ("ip", "-j", "route", "show"),
    "sockets": ("ss", "--listening", "--numeric", "--tcp", "--udp"),
    "failed_services": ("systemctl", "--failed", "--no-pager", "--plain", "--no-legend"),
}

PARAMETERIZED_PROBES = ("process", "service", "journal")
PROBE_NAMES = (*PROBES, *PARAMETERIZED_PROBES)
_UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,119}\.service", re.ASCII)
JOURNAL_GROUPS = ("systemd-journal", "adm")

Runner = Callable[[tuple[str, ...]], Awaitable[tuple[int, str]]]

_GPU_FIELDS = {
    "index",
    "name",
    "uuid",
    "utilization.gpu",
    "utilization.memory",
    "memory.used",
    "memory.free",
    "memory.total",
    "temperature.gpu",
    "power.draw",
    "power.limit",
    "fan.speed",
    "pstate",
    "driver_version",
}
_PS_FIELDS = {
    "%cpu",
    "%mem",
    "vsz",
    "ni",
    "pri",
    "pid",
    "ppid",
    "comm",
    "pcpu",
    "pmem",
    "rss",
    "nlwp",
    "stat",
    "etime",
    "user",
    "uid",
    "tty",
    "time",
    "etimes",
}
_FLAG_ONLY_COMMANDS = {
    "free": r"-[bkmghwtl]+|--(?:bytes|kilo|mega|giga|human|wide|total|lohi|si|kibi|mebi|gibi)",
    "df": r"-[hHkmPTial]+|--(?:human-readable|si|portability|inodes|print-type|all|local|total)"
    r"|-B1|--block-size=1",
    "uname": r"-[asnrvmpio]+|--(?:all|kernel-name|nodename|kernel-release|kernel-version|machine"
    r"|processor|hardware-platform|operating-system)",
    "hostname": r"-[fsdiIA]|--(?:fqdn|short|domain|ip-address|all-ip-addresses|all-fqdns)",
    "uptime": r"-[ps]|--(?:pretty|since)",
}
_SS_FLAGS = {
    "-t",
    "-u",
    "-n",
    "-a",
    "-l",
    "-H",
    "-4",
    "-6",
    "-p",
    "--tcp",
    "--udp",
    "--numeric",
    "--all",
    "--listening",
    "--no-header",
    "--ipv4",
    "--ipv6",
    "--processes",
}


def validate_readonly_command(value: object) -> tuple[str, ...]:
    """Accept only reviewed executable/argument grammars, never model safety judgments."""
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= 32
        or any(not isinstance(entry, str) or not entry or len(entry) > 256 for entry in value)
    ):
        raise ValueError("argv must contain 1-32 nonempty strings of at most 256 characters")
    argv = tuple(str(entry) for entry in value)
    if sum(map(len, argv)) > 2048 or any(
        re.search(r"[\x00-\x20\x7f;&|<>`$\\]", entry) for entry in argv
    ):
        raise ValueError("shell syntax, whitespace and control characters are not permitted")
    if argv in PROBES.values():
        return argv
    if argv == ("w",):
        return argv
    name, *args = argv
    if name == "ss":
        i = 0
        while i < len(args) and (args[i] in _SS_FLAGS or re.fullmatch(r"-[tunalH46p]+", args[i])):
            i += 1
        if i < len(args) and args[i] == "state":
            if i + 1 >= len(args) or args[i + 1] not in {
                "established",
                "listening",
                "syn-recv",
                "syn-sent",
                "time-wait",
                "close-wait",
                "closed",
                "connected",
                "all",
            }:
                raise ValueError("unsupported socket state")
            i += 2
        if i < len(args) and args[i] in {"sport", "dport"}:
            if (
                i + 3 != len(args)
                or args[i + 1] != "="
                or not re.fullmatch(r":[0-9]{1,5}", args[i + 2])
                or not 1 <= int(args[i + 2][1:]) <= 65535
            ):
                raise ValueError("socket filter must be sport/dport = :PORT")
            i += 3
        if i == len(args):
            return argv
    elif name == "nvidia-smi" and 2 <= len(args) <= 3:
        query = [arg for arg in args if arg.startswith("--query-gpu=")]
        formats = [arg for arg in args if arg == "--format=csv,noheader,nounits"]
        ids = [arg for arg in args if re.fullmatch(r"--id=[0-9]{1,3}(?:,[0-9]{1,3})*", arg)]
        if (
            len(query) == len(formats) == 1
            and len(ids) == len(args) - 2
            and all(field in _GPU_FIELDS for field in query[0].split("=", 1)[1].split(","))
        ):
            return argv
    elif name == "ip":
        while args and args[0] in {"-j", "-s", "-4", "-6", "-details", "-brief"}:
            args.pop(0)
        if (
            len(args) in {1, 2}
            and args[0] in {"address", "link", "route", "neigh"}
            and (len(args) == 1 or args[1] in {"show", "list"})
        ):
            return argv
    elif name == "ps":
        args = [
            part
            for arg in args
            for part in (
                arg.split("=", 1)
                if arg.startswith(("--sort=", "--format=", "--pid=")) and "=" in arg
                else [arg]
            )
        ]
        i = 0
        while i < len(args):
            flag = args[i]
            if flag in {"-e", "-A", "--no-headers"}:
                i += 1
            elif flag in {"-p", "--pid", "-o", "-eo", "-Ao", "--format", "--sort"} and i + 1 < len(
                args
            ):
                operand = args[i + 1]
                if flag in {"-p", "--pid"}:
                    valid = bool(re.fullmatch(r"[0-9]{1,7}(?:,[0-9]{1,7})*", operand)) and all(
                        1 <= int(pid) <= 4_194_304 for pid in operand.split(",")
                    )
                else:
                    valid = (
                        all(field.lstrip("+-") in _PS_FIELDS for field in operand.split(","))
                        if flag == "--sort"
                        else all(field in _PS_FIELDS for field in operand.split(","))
                    )
                if not valid:
                    break
                i += 2
            else:
                break
        # ps -e together with -p selects every process, which is never what a PID query means.
        selects_all = any(arg in {"-e", "-A", "-eo", "-Ao"} for arg in args)
        selects_pid = any(arg in {"-p", "--pid"} for arg in args)
        if i == len(args) and not (selects_all and selects_pid):
            return argv
    elif name in _FLAG_ONLY_COMMANDS:
        # No operands are accepted, so these can only print: nothing to set, read or write.
        if all(re.fullmatch(_FLAG_ONLY_COMMANDS[name], arg) for arg in args):
            return argv
    elif name == "systemctl" and args and args[0] == "show":
        unit = args[-1]
        if argv == probe_command("service", {"unit": unit}):
            return argv
    elif name == "journalctl":
        lines, unit = 50, None
        for arg in args:
            if arg.startswith("--lines=") and arg[8:].isdigit():
                lines = int(arg[8:])
            elif arg.startswith("--unit="):
                unit = arg[7:]
        expected = probe_command("journal", {"lines": lines, "unit": unit})
        if argv == expected:
            return argv
    raise ValueError(
        "command or arguments are outside the reviewed read-only rules; "
        "use an approved probe or a supported ss/ip/ps/nvidia-smi query"
    )


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    output: str
    command: str


def probe_command(name: str, args: dict[str, object]) -> tuple[str, ...]:
    """Validate all arguments before constructing an argv; never accept command text."""
    allowed = (
        {"pid"}
        if name == "process"
        else {"unit"}
        if name == "service"
        else ({"unit", "lines"} if name == "journal" else set())
    )
    if extra := args.keys() - allowed:
        accepted = ", ".join(sorted(allowed)) or "none"
        raise ValueError(
            f"unsupported arguments: {', '.join(sorted(extra))}; probe '{name}' accepts: {accepted}"
        )
    if name in PROBES:
        return PROBES[name]
    if name == "process":
        pid = args.get("pid")
        if type(pid) is not int or not 1 <= pid <= 4_194_304:
            raise ValueError("pid must be an integer between 1 and 4194304")
        return ("ps", "-p", str(pid), "-o", "pid,ppid,comm,pcpu,pmem,rss,nlwp,stat,etime")
    if name in ("service", "journal"):
        unit = args.get("unit")
        if unit is not None and (not isinstance(unit, str) or not _UNIT_RE.fullmatch(unit)):
            raise ValueError("unit must be a plain .service name, without paths or options")
        if name == "service":
            if unit is None:
                raise ValueError("unit is required for service details")
            return (
                "systemctl",
                "show",
                "--no-pager",
                "--property=Id,Description,LoadState,ActiveState,SubState,MainPID,Result,ExecMainStatus",
                str(unit),
            )
        lines = args.get("lines", 50)
        if type(lines) is not int or not 1 <= lines <= 100:
            raise ValueError("lines must be an integer between 1 and 100")
        command = (
            "journalctl",
            "--boot",
            "--no-pager",
            "--output=json",
            f"--lines={lines}",
            "--output-fields=__REALTIME_TIMESTAMP,PRIORITY,_SYSTEMD_UNIT,MESSAGE",
        )
        return (*command, f"--unit={unit}") if unit is not None else command
    raise KeyError(name)


@dataclass(frozen=True)
class RunningService:
    unit: str
    description: str


@dataclass(frozen=True)
class GpuInfo:
    index: str
    name: str
    util_pct: str
    mem_used_mb: str
    mem_total_mb: str
    temp_c: str


async def _run_argv(argv: tuple[str, ...]) -> tuple[int, str]:
    exe = shutil.which(argv[0], path=SYSTEM_PATH)
    if exe is None:
        return 127, f"{argv[0]}: command not found"
    try:
        proc = await asyncio.create_subprocess_exec(
            exe,
            *argv[1:],
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={"LC_ALL": "C", "PATH": SYSTEM_PATH},
        )
    except OSError as exc:
        logger.warning("diagnostic could not start", extra={"probe": argv[0], "error": str(exc)})
        return 126, f"{argv[0]}: could not start: {exc}"
    out = bytearray()
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_S):
            if proc.stdout is None:
                raise RuntimeError("diagnostic stdout pipe was not created")
            while chunk := await proc.stdout.read(min(8192, MAX_OUTPUT_BYTES + 1 - len(out))):
                out.extend(chunk)
                if len(out) > MAX_OUTPUT_BYTES:
                    return 125, (
                        f"{argv[0]}: output exceeded {MAX_OUTPUT_BYTES} bytes; result omitted"
                    )
            await proc.wait()
    except TimeoutError:
        return 124, f"{argv[0]}: timed out after {PROBE_TIMEOUT_S:.0f}s"
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
        if proc.stdout is not None:
            while await proc.stdout.read(8192):
                pass
        await proc.wait()
    return proc.returncode or 0, out.decode("utf-8", "replace").strip()


class SystemProbes:
    def __init__(self, runner: Runner = _run_argv) -> None:
        self._runner = runner
        self._sem = asyncio.Semaphore(2)

    async def run(self, name: str, **args: object) -> ProbeResult:
        argv = probe_command(name, args)
        return await self._execute(argv)

    async def run_command(self, argv: object) -> ProbeResult:
        return await self._execute(validate_readonly_command(argv))

    async def _execute(self, argv: tuple[str, ...]) -> ProbeResult:
        async with self._sem:
            code, output = await self._runner(argv)
        logger.info(
            "read-only diagnostic", extra={"probe": argv[0], "command": argv, "exit_code": code}
        )
        if code and not output:
            output = f"{argv[0]} exited with status {code} without output"
        return ProbeResult(ok=code == 0, output=output, command=shlex.join(argv))


def parse_running_services(output: str) -> list[RunningService]:
    """Parse ``systemctl list-units --plain --no-legend``: UNIT LOAD ACTIVE SUB DESCRIPTION."""
    services: list[RunningService] = []
    for line in output.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 4 and parts[0].endswith(".service"):
            services.append(RunningService(parts[0], parts[4] if len(parts) > 4 else ""))
    return services


def parse_gpus(output: str) -> list[GpuInfo]:
    gpus: list[GpuInfo] = []
    for line in output.splitlines():
        cols = [column.strip() for column in line.split(",")]
        if len(cols) >= 6:
            gpus.append(GpuInfo(*cols[:6]))
    return gpus


def can_read_journal() -> bool:
    """True when this process may read all journal files (root, or in adm/systemd-journal)."""
    if os.getuid() == 0:
        return True
    mine = set(os.getgroups())
    for name in JOURNAL_GROUPS:
        try:
            if grp.getgrnam(name).gr_gid in mine:
                return True
        except KeyError:
            continue
    return False
