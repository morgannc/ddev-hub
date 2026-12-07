"""Host and toolchain probing for ``GET /v1/system`` (SPECS §5.4).

``docker`` and ``psutil`` are imported lazily so the module can be imported
in environments where those packages are absent (e.g. the web test venv).
No Docker or ddev *action* command is ever executed here.
"""

from __future__ import annotations

import asyncio
import contextlib
import platform
import re
import socket
from pathlib import Path
from typing import Protocol

from hub_agent.config import AgentSettings
from hub_agent.models import SystemInfo

_DDEV_VERSION_RE = re.compile(r"DDEV version:?\s+(?P<version>\S+)", re.IGNORECASE)
_DDEV_TIMEOUT_SECONDS = 10.0


class SystemProbe(Protocol):
    """A source of host information, replaceable in tests."""

    async def collect(self) -> SystemInfo:
        """Return a snapshot of the host and toolchain versions."""
        ...


class DefaultSystemProbe:
    """Best-effort probe: never raises for a missing tool or host mount."""

    def __init__(self, settings: AgentSettings) -> None:
        self._settings = settings

    async def collect(self) -> SystemInfo:
        ddev_version, docker_version = await asyncio.gather(
            self._ddev_version(),
            self._docker_version(),
        )
        cpu_count, memory_total, memory_available, load_average = await asyncio.to_thread(
            self._host_metrics
        )
        return SystemInfo(
            ddev_version=ddev_version,
            docker_version=docker_version,
            os=self._os_name(),
            hostname=self._hostname(),
            cpu_count=cpu_count,
            memory_total_bytes=memory_total,
            memory_available_bytes=memory_available,
            load_average=load_average,
        )

    async def _ddev_version(self) -> str:
        try:
            process = await asyncio.create_subprocess_exec(
                self._settings.ddev_binary,
                "version",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (OSError, ValueError):
            return "unknown"
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=_DDEV_TIMEOUT_SECONDS
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            return "unknown"
        output = (stdout or b"").decode("utf-8", errors="replace")
        output += (stderr or b"").decode("utf-8", errors="replace")
        match = _DDEV_VERSION_RE.search(output)
        return match.group("version") if match else "unknown"

    async def _docker_version(self) -> str:
        return await asyncio.to_thread(self._docker_version_sync)

    @staticmethod
    def _docker_version_sync() -> str:
        try:
            import docker
        except Exception:
            return "unknown"
        try:
            client = docker.from_env()
        except Exception:
            return "unknown"
        try:
            version = client.version().get("Version", "unknown")
        except Exception:
            return "unknown"
        finally:
            with contextlib.suppress(Exception):
                client.close()
        return str(version)

    def _os_name(self) -> str:
        candidates = [self._settings.hostfs / "etc/os-release"]
        container_release = Path("/etc/os-release")
        if container_release not in candidates:
            candidates.append(container_release)
        for candidate in candidates:
            try:
                text = candidate.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for line in text.splitlines():
                if line.startswith("PRETTY_NAME="):
                    value = line.split("=", 1)[1].strip().strip("\"'")
                    if value:
                        return value
        return platform.platform()

    def _host_metrics(self) -> tuple[int, int, int, list[float]]:
        try:
            import psutil
        except Exception:
            return 0, 0, 0, []

        procfs = self._settings.host_proc
        if procfs.is_dir():
            psutil.PROCFS_PATH = str(procfs)

        cpu_count = 0
        memory_total = 0
        memory_available = 0
        try:
            cpu_count = psutil.cpu_count(logical=True) or 0
            memory = psutil.virtual_memory()
            memory_total = int(memory.total)
            memory_available = int(memory.available)
        except Exception:
            pass

        load_average: list[float] = []
        try:
            load_average = [float(value) for value in psutil.getloadavg()]
        except (AttributeError, OSError):
            load_average = []

        return cpu_count, memory_total, memory_available, load_average

    @staticmethod
    def _hostname() -> str:
        try:
            return socket.gethostname()
        except OSError:
            return "unknown"
