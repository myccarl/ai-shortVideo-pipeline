import asyncio

import pytest

from layers.L3_visual.providers.base import ProviderPendingError
from services.accounts import usage
from services.generation import scene_budget as budget, scene_render as render
from services.generation.gate import get_generation_queue
from tests.scene_jobs import PID, job, quotes, reserve, sample_media  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

pytestmark = pytest.mark.asyncio


async def execute(job, mode="whole_scene"):
    row, ticket = await reserve(job, mode)
    await render.run(row, ticket)
    return await budget.get(PID, row.id)


async def test_partial_failure_and_no_extra_purchase(job, monkeypatch):
    real = render.download
    calls = []

    async def fail_second(row, action, *args):
        calls.append(action["step"])
        if len(calls) == 2:
            raise OSError("download")
        return await real(row, action, *args)

    monkeypatch.setattr(render, "download", fail_second)
    order = await execute(job, "per_shot")
    assert calls == [0, 1] and order["status"] == "failed"
    assert order["settled_cny"] == 5.09 and order["released_cny"] == 0.25
    assert order["actions"][0]["media"]["asset_id"]
    assert order["actions"][2]["state"] == "returned"
    assert order["actions"][3]["state"] == "released"
    assert (await usage.summary())["spent_cny"] == 5.09


@pytest.mark.parametrize("value", [None, 8.0])
async def test_unknown_or_overrun(job, monkeypatch, value):
    async def reported(*args):
        return value

    monkeypatch.setattr(render, "poll", reported)
    order = await execute(job)
    assert order["status"] == order["billing_status"] == "unverified"
    assert order["settled_cny"] == (0 if value is None else 4.84)
    assert order["unverified_cny"] == (4.84 if value is None else 0)
    assert order["actions"][1]["state"] == "released"
    assert (await usage.summary())["spent_cny"] == 4.84


async def test_task_saved_before_poll_resume_only_by_id(job, monkeypatch):
    original = render.poll
    calls = []

    async def pause(row, action):
        snapshot = await budget.get(PID, row.id)
        assert snapshot["actions"][0]["task_id"] == action["task_id"]
        calls.append(action["task_id"])
        raise ProviderPendingError()

    monkeypatch.setattr(render, "poll", pause)
    result = await execute(job)
    assert result["status"] == "pending" and len(calls) == 1
    base_submit = render.submit

    def submit(row, action, *args):
        assert action["kind"] != "video"
        return base_submit(row, action, *args)

    monkeypatch.setattr(render, "submit", submit)
    monkeypatch.setattr(render, "poll", original)
    await render.recover()
    done = await budget.get(PID, result["order_id"])
    assert done["status"] == "completed" and done["actions"][0]["task_id"] == calls[0]
    await render.recover()
    assert done == await budget.get(PID, result["order_id"])


async def test_process_stopped_between_submit_and_id_never_rebuys(job, monkeypatch):
    def lost(*args):
        raise asyncio.CancelledError()

    monkeypatch.setattr(render, "submit", lost)
    row, ticket = await reserve(job, "whole_scene")
    with pytest.raises(asyncio.CancelledError):
        await render.run(row, ticket)
    await render.recover()
    result = await budget.get(PID, row.id)
    assert result["status"] == "unverified" and result["unverified_cny"] == 4.84
    assert not get_generation_queue().holds(PID)


async def test_waiting_cancel_releases_slot_and_hold(job):
    queue = get_generation_queue()
    queue.configure(capacity=1)
    async with queue.slot("other"):
        row, ticket = await reserve(job)
        task = asyncio.create_task(render.run(row, ticket))
        await asyncio.sleep(0)
        assert queue.status(PID)["state"] == "waiting"
        cancelled = await render.cancel(PID, row.id)
        await asyncio.gather(task, return_exceptions=True)
        assert cancelled["released_cny"] == 5.34 and not queue.holds(PID)


async def test_disabled_in_queue_releases(job, monkeypatch):
    row, ticket = await reserve(job)
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "0")
    await render.run(row, ticket)
    assert (await budget.get(PID, row.id))["settled_cny"] == 0


async def test_short_return_preview_is_not_selectable(job, monkeypatch, sample_media):
    import shutil
    from services.generation import scene_store

    async def short(row, *args):
        path = render.folder(row) / "short.mp4"
        shutil.copyfile(sample_media / "shot.mp4", path)
        return path

    monkeypatch.setattr(render, "download", short)
    done = await execute(job)
    assert done["status"] == "preview_only" and done["previews"][0]["measured"] == 4
    assert done["released_cny"] == 0.25
    with pytest.raises(scene_store.Conflict):
        await render.select_candidate(
            PID, job["bid"], render.Select(order_id=done["order_id"], revision=2, request_id="short")
        )


async def test_switch_sibling_versions_without_another_charge(job):
    from tests.scene_jobs import ROOT

    path = f"{ROOT}/branches/{job['bid']}"
    a = await execute(job)
    b = await execute(job, "per_shot")
    costs = await usage.summary()
    assert a["actions"][0]["frame_hash"] == b["actions"][0]["frame_hash"]
    for rev, item in enumerate([a, b, a, b], 2):
        picked = await render.select_candidate(
            PID, job["bid"], render.Select(order_id=item["order_id"], revision=rev, request_id=str(rev))
        )
        assert picked["results"][job["sid"]]["id"] == item["result"]["id"]
    assert (await usage.summary()) == costs
    assert len((await job["client"].get(path + "/renders")).json()["orders"]) == 2


async def test_cancel_pending_then_query_receipt(job, monkeypatch):
    original = render.poll

    async def pending(*args):
        raise ProviderPendingError()

    monkeypatch.setattr(render, "poll", pending)
    item = await execute(job)
    await render.cancel(PID, item["order_id"])
    monkeypatch.setattr(render, "poll", original)
    await render.run(*await render.resume(PID, item["order_id"]))
    done = await budget.get(PID, item["order_id"])
    assert done["status"] == "cancelled" and done["settled_cny"] == 4.84
    assert done["released_cny"] == 0.25 and done["sequence"] > item["sequence"]


async def test_requote_whole_and_tail_dependent_scene(job):
    from services.generation import scene_store as store, scene_graph as sg
    from tests.scene_jobs import order

    bid = job["bid"]
    first, last = job["doc"]["scenes"]
    await store.command(
        PID,
        bid,
        sg.Command(action="link", scene_id=last["id"], source_id=first["id"], revision=2, request_id="link"),
    )
    opts = budget.Options(revision=3, scope="new")
    q = (await budget.preview(PID, bid, first["id"], opts))["whole_scene"]
    a = await order(job["client"], bid, q)
    selected = await render.select_candidate(
        PID, bid, render.Select(order_id=a["order_id"], revision=3, request_id="choose")
    )
    assert "shot:" + last["members"][0] in selected["planned"]
    opts = budget.Options(revision=4)
    refresh = await budget.preview(PID, bid, first["id"], opts)
    assert refresh["whole_scene"]["total_cny"] == refresh["per_shot"]["total_cny"] == 0
    q = await budget.preview(PID, bid, last["id"], opts)
    assert "unavailable" in q["whole_scene"]
    assert q["per_shot"]["steps"][0]["source"] == "tail"
    tail = await order(job["client"], bid, q["per_shot"])
    assert tail["actions"][0]["input_source"] == a["result"]["tail"]
    assert tail["status"] == "completed"
    assert (await budget.preview(PID, bid, None, opts))["compose"]["affordable"] is False


async def test_shared_generated_frame_across_branches(job, sample_media):
    from services.generation import scene_store as store
    from tests.scene_jobs import seed, body

    pid = "FRESH"
    base = await seed(job["session_factory"], job["output_dir"], sample_media, pid, fresh=True)
    sid = base["scenes"][0]["id"]
    a, b = [
        (
            await store.create(
                pid, store.CreateBranch(parent_id=base["branch_id"], revision=2, name=name, request_id=name)
            )
        )["branch_id"]
        for name in ["A", "B"]
    ]
    opts = budget.Options(revision=1, scope="new")
    q = await budget.preview(pid, a, sid, opts)
    assert q["combined"]["shared_cny"] > 0
    row, ticket = await budget.reserve(pid, a, budget.Confirm(**body(q["per_shot"])))
    await render.run(row, ticket)
    shot = await budget.get(pid, row.id)
    assert shot["status"] == "completed"
    other = (await budget.preview(pid, b, sid, opts))["whole_scene"]
    assert other["steps"][0]["source"] == "shared" and other["breakdown_cny"]["image"] == 0
    row, ticket = await budget.reserve(pid, b, budget.Confirm(**body(other)))
    await render.run(row, ticket)
    whole = await budget.get(pid, row.id)
    assert whole["status"] == "completed"
    assert whole["actions"][0]["frame_hash"] == shot["actions"][2]["frame_hash"]
    assert whole["settled_cny"] + shot["settled_cny"] == pytest.approx(q["combined"]["total_cny"])
    with pytest.raises(LookupError):
        await render.select_candidate(pid, a, render.Select(order_id=row.id, revision=1, request_id="wrong"))
