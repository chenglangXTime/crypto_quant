"""Typed asynchronous event bus for the trading system."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, DefaultDict


class EventType(str, Enum):
    """Event channels used by the engine."""

    TICK = "TICK"
    BAR = "BAR"
    SIGNAL = "SIGNAL"
    ORDER = "ORDER"
    FILL = "FILL"
    POSITION = "POSITION"
    RISK = "RISK"
    KILL_SWITCH = "KILL_SWITCH"


@dataclass(frozen=True, slots=True)
class Event:
    """Typed event envelope."""

    type: EventType
    payload: Any
    timestamp_ns: int = field(default_factory=time.time_ns)


EventHandler = Callable[[Event], Awaitable[None] | None]


class EventEngine:
    """Async event engine backed by an `asyncio.Queue`."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Event] = asyncio.Queue()
        self._handlers: DefaultDict[EventType, list[EventHandler]] = defaultdict(list)
        self._running = False
        self._task: asyncio.Task[None] | None = None

    def subscribe(self, event_type: EventType, handler: EventHandler) -> None:
        """Register a handler for an event type.

        Args:
            event_type: Event channel to subscribe to.
            handler: Sync or async handler accepting an `Event`.
        """
        self._handlers[event_type].append(handler)

    async def publish(self, event: Event) -> None:
        """Publish an event to the queue.

        Args:
            event: Event envelope to enqueue.
        """
        await self._queue.put(event)

    async def drain(self) -> None:
        """Process all currently queued events synchronously."""
        while not self._queue.empty():
            event = await self._queue.get()
            await self._dispatch(event)
            self._queue.task_done()

    async def start(self) -> None:
        """Start the background event dispatch loop."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """Stop the background dispatch loop after queued events are handled."""
        self._running = False
        await self._queue.join()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        while self._running:
            event = await self._queue.get()
            await self._dispatch(event)
            self._queue.task_done()

    async def _dispatch(self, event: Event) -> None:
        for handler in list(self._handlers.get(event.type, [])):
            result = handler(event)
            if inspect.isawaitable(result):
                await result

