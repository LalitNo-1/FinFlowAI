"""The Service Bus consumer against an in-memory stand-in for the SDK: nothing is lost, whatever the handler does."""
from __future__ import annotations

import asyncio
import json
import sys
from types import ModuleType
from typing import Any

import pytest

from app.adapters.queue import AzureServiceBusQueue, RetryLater
from app.core.config import get_settings


class Broker:
    def __init__(self) -> None:
        self.ready: list[Any] = []
        self.scheduled: list[Any] = []
        self.completed: list[Any] = []
        self.abandoned: list[Any] = []


class Message:
    def __init__(self, body: str, message_id: str) -> None:
        self.body, self.message_id, self.scheduled_enqueue_time_utc = body, message_id, None

    def __str__(self) -> str:
        return self.body


@pytest.fixture
def broker(monkeypatch: Any) -> Broker:
    b = Broker()

    class Ctx:
        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *_: Any) -> None: ...
        async def close(self) -> None: ...

    class Sender(Ctx):
        async def send_messages(self, m: Message) -> None:
            (b.scheduled if m.scheduled_enqueue_time_utc else b.ready).append(m)

    class Receiver(Ctx):
        async def receive_messages(self, **_: Any) -> list[Message]:
            await asyncio.sleep(0.01)
            return [b.ready.pop(0)] if b.ready else []

        async def complete_message(self, m: Message) -> None:
            b.completed.append(m)

        async def abandon_message(self, m: Message) -> None:
            b.abandoned.append(m)

    class Client(Ctx):
        def __init__(self, **_: Any) -> None: ...
        def get_queue_sender(self, _: str) -> Sender:
            return Sender()

        def get_queue_receiver(self, _: str, **__: Any) -> Receiver:
            return Receiver()

    class Renewer(Ctx):
        def register(self, *_: Any, **__: Any) -> None: ...

    mods = {n: ModuleType(n) for n in ("azure", "azure.identity", "azure.identity.aio", "azure.servicebus", "azure.servicebus.aio")}
    mods["azure.identity.aio"].DefaultAzureCredential = Ctx  # type: ignore[attr-defined]
    mods["azure.servicebus"].ServiceBusMessage = Message  # type: ignore[attr-defined]
    mods["azure.servicebus.aio"].ServiceBusClient = Client  # type: ignore[attr-defined]
    mods["azure.servicebus.aio"].AutoLockRenewer = Renewer  # type: ignore[attr-defined]
    for n, m in mods.items():
        monkeypatch.setitem(sys.modules, n, m)
    monkeypatch.setattr(get_settings(), "servicebus_namespace", "x.servicebus.windows.net")
    return b


async def _run(handler: Any, paused: bool = False) -> None:
    q = AzureServiceBusQueue()
    await q.publish({"kind": "alert", "alert_id": "a1"})

    async def is_paused() -> bool:
        return paused

    await q.start(handler, is_paused)
    await asyncio.sleep(0.1)
    await q.stop()


async def test_handled_message_is_completed(broker: Broker) -> None:
    seen: list[Any] = []

    async def ok(m: dict[str, Any]) -> None:
        seen.append(m)

    await _run(ok)
    assert seen == [{"kind": "alert", "alert_id": "a1"}] and len(broker.completed) == 1 and not broker.abandoned


async def test_failed_message_goes_back_to_the_broker(broker: Broker) -> None:
    async def boom(_: Any) -> None:
        raise ValueError("x")

    await _run(boom)
    assert len(broker.abandoned) == 1 and not broker.completed


async def test_busy_run_is_rescheduled_before_the_original_is_completed(broker: Broker) -> None:
    async def busy(_: Any) -> None:
        raise RetryLater

    await _run(busy)
    assert len(broker.scheduled) == 1 and len(broker.completed) == 1
    assert json.loads(str(broker.scheduled[0]))["alert_id"] == "a1"


async def test_paused_queue_leaves_messages_waiting(broker: Broker) -> None:
    async def never(_: Any) -> None:
        raise AssertionError("handled while paused")

    await _run(never, paused=True)
    assert len(broker.ready) == 1
