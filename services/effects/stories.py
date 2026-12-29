"""Workspace-private photo stories. A revision names one immutable agreed edit."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import uuid
from pathlib import Path

from filelock import FileLock, Timeout

from config.settings import get_settings
from layers.L3_visual.providers import registry
from services.accounts import usage
from services.accounts.context import current_workspace, owned
from services.ecom import library
from services.effects import jobs, snap_trip as tpl, story_kling as provider, story_media as media
from services.generation.gate import get_generation_queue

log = logging.getLogger(__name__)
ID = re.compile(r"st_[a-f0-9]{16}\Z")
KIND = "photo_story"
ROOT = "/api/v1/web/effects/stories"
LABELS = {**{f"ref{i}": row[0]+"定妆图" for i, row in enumerate(tpl.SCENES)},
          "trial": "12 秒试片", "A": "前段 11 秒", "B": "后段 19 秒"}
_tasks = set()


def folder(key):
    return library._dir("photo-stories", key, ID)


def load(key):
    state = library._read(folder(key)/"job.json")
    if not state or not owned(state):
        raise library.LibraryNotFound(key)
    tpl.upgrade(state["lines"])
    if "voice" not in state:
        state["voice"] = "en"
        # Legacy English jobs used [spoken text, reference files] and no subtitles on trials.
        for part in state["parts"].values():
            part["inputs"].append("en")
        if (state.get("example") and "trial" not in state["parts"]
                and state["refs"] == [f"ref{i}.jpg" for i in range(5)]):
            v = state["versions"][0]
            state["parts"]["trial"] = dict(file=v["video"], synced=True, inputs=[tpl.speech(v["lines"], "trial"), state["refs"][:], "en"])
    return state


def store(s, **changes):
    s.update(changes, updated_at=library._now(), revision=s["revision"]+1)
    library._write(folder(s["id"])/"job.json", s)


def create(image, voice="en", mode="both"):
    data = jobs._crop(*image, "9:16")
    key = "st_"+uuid.uuid4().hex[:16]
    root = folder(key)
    root.mkdir(mode=0o700)
    (root/"source.jpg").write_bytes(data)
    state = dict(id=key, workspace_id=current_workspace(), created_at=library._now(), revision=0,
                 refs=[None]*5, lines=tpl.defaults(), voice=voice, mode=mode, parts={}, versions=[], spent=0,
                 active=None, status="草稿", error="", warnings={}, approved=False)
    store(state)
    return state


def _lock(key):
    return FileLock(str(folder(key)/"job.lock"), timeout=0, thread_local=False)


def _editable(key, revision):
    s = load(key)
    if revision != s["revision"]:
        raise ValueError("当前版本已更新，请刷新后再操作。")
    if s["active"]:
        raise ValueError("上次任务仍待核对，请先取回原任务。")
    return s


def _switch_voice(s, lines, voice):
    bank = s.setdefault("takes", {})
    timing_keys = ("start", "end", "advance")
    bank[s["voice"]] = dict(parts=s["parts"], warnings=s["warnings"],
                            timing=[{k: line[k] for k in timing_keys} for line in s["lines"]])
    prior = bank.pop(voice, {})
    s.update(voice=voice, parts=prior.get("parts", {}), warnings=prior.get("warnings", {}))
    for line, timing in zip(lines, prior.get("timing", tpl.defaults()), strict=True):
        line.update({k: timing[k] for k in timing_keys})


def edit(key, revision, lines, mode, approved, voice=None):
    with _lock(key):
        s = _editable(key, revision)
        if voice and voice != s["voice"]:
            _switch_voice(s, lines, voice)
        tpl.check(lines, s["voice"], mode)
        if approved and not all(s["refs"]):
            raise ValueError("请先完成五张定妆图")
        store(s, lines=lines, mode=mode, approved=approved, error="", status="已保存")
        return public(s)


def delete(key, revision):
    with _lock(key):
        _editable(key, revision)
        path = folder(key)
        (path/"job.json").unlink()
    shutil.rmtree(path)


def _signature(s, part):
    return [tpl.speech(s["lines"], part, s["voice"]), [s["refs"][i] for i in tpl.REFS[part]], s["voice"]]


def needs(s, part):
    return s["parts"].get(part, {}).get("inputs") != _signature(s, part)


def options(s):
    if s["active"]:
        return {}
    refs = s["refs"]
    plans = {"portrait": ["ref0"]}
    if refs[0]:
        plans["looks"] = [f"ref{i}" for i in range(1, 5) if not refs[i]]
        for i in range(1, 5):
            if refs[i]:
                plans[f"ref{i}"] = [f"ref{i}"]
    if s["approved"] and all(refs):
        dirty = [p for p in "AB" if needs(s, p)]
        plans.update(trial=["trial"] if needs(s, "trial") else [], full=dirty)
        if not plans["trial"]:
            plans["redoTrial"] = ["trial"]
        for p in "AB":
            if not dirty and p in s["parts"]:
                plans["redo"+p] = [p]
    return {k: quote(v) for k, v in plans.items() if v or k in ("full", "trial")}


def quote(units):
    rows = []
    for u in units:
        price = (registry.estimate_cost("kling4_flash", tpl.LENGTH[u]) if u in tpl.LENGTH
                 else float(get_settings().kling_image40_cny))
        if round(price, 2) <= 0:
            raise ValueError("未配置有效价格")
        rows.append(dict(unit=u, label=LABELS[u], cny=round(price, 2)))
    return dict(rows=rows, total=round(sum(r["cny"] for r in rows), 2),
                available=all(provider.account(r["unit"] not in tpl.LENGTH) is not None for r in rows))


def _url(s, name):
    return f"{ROOT}/{s['id']}/files/{name}" if name else ""


def _running(key):
    try:
        with _lock(key):
            return False
    except Timeout:
        return True


def public(s, brief=False):
    active = s["active"]
    running = bool(active and _running(s["id"]))
    result = {k: s[k] for k in ("id", "revision", "updated_at", "spent", "status", "error")}
    result.update(running=running, source=_url(s, "source.jpg"), cover=_url(s, s["refs"][0] or "source.jpg"))
    if s.get("example"):
        result.update(example=_url(s, s["versions"][1]["video"]), short=_url(s, s["versions"][0]["video"]),
                      stills=[_url(s, n) for n in s["refs"][1:4] if n])
    if brief:
        return result
    pending = active and not running
    result.update(approved=s["approved"], voice=s["voice"], mode=s["mode"], review=_url(s,s.get("review")), lines=s["lines"], refs=[_url(s, n) for n in s["refs"]],
                  plans=options(s), trial=tpl.speech(s["lines"], "trial", s["voice"]),
                  resume=bool(pending and active["phase"] != "sending"),
                  uncertain=bool(pending and active["phase"] == "sending"),
                  held=active["total"] if active else 0,
                  warnings=sum([s["warnings"].get(u, []) for u in "AB"], []), trial_warnings=s["warnings"].get("trial", []),
                  parts={k: _url(s, d["file"]) for k, d in s["parts"].items()},
                  versions=[dict(video=_url(s, v["video"]), srt=_url(s, v.get("srt")), kind=v["kind"],
                                 created=v["created"], voice=v.get("voice", "en"), warnings=v.get("warnings", []),
                                 mode="off" if v["kind"] == "trial" and "voice" not in v else v["mode"]) for v in reversed(s["versions"])])
    return result


def listing():
    states = []
    for root in library._root("photo-stories").iterdir():
        if ID.fullmatch(root.name):
            try:
                states.append(public(load(root.name), True))
            except library.LibraryNotFound:
                pass
    return sorted(states, key=lambda s: s["updated_at"], reverse=True)


def asset(key, name):
    s = load(key)
    names = {"source.jpg", *s["refs"], *(v["file"] for v in s["parts"].values())}
    if s.get("review"):
        names.add(s["review"])
    for version in s["versions"]:
        names.update((version["video"], version.get("srt")))
    if name not in names or not (folder(key)/name).is_file():
        raise library.LibraryNotFound(key)
    return folder(key)/name


async def start(key, revision, action, units, agreed, consent):
    load(key)
    lock = _lock(key)
    lock.acquire()
    try:
        s = load(key)
        if s["revision"] != revision:
            raise ValueError("版本已变化，请刷新，未重复提交。")
        if action == "resume":
            if not s["active"] or s["active"]["phase"] == "sending":
                raise ValueError("无法自动核对，请查看供应商订单。")
        else:
            q = options(s).get(action)
            if not q or units != [r["unit"] for r in q["rows"]] or agreed != q["total"]:
                raise ValueError("制作内容或费用已变化，请重新确认。")
            if not q["available"] or (units and not consent):
                raise ValueError("请检查可灵配置和素材授权。")
            if action in ("trial", "redoTrial", "full", "redoA", "redoB"):
                tpl.check(s["lines"], s["voice"], s["mode"])
                if action in ("trial", "redoTrial"):
                    tpl.prompt(s["lines"], "trial", s["voice"])
            ref = "ps_"+uuid.uuid4().hex[:20]
            active = dict(action=action, ref=ref, total=agreed, cost=0, phase="reserved", rows=q["rows"])
            store(s, active=active, error="", status="正在核对额度")
            if agreed:
                try:
                    await usage.reserve(KIND, ref, agreed, title="响指旅行 · "+"、".join(r["label"] for r in q["rows"]))
                except Exception:
                    store(s, active=None, status="未提交")
                    raise
        store(s, status="等待制作", error="")
        task = asyncio.create_task(_run(s, lock, action == "resume"))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    except BaseException:
        lock.release()
        raise
    return public(s)


def _version(s, name, kind):
    warnings = [w for u in (["trial"] if kind == "trial" else "AB") for w in s["warnings"].get(u, [])]
    v = dict(video=name, kind=kind, created=library._now(), lines=s["lines"], mode=s["mode"],
             voice=s["voice"], warnings=warnings, srt=Path(name).with_suffix(".srt").name)
    s["versions"].append(v)


async def _unit(s, row, root):
    a = s["active"]
    u = row["unit"]
    image = u not in tpl.LENGTH
    auth = provider.account(image)
    if not auth:
        raise ValueError("可灵账户未配置")
    if a["phase"] == "reserved":
        path, payload = await asyncio.to_thread(tpl.payload, root, s, u)
        a.update(phase="sending", file=f"{u}_{uuid.uuid4().hex[:12]}"+(".jpg" if image else ".mp4"))
        store(s, status="正在提交 · "+LABELS[u])
        task_id = await provider.submit(auth, path, payload)
        a.update(phase="poll", task_id=task_id)
        store(s, status="正在生成 · "+LABELS[u])
    target = root/a["file"]
    if a["phase"] == "poll":
        await provider.collect(auth, a["task_id"], target, "image" if image else "video")
        a.update(phase="downloaded", cost=round(a["cost"]+row["cny"], 2))
    store(s, status="检查素材 · "+LABELS[u])
    if image:
        data = await asyncio.to_thread(jobs._crop, "定妆图", target.read_bytes(), "9:16")
        target.write_bytes(data)
        if u == "ref0":
            s["refs"] = [None]*5
        s["refs"][int(u[-1])] = target.name
        s["approved"] = False
    else:
        await asyncio.to_thread(media.verify, target, u)
        if u != "trial":
            store(s, status="逐句检查对白与嘴唇 · "+LABELS[u])
            aligned = [line.copy() for line in s["lines"]]
            s["warnings"][u] = await asyncio.to_thread(media.align, target, u, aligned, s["voice"])
            s["lines"] = aligned
        s["parts"][u] = dict(file=target.name, inputs=_signature(s, u))
    a.update(phase="reserved", task_id=None)
    a["rows"].pop(0)
    store(s, status=LABELS[u]+"已完成")


async def _run(s, lock, resume):
    a, root = s["active"], folder(s["id"])
    error = ""
    try:
        try:
            async with get_generation_queue().slot("photo_story:"+s["id"], s["workspace_id"], "响指旅行"):
                # Recovery may only collect an existing task. Never POST another unit here.
                if resume:
                    if a["phase"] in ("poll", "downloaded"):
                        await _unit(s, a["rows"][0], root)
                    if a["rows"]:
                        error = "已核对本次进度。未完成部分请重新查看报价。"
                else:
                    while a["rows"]:
                        await _unit(s, a["rows"][0], root)
                if not error and a["action"] in ("trial", "redoTrial"):
                    a.update(phase="render")
                    store(s, status="检查试片口型")
                    out = root/(a["ref"]+".mp4")
                    raw = root/s["parts"]["trial"]["file"]
                    s["warnings"]["trial"] = await asyncio.to_thread(
                        media.trial, raw, out, tpl.trial_lines(s["lines"]), s["voice"], s["mode"],
                        s["parts"]["trial"].get("synced", False))
                    _version(s, out.name, "trial")
                    s.pop("review", None)
                if not error and a["action"] in ("full", "redoA", "redoB"):
                    a.update(phase="render")
                    store(s, status="合成画面、原声与字幕")
                    out = root/(a["ref"]+".mp4")
                    paths = [root/s["parts"][k]["file"] for k in "AB"]
                    await asyncio.to_thread(media.render, paths, s["lines"], s["mode"], out, s["voice"])
                    _version(s, out.name, "full")
                    s.pop("review", None)
        except media.WrongLanguage:
            # The provider has already delivered a chargeable clip. Never continue the batch.
            if a["action"] in ("trial", "redoTrial"):
                s["review"] = s["parts"].pop("trial")["file"]
            else:
                s["review"] = a["file"]
            error = "检测到口播语言或内容可能不符。已暂停后续制作，请先试听原片。已生成的片段仍计费，不自动重拍。"
        except provider.Rejected as exc:
            error = str(exc)
        except Exception as exc:
            log.warning("photo story %s phase=%s exception=%s", s["id"], a["phase"], type(exc).__name__)
            if a["phase"] in ("poll", "sending"):
                store(s, status="待核对", error="已提交，点击取回结果，不会重复下单。" if a["phase"] == "poll"
                      else "未收到任务编号，请先核对可灵订单。系统已停止，避免重复扣费。")
                return
            error = ("合成失败，原片已保留，可免费重新合成。" if a["phase"] == "render"
                     else "素材检查或处理失败，请检查已完成部分。")
        if a["total"]:
            await usage.settle(KIND, a["ref"], a["cost"])
        store(s, spent=round(s["spent"]+a["cost"], 2), active=None,
              status="待处理" if error else "已完成", error=error)
    finally:
        lock.release()
