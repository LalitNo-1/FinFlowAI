"""Event queue adapters.

LocalQueue: in-process asyncio queue + single background worker (local dev / Docker Compose).
AzureServiceBusQueue: publishes/consumes the same messages via Azure Service Bus (managed identity).
Both honour the persisted kill switch and queue-pause controls.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger("finflow.queue")

Handler = Callable[[dict[str, Any]], Awaitable[None]]

RETRY_LATER_SECONDS = 30


class RetryLater(Exception):  # noqa: N818 - control-flow signal
    """The work is held elsewhere right now (e.g. another replica owns the run lease). The message must be kept
    and redelivered later — never completed — so the work is not lost if that other worker dies."""
PauseCheck = Callable[[], Awaitable[bool]]


class QueueAdapter(Protocol):
    async def publish(self, message: dict[str, Any]) -> None: ...
    async def start(self, handler: Handler, is_paused: PauseCheck) -> None: ...
    async def stop(self) -> None: ...
    def depth(self) -> int: ...


class LocalQueue:
    def __init__(self) -> None:
        self._q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self.processed = 0
        self.failed = 0

    async def publish(self, message: dict[str, Any]) -> None:
        await self._q.put(message)

    def depth(self) -> int:
        return self._q.qsize()

    async def start(self, handler: Handler, is_paused: PauseCheck) -> None:
        async def loop() -> None:
            # Everything inside the loop is guarded: a transient error (e.g. the database blipping during the pause
            # check) must never end the worker, or every later alert would sit QUEUED until a restart.
            while True:
                try:
                    if await is_paused():
                        await asyncio.sleep(1.0)
                        continue
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    log.exception("queue pause check failed; retrying")
                    await asyncio.sleep(2.0)
                    continue
                msg = await self._q.get()
                try:
                    await handler(msg)
                    self.processed += 1
                except asyncio.CancelledError:
                    raise
                except RetryLater:
                    self._redeliver_later(msg)
                except Exception:  # noqa: BLE001 - worker must survive any single message failure
                    self.failed += 1
                    log.exception("queue handler failed")
                finally:
                    self._q.task_done()

        self._task = asyncio.create_task(loop(), name="finflow-local-worker")

    def _redeliver_later(self, msg: dict[str, Any]) -> None:
        async def later() -> None:
            await asyncio.sleep(RETRY_LATER_SECONDS)
            await self._q.put(msg)

        task = asyncio.create_task(later())
        self._pending = getattr(self, "_pending", set())
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def drain(self, wait_seconds: float = 30.0) -> None:
        await asyncio.wait_for(self._q.join(), wait_seconds)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


class AzureServiceBusQueue:  # pragma: no cover - requires Azure
    def __init__(self) -> None:
        from azure.identity.aio import DefaultAzureCredential
        from azure.servicebus.aio import ServiceBusClient

        s = get_settings()
        if not s.servicebus_namespace:
            raise RuntimeError("SERVICEBUS_NAMESPACE is required for azure_servicebus queue backend")
        self._cred = DefaultAzureCredential()
        self._client = ServiceBusClient(fully_qualified_namespace=s.servicebus_namespace, credential=self._cred)
        self._queue = s.servicebus_queue
        self._task: asyncio.Task[None] | None = None

    async def publish(self, message: dict[str, Any], *, delay_seconds: int = 0) -> None:
        from datetime import UTC, datetime, timedelta

        from azure.servicebus import ServiceBusMessage

        # A unique id per dispatch: broker duplicate detection must not drop a deliberate re-dispatch (kill-switch
        # release, replay, manual re-investigation). Duplicate *work* is prevented by the workflow's own idempotency.
        target = message.get("alert_id") or message.get("case_id")
        message_id = f"{message.get('kind', 'alert')}:{target}:{uuid.uuid4().hex}"
        async with self._client.get_queue_sender(self._queue) as sender:
            sb_msg = ServiceBusMessage(json.dumps(message), message_id=message_id)
            if delay_seconds:
                sb_msg.scheduled_enqueue_time_utc = datetime.now(UTC) + timedelta(seconds=delay_seconds)
            await sender.send_messages(sb_msg)

    def depth(self) -> int:
        return -1  # use Azure Monitor metrics for queue depth

    async def start(self, handler: Handler, is_paused: PauseCheck) -> None:
        from azure.servicebus.aio import AutoLockRenewer

        async def handle(receiver: Any, renewer: Any, msg: Any) -> None:
            # Investigations can outlast the 2-minute lock; renew it so the message is not redelivered to another
            # replica mid-run (which would process the same alert twice).
            renewer.register(receiver, msg, max_lock_renewal_duration=900)
            body = json.loads(str(msg))
            try:
                await handler(body)
            except asyncio.CancelledError:
                raise
            except RetryLater:
                # Another replica holds the run. Schedule a copy for later *before* completing this one, so the work
                # survives if that replica crashes; abandoning instead would burn delivery attempts in a tight loop.
                try:
                    await self.publish(body, delay_seconds=RETRY_LATER_SECONDS)
                    await receiver.complete_message(msg)
                except Exception:  # noqa: BLE001 - if either step fails the original is redelivered when its lock expires
                    log.warning("could not reschedule a held message; it will be redelivered")
                return
            except Exception:  # noqa: BLE001
                log.exception("service bus handler failed; message abandoned (dead-lettered after max deliveries)")
                try:
                    await receiver.abandon_message(msg)
                except Exception:  # noqa: BLE001 - lock may already be lost; the broker will redeliver
                    log.warning("abandon failed; message will be redelivered when its lock expires")
                return
            try:
                await receiver.complete_message(msg)
            except Exception:  # noqa: BLE001 - work is done and idempotent; a redelivery is a harmless no-op
                log.warning("complete failed after successful processing; redelivery will be idempotent")

        async def loop() -> None:
            backoff = 1.0
            while True:
                try:
                    async with self._client.get_queue_receiver(self._queue, max_wait_time=5) as receiver, \
                            AutoLockRenewer() as renewer:
                        while True:
                            if await is_paused():
                                await asyncio.sleep(2.0)
                                continue
                            # One message at a time: only the message being processed has its lock renewed, so
                            # prefetched messages would otherwise lose their locks and be redelivered elsewhere.
                            for msg in await receiver.receive_messages(max_message_count=1, max_wait_time=5):
                                await handle(receiver, renewer, msg)
                            backoff = 1.0
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - reconnect with backoff instead of letting the consumer die
                    log.exception("service bus receive loop failed; reconnecting")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60.0)

        self._task = asyncio.create_task(loop(), name="finflow-servicebus-worker")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        await self._client.close()
        await self._cred.close()


_queue: QueueAdapter | None = None


def get_queue() -> QueueAdapter:
    global _queue
    if _queue is None:
        _queue = AzureServiceBusQueue() if get_settings().queue_backend == "azure_servicebus" else LocalQueue()
    return _queue


def reset_queue() -> None:
    global _queue
    _queue = None
