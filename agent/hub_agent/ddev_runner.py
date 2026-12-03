"""Safe DDEV action and log runners (SPECS §5.3 and 1.11).

:class:`ActionRunner` turns one validated target into a stream of NDJSON-ready
events. It only knows ``start``, ``stop`` and ``restart``; it never uses a
shell, always passes an argument list to
:func:`asyncio.create_subprocess_exec` with ``cwd=approot`` and enforces a
single in-flight action per project.

:class:`LogRunner` follows ``ddev logs`` for one validated service. It holds no
action lock: several log streams may coexist with an action.

When the timeout elapses or the consumer disconnects, the child receives
SIGTERM and, after :data:`KILL_GRACE_SECONDS`, SIGKILL. The process is always
reaped and removed from the active set, so no orphan survives a request.
Importing this module performs no I/O and starts nothing.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Protocol

from hub_agent.config import AgentSettings
from hub_agent.models import ProjectState, ProjectStatus
from hub_agent.registry import RegistryEntry
from hub_agent.security import ProjectBusy

logger = logging.getLogger("hub_agent.ddev_runner")

type ActionEvent = dict[str, object]

ALLOWED_ACTIONS = frozenset({"start", "stop", "restart"})
ACTION_STATUS: dict[str, ProjectStatus] = {
    "start": "starting",
    "restart": "starting",
    "stop": "stopping",
}
TIMEOUT_EXIT_CODE = 124
KILL_GRACE_SECONDS = 10.0


class ActionState(Protocol):
    """State mutation used by the runner while an action is in flight."""

    def mark_action(self, name: str, status: ProjectStatus) -> None: ...

    def clear_action(self, name: str) -> None: ...

    async def refresh(
        self,
        *,
        force_describe: bool = False,
        include_metrics: bool = True,
    ) -> list[ProjectState]: ...


async def terminate_process(proc: asyncio.subprocess.Process, grace: float) -> None:
    """Send SIGTERM, wait ``grace`` seconds, then SIGKILL and reap.

    Callable on an already-exited process; it then returns immediately.
    """
    if proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        await proc.wait()
        return
    try:
        await asyncio.wait_for(proc.wait(), grace)
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


class ActionRunner:
    """Run one ``ddev`` action per project at a time, without a shell."""

    def __init__(
        self,
        settings: AgentSettings,
        state: ActionState | None = None,
    ) -> None:
        self._settings = settings
        self._state = state
        self._timeout = settings.action_timeout_seconds
        self._kill_grace_seconds = KILL_GRACE_SECONDS
        self._active: set[str] = set()

    def is_active(self, name: str) -> bool:
        """Return ``True`` while ``name`` has an action in flight (tests)."""
        return name in self._active

    def reserve(self, name: str) -> None:
        """Claim ``name`` before a streaming response is created.

        The action route calls this after validation and before returning the
        ``StreamingResponse`` so the 409 surfaces as a real HTTP status rather
        than after headers have been sent.
        """
        if name in self._active:
            raise ProjectBusy()
        self._active.add(name)

    def release(self, name: str) -> None:
        """Release a reservation; idempotent when nothing is held."""
        self._active.discard(name)

    async def stream_action(
        self,
        name: str,
        action: str,
        entry: RegistryEntry,
        *,
        reserved: bool = False,
    ) -> AsyncIterator[ActionEvent]:
        """Stream stdout lines then one ``exit`` event for a validated target.

        With ``reserved=False`` the project is claimed here, raising
        ``ProjectBusy`` before the process is created. With ``reserved=True``
        the caller already holds the reservation and no check is repeated. The
        active marker and the state override are always released, and a refresh
        runs, even on timeout or cancellation.
        """
        if action not in ALLOWED_ACTIONS:
            if reserved:
                self.release(name)
            raise ValueError(f"unsupported action: {action}")
        if not reserved:
            self.reserve(name)

        state = self._state
        try:
            if state is not None:
                state.mark_action(name, ACTION_STATUS[action])
            async for event in self._run(name, action, entry):
                yield event
        finally:
            self.release(name)
            if state is not None:
                state.clear_action(name)
                await self._refresh_quietly(state)

    async def _refresh_quietly(self, state: ActionState) -> None:
        try:
            # Metrics are collected by the dedicated background loop; skipping
            # them here keeps the post-action status refresh fast.
            await state.refresh(include_metrics=False)
        except Exception as exc:
            logger.warning("state refresh after action failed (%s)", type(exc).__name__)

    async def _run(
        self,
        name: str,
        action: str,
        entry: RegistryEntry,
    ) -> AsyncIterator[ActionEvent]:
        env = {**os.environ, "DDEV_NONINTERACTIVE": "true"}
        args = [self._settings.ddev_binary, action]
        if action in {"start", "restart"}:
            # DDEV's start/restart run an upgrade check: when the embedded CLI
            # version differs from the host's recorded ``last_started_version``
            # and projects are running, DDEV asks whether to run ``ddev
            # poweroff``. ``DDEV_NONINTERACTIVE=true`` makes that prompt default
            # to yes, and ``poweroff`` stops **every** project on the host, not
            # only the target. ``--skip-confirmation`` skips that whole block so
            # an action requested from the hub can never stop other projects.
            args.append("--skip-confirmation")
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(entry.approot),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        timed_out = False
        code = 0
        logger.info("running %s for project", action)
        try:
            async with asyncio.timeout(self._timeout):
                assert proc.stdout is not None
                async for raw in proc.stdout:
                    line = raw.decode("utf-8", "replace").rstrip("\n")
                    yield {"type": "line", "stream": "stdout", "line": line}
                code = await proc.wait()
        except TimeoutError:
            timed_out = True
            code = TIMEOUT_EXIT_CODE
            logger.warning("action %s timed out", action)
        except asyncio.CancelledError:
            logger.info("action %s cancelled", action)
            await terminate_process(proc, self._kill_grace_seconds)
            raise
        finally:
            if proc.returncode is None:
                await terminate_process(proc, self._kill_grace_seconds)

        if timed_out:
            yield {"type": "exit", "code": TIMEOUT_EXIT_CODE, "timeout": True}
        else:
            yield {"type": "exit", "code": code}


class LogRunner:
    """Follow ``ddev logs`` for one validated service, without a shell.

    The stream has no timeout: it lasts until the followed process exits or the
    client disconnects. No action lock is taken, so logs can be read while an
    action runs.
    """

    def __init__(self, settings: AgentSettings) -> None:
        self._settings = settings
        self._kill_grace_seconds = KILL_GRACE_SECONDS

    async def stream_logs(
        self,
        entry: RegistryEntry,
        service: str,
        tail: int,
    ) -> AsyncIterator[ActionEvent]:
        """Stream ``ddev logs`` lines then one ``exit`` event.

        On cancellation the child receives SIGTERM, then SIGKILL after the
        grace period, and the cancellation is re-raised so the caller keeps
        unwinding; no process outlives the generator.
        """
        env = {**os.environ, "DDEV_NONINTERACTIVE": "true"}
        proc = await asyncio.create_subprocess_exec(
            self._settings.ddev_binary,
            "logs",
            "-s",
            service,
            "--tail",
            str(tail),
            "-f",
            cwd=str(entry.approot),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        logger.info("following logs for service %s", service)
        try:
            assert proc.stdout is not None
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip("\n")
                yield {"type": "line", "stream": "stdout", "line": line}
            code = await proc.wait()
        except asyncio.CancelledError:
            logger.info("log stream cancelled")
            await terminate_process(proc, self._kill_grace_seconds)
            raise
        finally:
            if proc.returncode is None:
                await terminate_process(proc, self._kill_grace_seconds)

        yield {"type": "exit", "code": code}
