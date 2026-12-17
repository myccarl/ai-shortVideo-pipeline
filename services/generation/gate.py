"""Generation queue shared by every channel (web projects, e-commerce jobs, Feishu).

Video generation is slow and costly, so it runs through one in-process queue:

- at most ``generation_concurrency`` runs at once across all customers;
- at most ``generation_per_workspace`` of them from the same workspace, so one
  customer with many projects cannot hold every slot (their extra runs wait while
  other customers' runs go ahead);
- otherwise first come, first served; a waiting caller can ask how many are ahead.

Each run has a key (a web project, an e-commerce job, a Feishu chat). A key holds at
most one ticket, queued or running: a second request for the same project is refused
(``QueueBusy``) instead of racing the first on the same state. Quick steps that only
need that per-key exclusion (``uses_slot=False``) start at once without a slot.

A request reserves its key synchronously (``claim``) and its background task then
joins the line (``run``). Until the task joins, the reservation holds the key but no
slot, and if the task never comes (say the client went away before the response was
sent, so background tasks were skipped) the reservation lapses after
``RESERVATION_TTL_SEC``: a lost task can never block the queue for good.

The queue lives in this process: after a restart, queued and running work is
reported as interrupted by the callers' own recovery.
"""
from __future__ import annotations

import asyncio
import itertools
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

BUSY_MESSAGE = "这个项目已有任务在排队或进行中，请稍候"
DEFAULT_WORKSPACE = "default"
RESERVATION_TTL_SEC = 60.0


class QueueBusy(Exception):
    """The key already has a queued or running ticket."""


@dataclass
class Ticket:
    key: str
    workspace: str
    label: str = ""
    uses_slot: bool = True
    seq: int = 0
    enqueued_at: float = field(default_factory=time.time)
    started_at: float | None = None
    attached: bool = False  # its work has called ``run`` (until then it holds no slot)


class GenerationQueue:
    def __init__(self, capacity: int | None = None, per_workspace: int | None = None) -> None:
        self._capacity = capacity
        self._per_workspace = per_workspace
        self._waiting: list[Ticket] = []
        self._running: list[Ticket] = []
        self._held: dict[str, Ticket] = {}
        self._cond = asyncio.Condition()
        self._seq = itertools.count(1)

    # ── limits (from settings unless fixed) ──

    @property
    def capacity(self) -> int:
        if self._capacity is not None:
            return max(1, self._capacity)
        from config.settings import get_settings

        return max(1, int(getattr(get_settings(), "generation_concurrency", 2) or 1))

    @property
    def per_workspace(self) -> int:
        if self._per_workspace is not None:
            return max(1, self._per_workspace)
        from config.settings import get_settings

        return max(1, int(getattr(get_settings(), "generation_per_workspace", 1) or 1))

    def configure(self, capacity: int | None = None, per_workspace: int | None = None) -> None:
        """Fix the limits (tests); ``None`` goes back to the settings."""
        self._capacity = capacity
        self._per_workspace = per_workspace

    # ── claiming ──

    def holds(self, key: str) -> bool:
        self._purge()
        return key in self._held

    def check(self, key: str) -> None:
        if self.holds(key):
            raise QueueBusy(key)

    def claim(self, key: str, workspace: str | None = None, label: str = "", *, uses_slot: bool = True) -> Ticket:
        """Reserve the key now, synchronously, so two requests cannot both pass;
        the work then waits for its turn in ``run``."""
        self.check(key)
        ticket = Ticket(
            key=key,
            workspace=workspace or DEFAULT_WORKSPACE,
            label=label,
            uses_slot=uses_slot,
            seq=next(self._seq),
        )
        self._held[key] = ticket
        if uses_slot:
            self._waiting.append(ticket)
        else:
            ticket.started_at = time.time()
            ticket.attached = True
        return ticket

    def drop(self, ticket: Ticket) -> None:
        """Give up a claimed ticket that will never run (the caller failed before starting it)."""
        self._finish(ticket)
        try:
            asyncio.get_running_loop().create_task(self._wake())
        except RuntimeError:  # no loop running: nobody can be waiting
            pass

    @asynccontextmanager
    async def run(
        self, ticket: Ticket, on_wait: Callable[[dict], Awaitable[object]] | None = None
    ) -> AsyncIterator[Ticket]:
        """Wait for the ticket's turn, hold its slot while the body runs, then free it.
        ``on_wait`` is awaited once with ``status()`` if the ticket has to wait."""
        try:
            ticket.attached = True
            if ticket.uses_slot:
                if self._held.get(ticket.key) is not ticket:  # its reservation lapsed: line up again
                    self.check(ticket.key)
                    self._held[ticket.key] = ticket
                    self._waiting.append(ticket)
                self._admit()
                if ticket.started_at is None and on_wait is not None:
                    await on_wait(self.status(ticket.key) or {})
                async with self._cond:
                    await self._cond.wait_for(lambda: ticket.started_at is not None)
            yield ticket
        finally:
            self._finish(ticket)
            await self._wake()

    @asynccontextmanager
    async def slot(
        self,
        key: str,
        workspace: str | None = None,
        label: str = "",
        *,
        uses_slot: bool = True,
        on_wait: Callable[[dict], Awaitable[object]] | None = None,
    ) -> AsyncIterator[Ticket]:
        """``claim`` + ``run`` in one step, for callers that start right away."""
        ticket = self.claim(key, workspace, label, uses_slot=uses_slot)
        async with self.run(ticket, on_wait) as t:
            yield t

    # ── reading ──

    def status(self, key: str) -> dict | None:
        """Where the key's ticket stands, e.g. ``{"state": "waiting", "ahead": 2}``; ``None`` if absent."""
        self._purge()
        ticket = self._held.get(key)
        if ticket is None:
            return None
        if ticket.started_at is not None or (not ticket.attached and self._fits(ticket)):
            # (a reservation whose task is about to join and would start at once counts as running)
            return {"state": "running", "ahead": 0, "running": len(self._running), "capacity": self.capacity}
        ahead = sum(1 for t in self._waiting if t.seq < ticket.seq)
        return {"state": "waiting", "ahead": ahead, "running": len(self._running), "capacity": self.capacity}

    def snapshot(self) -> dict:
        def item(t: Ticket) -> dict:
            return {"key": t.key, "workspace": t.workspace, "label": t.label, "enqueued_at": t.enqueued_at}

        return {
            "capacity": self.capacity,
            "per_workspace": self.per_workspace,
            "running": [item(t) for t in self._running],
            "waiting": [item(t) for t in self._waiting],
        }

    # ── internals ──

    def _share(self, workspace: str) -> int:
        return sum(1 for t in self._running if t.workspace == workspace)

    def _fits(self, ticket: Ticket) -> bool:
        return len(self._running) < self.capacity and self._share(ticket.workspace) < self.per_workspace

    def _purge(self) -> None:
        cutoff = time.time() - RESERVATION_TTL_SEC
        for ticket in [t for t in self._held.values() if not t.attached and t.enqueued_at < cutoff]:
            self._finish(ticket)

    def _admit(self) -> None:
        cap, limit = self.capacity, self.per_workspace
        per_ws: dict[str, int] = {}
        for t in self._running:
            per_ws[t.workspace] = per_ws.get(t.workspace, 0) + 1
        for ticket in list(self._waiting):
            if len(self._running) >= cap:
                break
            if not ticket.attached:
                continue  # reserved, but its task has not joined yet
            if per_ws.get(ticket.workspace, 0) >= limit:
                continue  # this customer is at their share; later customers go first
            self._waiting.remove(ticket)
            self._running.append(ticket)
            ticket.started_at = time.time()
            per_ws[ticket.workspace] = per_ws.get(ticket.workspace, 0) + 1

    def _finish(self, ticket: Ticket) -> None:
        if self._held.get(ticket.key) is ticket:
            del self._held[ticket.key]
        if ticket in self._waiting:
            self._waiting.remove(ticket)
        if ticket in self._running:
            self._running.remove(ticket)
        self._admit()

    async def _wake(self) -> None:
        async with self._cond:
            self._cond.notify_all()


_queue = GenerationQueue()


def get_generation_queue() -> GenerationQueue:
    """Return the process-wide generation queue."""
    return _queue
