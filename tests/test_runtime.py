"""Offline tests for the shared browser task runtime and connection manager.

Run from the project root:
    python tests/test_runtime.py
or with pytest:
    python -m pytest tests/test_runtime.py -q
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend.browser_session import ConnectionManager  # noqa: E402
from browzy.backend.task_runtime import BrowserTask, BrowserTaskRuntime  # noqa: E402


class FakeWebSocket:
    def __init__(self, name="client", fail_send=False):
        self.name = name
        self.fail_send = fail_send
        self.accepted = False
        self.sent = []
        self.on_send = None

    async def accept(self):
        self.accepted = True

    async def send_text(self, data):
        if self.on_send is not None:
            self.on_send(self, data)
        if self.fail_send:
            raise RuntimeError("socket closed")
        self.sent.append(json.loads(data))


def test_browser_task_as_dict_includes_all_fields():
    task = BrowserTask(
        task_id="t1", instruction="open youtube", state="running",
        current_step=2, result="ok", error=None,
    )
    assert task.as_dict() == {
        "task_id": "t1",
        "instruction": "open youtube",
        "state": "running",
        "current_step": 2,
        "result": "ok",
        "error": None,
    }


def test_run_notifies_queued_running_done_and_clears_active():
    async def scenario():
        runtime = BrowserTaskRuntime()
        events = []

        async def on_state(state, payload):
            events.append((state, dict(payload)))

        async def operation():
            assert runtime.active is not None
            assert runtime.active.task_id == "t1"
            assert runtime.lock.locked()
            return "finished"

        result = await runtime.run("t1", "do work", operation, on_state)
        assert result == "finished"
        assert [e[0] for e in events] == ["queued", "running", "done"]
        assert events[0][1]["state"] == "queued"
        assert events[1][1]["current_step"] == 1
        assert events[2][1]["result"] == "finished"
        assert runtime.active is None
        assert not runtime.lock.locked()

    asyncio.run(scenario())


def test_run_records_errors_and_releases_lock():
    async def scenario():
        runtime = BrowserTaskRuntime()
        events = []

        async def on_state(state, payload):
            events.append((state, dict(payload)))

        async def operation():
            raise ValueError("boom")

        try:
            await runtime.run("t2", "fail", operation, on_state)
        except ValueError as exc:
            assert "boom" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("run should propagate operation errors")

        assert [e[0] for e in events] == ["queued", "running", "error"]
        assert events[-1][1]["error"] == "boom"
        assert runtime.active is None
        assert not runtime.lock.locked()

    asyncio.run(scenario())


def test_stop_active_cancels_running_operation():
    async def scenario():
        runtime = BrowserTaskRuntime()
        started = asyncio.Event()
        events = []

        async def on_state(state, payload):
            events.append(state)

        async def operation():
            started.set()
            await asyncio.sleep(10)

        runner = asyncio.create_task(runtime.run("t3", "long task", operation, on_state))
        await started.wait()
        stopped = await runtime.stop_active()
        assert stopped is not None
        assert stopped.task_id == "t3"
        assert stopped.state == "stopped"
        try:
            await runner
        except asyncio.CancelledError:
            pass
        else:  # pragma: no cover
            raise AssertionError("stopped run should raise CancelledError")

        assert events[-1] == "stopped"
        assert runtime.active is None
        assert await runtime.stop_active() is None

    asyncio.run(scenario())


def test_callback_failures_do_not_break_the_run():
    async def scenario():
        runtime = BrowserTaskRuntime()

        async def on_state(state, payload):
            raise RuntimeError("ws down")

        async def operation():
            return 7

        assert await runtime.run("t4", "ok", operation, on_state) == 7
        assert runtime.active is None

    asyncio.run(scenario())


def test_runs_are_serialized_by_the_single_lock():
    async def scenario():
        runtime = BrowserTaskRuntime()
        order = []
        release = asyncio.Event()

        async def first():
            order.append("first-start")
            await release.wait()
            order.append("first-end")
            return "one"

        async def second():
            order.append("second-start")
            return "two"

        task1 = asyncio.create_task(runtime.run("a", "first", first))
        await asyncio.sleep(0)
        task2 = asyncio.create_task(runtime.run("b", "second", second))
        await asyncio.sleep(0.05)
        assert order == ["first-start"]
        release.set()
        assert await task1 == "one"
        assert await task2 == "two"
        assert order == ["first-start", "first-end", "second-start"]
        assert runtime.active is None

    asyncio.run(scenario())


def test_connection_manager_tracks_clients_and_broadcasts():
    async def scenario():
        manager = ConnectionManager()
        good = FakeWebSocket("good")
        bad = FakeWebSocket("bad", fail_send=True)
        await manager.connect(good)
        await manager.connect(bad)
        assert good.accepted and bad.accepted
        assert manager.active_connections == {good, bad}

        await manager.broadcast({"type": "hello"})
        assert good.sent == [{"type": "hello"}]
        assert bad.sent == []
        assert manager.active_connections == {good}

        personal = FakeWebSocket("personal")
        await manager.send_personal(personal, {"type": "private"})
        assert personal.sent == [{"type": "private"}]
        assert personal not in manager.active_connections

        closed = FakeWebSocket("closed", fail_send=True)
        manager.active_connections.add(closed)
        await manager.send_personal(closed, {"type": "private"})
        assert closed not in manager.active_connections

        manager.disconnect(good)
        assert manager.active_connections == set()

    asyncio.run(scenario())


def test_broadcast_survives_connections_changing_during_send():
    async def scenario():
        manager = ConnectionManager()
        first = FakeWebSocket("first")
        second = FakeWebSocket("second")
        await manager.connect(first)
        await manager.connect(second)
        newcomer = FakeWebSocket("newcomer")

        def mutate(ws, data):
            manager.active_connections.discard(second)
            manager.active_connections.add(newcomer)

        first.on_send = mutate
        await manager.broadcast({"n": 1})
        assert first.sent == [{"n": 1}]
        assert manager.active_connections == {first, newcomer}

        second.on_send = None
        newcomer.on_send = None
        await manager.broadcast({"n": 2})
        assert first.sent[-1] == {"n": 2}
        assert newcomer.sent == [{"n": 2}]

    asyncio.run(scenario())


def test_is_browser_alive_checks_context_pages():
    manager = ConnectionManager()
    assert manager.is_browser_alive() is False

    class HealthyContext:
        pages = []

    class BrokenContext:
        @property
        def pages(self):
            raise RuntimeError("closed")

    manager.context = HealthyContext()
    assert manager.is_browser_alive() is True
    manager.context = BrokenContext()
    assert manager.is_browser_alive() is False


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failed else 0)
