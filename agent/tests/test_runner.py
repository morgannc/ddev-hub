"""Unit tests for the DDEV action runner (SPECS §5.3).

Every "ddev binary" is a temporary shell script; no test calls the real ddev
CLI, Docker or the network. The tests exercise cwd, exit codes, the per-project
lock, timeout SIGTERM handling and cancellation cleanup.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import cast

import pytest

from hub_agent.config import AgentSettings
from hub_agent.ddev_runner import (
    ActionEvent,
    ActionRunner,
    LogRunner,
    terminate_process,
)
from hub_agent.models import ProjectState, ProjectStatus
from hub_agent.registry import RegistryEntry
from hub_agent.security import ProjectBusy

SLOW_SLEEP_SECONDS = 5


class FakeState:
    def __init__(self) -> None:
        self.marked: list[tuple[str, ProjectStatus]] = []
        self.cleared: list[str] = []
        self.refreshes = 0
        self.fail_refresh = False

    def mark_action(self, name: str, status: ProjectStatus) -> None:
        self.marked.append((name, status))

    def clear_action(self, name: str) -> None:
        self.cleared.append(name)

    async def refresh(
        self,
        *,
        force_describe: bool = False,
        include_metrics: bool = True,
    ) -> list[ProjectState]:
        _ = force_describe
        _ = include_metrics
        self.refreshes += 1
        if self.fail_refresh:
            raise RuntimeError("refresh down")
        return []


def write_script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def make_entry(approot: Path, name: str = "alpha") -> RegistryEntry:
    approot.mkdir(parents=True, exist_ok=True)
    return RegistryEntry(
        name=name,
        approot=approot,
        docroot=None,
        type="php",
        outside_root=False,
        raw={},
    )


def make_settings(script: Path, *, timeout: float = 600.0) -> AgentSettings:
    return AgentSettings(ddev_binary=str(script), action_timeout_seconds=timeout)


async def collect(
    runner: ActionRunner,
    name: str,
    action: str,
    entry: RegistryEntry,
    *,
    reserved: bool = False,
) -> list[ActionEvent]:
    return [event async for event in runner.stream_action(name, action, entry, reserved=reserved)]


async def next_event(stream: AsyncIterator[ActionEvent]) -> ActionEvent:
    return await anext(stream)


def line_events(events: Iterable[ActionEvent]) -> list[str]:
    return [cast(str, event["line"]) for event in events if event.get("type") == "line"]


async def wait_active(runner: ActionRunner, name: str, timeout: float = 2.0) -> None:
    async def poll() -> None:
        while not runner.is_active(name):
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def collect_logs(
    runner: LogRunner,
    entry: RegistryEntry,
    service: str = "web",
    tail: int = 3,
) -> list[ActionEvent]:
    return [event async for event in runner.stream_logs(entry, service, tail)]


async def wait_for_file(path: Path, timeout: float = 2.0) -> None:
    async def poll() -> None:
        while not path.exists():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout)


async def test_streams_lines_and_exit_zero(tmp_path: Path) -> None:
    script = write_script(tmp_path / "echo.sh", "printf 'line1\\nline2\\n'\n")
    entry = make_entry(tmp_path / "app")
    runner = ActionRunner(make_settings(script), FakeState())

    events = await collect(runner, "alpha", "start", entry)

    assert line_events(events) == ["line1", "line2"]
    assert events[-1] == {"type": "exit", "code": 0}
    assert all(event.get("stream") == "stdout" for event in events if event["type"] == "line")


@pytest.mark.parametrize(
    ("action", "expected"),
    [("start", ["start", "--skip-confirmation"]), ("restart", ["restart", "--skip-confirmation"])],
)
async def test_start_and_restart_skip_ddev_upgrade_confirmation(
    tmp_path: Path,
    action: str,
    expected: list[str],
) -> None:
    script = write_script(tmp_path / "args.sh", 'printf "%s\\n" "$@"\n')
    entry = make_entry(tmp_path / "app")
    runner = ActionRunner(make_settings(script), FakeState())

    events = await collect(runner, "alpha", action, entry)

    assert line_events(events) == expected


async def test_stop_does_not_pass_skip_confirmation(tmp_path: Path) -> None:
    script = write_script(tmp_path / "args.sh", 'printf "%s\\n" "$@"\n')
    entry = make_entry(tmp_path / "app")
    runner = ActionRunner(make_settings(script), FakeState())

    events = await collect(runner, "alpha", "stop", entry)

    assert line_events(events) == ["stop"]


async def test_runs_with_approot_as_cwd(tmp_path: Path) -> None:
    script = write_script(tmp_path / "pwd.sh", "pwd\n")
    approot = tmp_path / "app"
    entry = make_entry(approot)
    runner = ActionRunner(make_settings(script), FakeState())

    events = await collect(runner, "alpha", "start", entry)

    lines = line_events(events)
    assert len(lines) == 1
    assert Path(lines[0]).resolve() == approot.resolve()


async def test_non_zero_exit_code_is_reported(tmp_path: Path) -> None:
    script = write_script(tmp_path / "fail.sh", "exit 7\n")
    entry = make_entry(tmp_path / "app")
    runner = ActionRunner(make_settings(script), FakeState())

    events = await collect(runner, "alpha", "start", entry)

    assert events == [{"type": "exit", "code": 7}]


async def test_second_action_on_same_project_is_busy(tmp_path: Path) -> None:
    script = write_script(tmp_path / "slow.sh", f"exec sleep {SLOW_SLEEP_SECONDS}\n")
    entry = make_entry(tmp_path / "app")
    runner = ActionRunner(make_settings(script), FakeState())

    first = runner.stream_action("alpha", "start", entry)
    pending = asyncio.create_task(next_event(first))
    await wait_active(runner, "alpha")
    assert runner.is_active("alpha") is True

    with pytest.raises(ProjectBusy):
        await anext(runner.stream_action("alpha", "stop", entry))

    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert runner.is_active("alpha") is False


async def test_timeout_terminates_process_and_reports_124(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    script = write_script(
        tmp_path / "hang.sh",
        f"echo $$ > {pidfile}\nexec sleep {SLOW_SLEEP_SECONDS}\n",
    )
    entry = make_entry(tmp_path / "app")
    state = FakeState()
    runner = ActionRunner(make_settings(script, timeout=0.2), state)

    events = await collect(runner, "alpha", "start", entry)

    assert events == [{"type": "exit", "code": 124, "timeout": True}]
    assert runner.is_active("alpha") is False
    assert pid_alive(int(pidfile.read_text(encoding="utf-8").strip())) is False
    assert state.cleared == ["alpha"]
    assert state.refreshes == 1


async def test_cancellation_terminates_process_and_cleans_up(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    script = write_script(
        tmp_path / "hang.sh",
        f"echo $$ > {pidfile}\nexec sleep {SLOW_SLEEP_SECONDS}\n",
    )
    entry = make_entry(tmp_path / "app")
    state = FakeState()
    runner = ActionRunner(make_settings(script), state)

    task = asyncio.create_task(collect(runner, "alpha", "start", entry))
    await wait_active(runner, "alpha")
    await asyncio.sleep(0.05)
    pid = int(pidfile.read_text(encoding="utf-8").strip())

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runner.is_active("alpha") is False
    assert pid_alive(pid) is False
    assert state.cleared == ["alpha"]
    assert state.refreshes == 1


@pytest.mark.parametrize(
    ("action", "status"),
    [("start", "starting"), ("restart", "starting"), ("stop", "stopping")],
)
async def test_mark_action_uses_the_action_status(
    tmp_path: Path,
    action: str,
    status: ProjectStatus,
) -> None:
    script = write_script(tmp_path / "quick.sh", "true\n")
    entry = make_entry(tmp_path / "app")
    state = FakeState()
    runner = ActionRunner(make_settings(script), state)

    await collect(runner, "alpha", action, entry)

    assert state.marked == [("alpha", status)]
    assert state.cleared == ["alpha"]
    assert state.refreshes == 1


async def test_refresh_failure_does_not_break_the_stream(tmp_path: Path) -> None:
    script = write_script(tmp_path / "quick.sh", "echo done\n")
    entry = make_entry(tmp_path / "app")
    state = FakeState()
    state.fail_refresh = True
    runner = ActionRunner(make_settings(script), state)

    events = await collect(runner, "alpha", "start", entry)

    assert line_events(events) == ["done"]
    assert events[-1] == {"type": "exit", "code": 0}
    assert state.cleared == ["alpha"]


async def test_unsupported_action_is_rejected(tmp_path: Path) -> None:
    script = write_script(tmp_path / "quick.sh", "true\n")
    entry = make_entry(tmp_path / "app")
    runner = ActionRunner(make_settings(script), FakeState())

    with pytest.raises(ValueError):
        await anext(runner.stream_action("alpha", "delete", entry))
    assert runner.is_active("alpha") is False


async def test_reserve_is_exclusive_and_release_frees_the_project(tmp_path: Path) -> None:
    runner = ActionRunner(make_settings(tmp_path / "unused.sh"), FakeState())

    runner.reserve("alpha")
    assert runner.is_active("alpha") is True
    with pytest.raises(ProjectBusy):
        runner.reserve("alpha")

    runner.release("alpha")
    assert runner.is_active("alpha") is False
    runner.reserve("alpha")
    assert runner.is_active("alpha") is True
    runner.release("alpha")
    runner.release("alpha")
    assert runner.is_active("alpha") is False


async def test_reserved_stream_runs_and_releases_the_reservation(tmp_path: Path) -> None:
    script = write_script(tmp_path / "quick.sh", "echo reserved\n")
    entry = make_entry(tmp_path / "app")
    state = FakeState()
    runner = ActionRunner(make_settings(script), state)
    runner.reserve("alpha")

    events = await collect(runner, "alpha", "start", entry, reserved=True)

    assert line_events(events) == ["reserved"]
    assert events[-1] == {"type": "exit", "code": 0}
    assert runner.is_active("alpha") is False
    assert state.marked == [("alpha", "starting")]
    assert state.cleared == ["alpha"]
    assert state.refreshes == 1


async def test_reserved_stream_does_not_recheck_the_lock(tmp_path: Path) -> None:
    script = write_script(tmp_path / "quick.sh", "true\n")
    entry = make_entry(tmp_path / "app")
    runner = ActionRunner(make_settings(script), FakeState())
    runner.reserve("alpha")

    with pytest.raises(ProjectBusy):
        await anext(runner.stream_action("alpha", "start", entry))

    assert runner.is_active("alpha") is True
    events = await collect(runner, "alpha", "start", entry, reserved=True)
    assert events == [{"type": "exit", "code": 0}]
    assert runner.is_active("alpha") is False


async def test_terminate_process_on_already_exited_process(tmp_path: Path) -> None:
    script = write_script(tmp_path / "quick.sh", "exit 0\n")
    proc = await asyncio.create_subprocess_exec(str(script), "start")
    await proc.wait()

    await terminate_process(proc, 1.0)

    assert proc.returncode == 0


async def test_log_runner_runs_the_expected_argument_list_in_approot(tmp_path: Path) -> None:
    script = write_script(tmp_path / "args.sh", 'printf "%s\\n" "$@"\npwd\n')
    approot = tmp_path / "app"
    entry = make_entry(approot)
    runner = LogRunner(make_settings(script))

    events = await collect_logs(runner, entry, service="web", tail=3)

    lines = line_events(events)
    assert lines[:6] == ["logs", "-s", "web", "--tail", "3", "-f"]
    assert Path(lines[6]).resolve() == approot.resolve()
    assert events[-1] == {"type": "exit", "code": 0}


async def test_log_runner_streams_lines_and_exit(tmp_path: Path) -> None:
    script = write_script(tmp_path / "logs.sh", "printf 'first\\nsecond\\n'\n")
    entry = make_entry(tmp_path / "app")
    runner = LogRunner(make_settings(script))

    events = await collect_logs(runner, entry)

    assert line_events(events) == ["first", "second"]
    assert events[-1] == {"type": "exit", "code": 0}
    assert all(event.get("stream") == "stdout" for event in events if event["type"] == "line")


async def test_log_runner_cancellation_terminates_the_process(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    script = write_script(
        tmp_path / "follow.sh",
        f"echo $$ > {pidfile}\nprintf 'ready\\n'\nexec sleep {SLOW_SLEEP_SECONDS}\n",
    )
    entry = make_entry(tmp_path / "app")
    runner = LogRunner(make_settings(script))

    task = asyncio.create_task(collect_logs(runner, entry))
    await wait_for_file(pidfile)
    await asyncio.sleep(0.1)
    pid = int(pidfile.read_text(encoding="utf-8").strip())

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert pid_alive(pid) is False
