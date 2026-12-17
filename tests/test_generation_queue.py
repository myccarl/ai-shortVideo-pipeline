"""The shared generation queue: capacity, per-customer share, order, exclusion per key."""
import asyncio

import pytest

from services.generation.gate import GenerationQueue, QueueBusy


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_runs_up_to_capacity_then_queues_in_order():
    q = GenerationQueue(capacity=2, per_workspace=5)
    started: list[str] = []
    gates = {k: asyncio.Event() for k in "abcd"}

    async def work(key):
        async with q.slot(key, "ws"):
            started.append(key)
            await gates[key].wait()

    tasks = [asyncio.create_task(work(k)) for k in "abcd"]
    await _settle()
    assert started == ["a", "b"]
    assert q.status("a")["state"] == "running"
    assert q.status("c") == {"state": "waiting", "ahead": 0, "running": 2, "capacity": 2}
    assert q.status("d")["ahead"] == 1

    gates["b"].set()
    await _settle()
    assert started == ["a", "b", "c"]
    assert q.status("d")["ahead"] == 0

    for g in gates.values():
        g.set()
    await asyncio.gather(*tasks)
    assert started == ["a", "b", "c", "d"]
    assert q.status("a") is None
    assert q.snapshot()["running"] == [] and q.snapshot()["waiting"] == []


async def _hold(q, key, ws, gate, started):
    async with q.slot(key, ws):
        started.append(key)
        await gate.wait()


@pytest.mark.asyncio
async def test_one_customer_cannot_take_every_slot():
    q = GenerationQueue(capacity=2, per_workspace=1)
    gate, started = asyncio.Event(), []
    tasks = [asyncio.create_task(_hold(q, k, ws, gate, started)) for k, ws in (("a1", "alice"), ("a2", "alice"), ("b1", "bob"))]
    await _settle()
    # alice's second run waits even with a slot free; bob, who came later, goes first
    assert started == ["a1", "b1"]
    assert q.status("a2")["state"] == "waiting"
    gate.set()
    await asyncio.gather(*tasks)
    assert started == ["a1", "b1", "a2"]


@pytest.mark.asyncio
async def test_reservation_holds_the_key_but_no_slot_and_lapses(monkeypatch):
    from services.generation import gate as gate_mod

    q = GenerationQueue(capacity=1, per_workspace=1)
    lost = q.claim("lost", "ws")  # its background task never comes
    assert q.holds("lost")
    async with q.slot("other", "ws"):  # the reservation does not take the only slot
        assert q.status("other")["state"] == "running"

    monkeypatch.setattr(gate_mod, "RESERVATION_TTL_SEC", 0.0)
    lost.enqueued_at -= 1
    assert not q.holds("lost")
    q.claim("lost", "ws")


@pytest.mark.asyncio
async def test_waiting_run_is_told_its_place_once():
    q = GenerationQueue(capacity=1, per_workspace=5)
    notices: list[dict] = []

    async def notice(st):
        notices.append(st)

    gate, started = asyncio.Event(), []
    first = asyncio.create_task(_hold(q, "first", "ws", gate, started))
    await _settle()
    ticket = q.claim("second", "ws")
    assert q.status("second")["state"] == "waiting"

    async def second():
        async with q.run(ticket, notice):
            started.append("second")

    task = asyncio.create_task(second())
    await _settle()
    assert notices == [{"state": "waiting", "ahead": 0, "running": 1, "capacity": 1}]
    gate.set()
    await asyncio.gather(first, task)
    assert started == ["first", "second"] and len(notices) == 1

    async with q.slot("free", "ws", on_wait=notice):  # nothing to wait for: no notice
        pass
    assert len(notices) == 1


@pytest.mark.asyncio
async def test_same_key_is_refused_until_its_run_ends():
    q = GenerationQueue(capacity=1, per_workspace=1)
    async with q.slot("p1", "ws"):
        assert q.holds("p1")
        with pytest.raises(QueueBusy):
            q.claim("p1", "ws")
        with pytest.raises(QueueBusy):
            q.check("p1")
    assert not q.holds("p1")
    q.check("p1")


@pytest.mark.asyncio
async def test_exclusive_step_needs_no_slot():
    q = GenerationQueue(capacity=1, per_workspace=1)
    # p1 starts at once although "other" holds the only slot
    async with q.slot("other", "ws"), q.slot("p1", "ws", uses_slot=False):
        assert q.status("p1")["state"] == "running"
        assert len(q.snapshot()["running"]) == 1


@pytest.mark.asyncio
async def test_cancelled_waiter_leaves_the_queue():
    q = GenerationQueue(capacity=1, per_workspace=1)
    gate, started = asyncio.Event(), []
    first = asyncio.create_task(_hold(q, "first", "ws", gate, started))
    await _settle()

    async def wait_turn():
        async with q.slot("second", "ws"):
            pass

    task = asyncio.create_task(wait_turn())
    await _settle()
    assert q.status("second")["state"] == "waiting"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not q.holds("second")

    gate.set()
    await first
    async with q.slot("third", "ws"):
        assert q.status("third")["state"] == "running"


@pytest.mark.asyncio
async def test_failed_run_frees_its_slot():
    q = GenerationQueue(capacity=1, per_workspace=1)
    with pytest.raises(RuntimeError):
        async with q.slot("p1", "ws"):
            raise RuntimeError("provider down")
    async with q.slot("p2", "ws"):
        assert q.status("p2")["state"] == "running"


def test_limits_come_from_settings(monkeypatch):
    from config.settings import get_settings

    monkeypatch.setattr(get_settings(), "generation_concurrency", 3)
    monkeypatch.setattr(get_settings(), "generation_per_workspace", 2)
    q = GenerationQueue()
    assert (q.capacity, q.per_workspace) == (3, 2)
    q.configure(capacity=1)
    assert q.capacity == 1
