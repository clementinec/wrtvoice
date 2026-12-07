"""Shared admission control for in-process inference."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
import time
from uuid import uuid4


class InferenceQueue:
    def __init__(self, capacity):
        if capacity < 1:
            raise ValueError("Inference capacity must be positive")
        self.capacity = capacity
        self._condition = asyncio.Condition()
        self.waiting = deque()
        self.active = 0
        self.average_seconds = None

    def register(self, ticket=None):
        ticket = ticket or uuid4().hex
        self.waiting.append(ticket)
        return ticket

    def position(self, ticket):
        try:
            return self.waiting.index(ticket) + 1
        except ValueError:
            return None

    def snapshot(self):
        depth = len(self.waiting)
        waves = (depth + self.capacity - 1) // self.capacity
        return {
            "capacity": self.capacity,
            "active_inferences": self.active,
            "queue_depth": depth,
            "estimated_wait_seconds": (
                round(waves * self.average_seconds, 2) if self.average_seconds is not None else None
            ),
        }

    async def discard(self, ticket):
        async with self._condition:
            if ticket in self.waiting:
                self.waiting.remove(ticket)
                self._condition.notify_all()

    @asynccontextmanager
    async def slot(self, ticket=None):
        ticket = ticket or self.register()
        try:
            async with self._condition:
                await self._condition.wait_for(
                    lambda: self.active < self.capacity and self.waiting[0] == ticket,
                )
                self.waiting.popleft()
                self.active += 1
                self._condition.notify_all()
        except BaseException:
            await self.discard(ticket)
            raise

        started = time.monotonic()
        try:
            yield
        finally:
            async with self._condition:
                self.active -= 1
                elapsed = time.monotonic() - started
                previous = self.average_seconds
                self.average_seconds = elapsed if previous is None else 0.8 * previous + 0.2 * elapsed
                self._condition.notify_all()
