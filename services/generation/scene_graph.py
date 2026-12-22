"""Pure scene editing. Clip numbers are display metadata, never dependency keys."""
from __future__ import annotations

from copy import deepcopy
from difflib import SequenceMatcher
from graphlib import CycleError, TopologicalSorter
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from layers.L3_visual.scene_contract import Identifier, fingerprint
from services.generation import graph


def new_id() -> str:
    return uuid4().hex


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^\S+$")
    revision: int = Field(ge=1)
    action: Literal["split", "merge", "rename", "reorder", "edit", "select", "link", "frame", "undo"]
    scene_id: Identifier | None = None
    shot_id: Identifier | None = None
    source_id: Identifier | None = None
    frame_id: Identifier | None = None
    name: str | None = Field(None, max_length=80)
    order: list[Identifier] | None = None
    visual: str | None = Field(None, max_length=2500)
    narration: str | None = Field(None, max_length=5000)
    version: int | None = Field(None, ge=1)
    confirm: bool = False

    @model_validator(mode="after")
    def check_args(self):
        fields = self.model_fields_set - {"action", "revision", "request_id"}
        allowed = {
            "split": {"scene_id", "shot_id"}, "merge": {"scene_id", "source_id", "confirm"},
            "rename": {"scene_id", "name"}, "reorder": {"order"}, "undo": set(),
            "edit": {"shot_id", "visual", "narration"}, "select": {"shot_id", "version"},
            "link": {"scene_id", "source_id"}, "frame": {"shot_id", "frame_id"},
        }[self.action]
        if fields - allowed:
            raise ValueError("操作包含冲突或无效参数")
        return self


def scene(members: list[str], name: str) -> dict:
    return {"id": new_id(), "members": members, "name": name, "whole": None}


def suggestion(shots: dict, members: list[str]) -> dict:
    """Hints never merge shots. Check the entire proposed group, not just its seam."""
    items = [shots[k] for k in members]
    reasons = set()
    for a, b in zip(items, items[1:]):
        for key, label in (("hint", "场景"), ("location", "地点")):
            if not a[key] or not b[key]:
                reasons.add(label + "缺失")
            elif a[key] != b[key]:
                reasons.add(label + "不同")
        if set(a["refs"]) != set(b["refs"]):
            reasons.add("商品不同")
        if a["character"] != b["character"]:
            reasons.add("角色不同")
        if not a["visual"] or not b["visual"]:
            reasons.add("缺少画面描述")
    similarity = SequenceMatcher(None, items[0]["visual"], items[-1]["visual"]).ratio()
    return {"reasons": sorted(reasons), "suggested": not reasons, "similarity": round(similarity, 3),
            "similar_text": similarity >= 0.6}


def find_scene(doc: dict, sid: str) -> dict:
    for s in doc["scenes"]:
        if s["id"] == sid:
            return s
    raise ValueError("场景不属于当前分支")


def apply(doc: dict, cmd: Command) -> dict:
    data = deepcopy(doc)
    scenes, shots = data["scenes"], data["shots"]
    action = cmd.action
    if action == "reorder":
        by_id = {s["id"]: s for s in scenes}
        if not cmd.order or sorted(cmd.order) != sorted(by_id):
            raise ValueError("重排必须完整保留每个场景一次")
        data["scenes"] = [by_id[key] for key in cmd.order]
    elif action in ("split", "merge", "rename"):
        s = find_scene(data, cmd.scene_id)
        idx = scenes.index(s)
        if action == "split":
            if cmd.shot_id not in s["members"][1:]:
                raise ValueError("请指定拆分后第二场的首镜，不能产生空场")
            cut = s["members"].index(cmd.shot_id)
            new = scene(s["members"][cut:], "新场景")
            if not s.get("included", True):
                new["included"] = False
            scenes.insert(idx + 1, new)
            s.update(members=s["members"][:cut], whole=None)
        elif action == "merge":
            if idx + 1 >= len(scenes) or scenes[idx + 1]["id"] != cmd.source_id:
                raise ValueError("仅能合并紧邻的下一场")
            if s.get("included", True) != scenes[idx+1].get("included", True):
                raise ValueError("请先统一两场的成片连接")
            members = s["members"] + scenes[idx + 1]["members"]
            hints = suggestion(shots, members)
            if hints["reasons"] and not cmd.confirm:
                raise ValueError("、".join(hints["reasons"]) + "，请人工确认合并")
            s.update(members=members, whole=None)
            scenes.pop(idx + 1)
        else:
            if not cmd.name or not cmd.name.strip():
                raise ValueError("场景名不能为空")
            s["name"] = cmd.name.strip()
    elif action == "link":
        target = find_scene(data, cmd.scene_id)
        source = find_scene(data, cmd.source_id)
        if scenes.index(source) + 1 != scenes.index(target):
            raise ValueError("仅能接续相邻前场的出口")
        shots[target["members"][0]]["source"] = {"shot": source["members"][-1]}
    else:
        if cmd.shot_id not in shots:
            raise ValueError("镜头不属于当前分支")
        item = shots[cmd.shot_id]
        group = next(s for s in scenes if cmd.shot_id in s["members"])
        if action == "edit":
            if cmd.visual is not None:
                if not cmd.visual.strip():
                    raise ValueError("画面不能为空")
                item["visual"] = cmd.visual
            if cmd.narration is not None:
                item["narration"] = cmd.narration
        elif group["whole"] and (action == "select" or group["members"][0] != cmd.shot_id):
            raise ValueError("整场内部不能强制换版或换首帧，请先拆场")
        elif action == "frame":
            if cmd.frame_id not in item["frames"]:
                raise ValueError("首帧不属于当前镜头")
            item["source"] = {"frame": cmd.frame_id}
        elif action == "select":
            take = item["takes"].get(str(cmd.version))
            if not take:
                raise ValueError("没有该镜头版本")
            item.update(selected=str(cmd.version), source=take["source"].copy())
    if data == doc:
        raise ValueError("操作没有改变编排")
    validate(data)
    return data


def validate(doc: dict) -> tuple[dict, dict, list[str]]:
    shots, scenes = doc["shots"], doc["scenes"]
    order = [k for s in scenes for k in s["members"]]
    if not scenes or any(not s["members"] for s in scenes):
        raise ValueError("场景不能为空")
    if len({s["id"] for s in scenes}) != len(scenes) or sorted(order) != sorted(shots):
        raise ValueError("场景重复或镜头存在遗漏、重复、跨分支引用")
    for item in shots.values():
        src = item["source"]
        if src and not (set(src) == {"shot"} and src["shot"] in shots
                        or set(src) == {"frame"} and src["frame"] in item["frames"]):
            raise ValueError("首帧来源冲突、已删除或跨分支悬空")
    for s in scenes:
        if s["whole"] and (len(s["whole"]["assets"]) != 1 or s["whole"]["members"] != s["members"]):
            raise ValueError("整场渲染与场景定义不一致")

    # Validate topology independently of take availability, including before persistence.
    owners = {k: ("scene:" + s["id"] if s["whole"] else "shot:" + k)
              for s in scenes for k in s["members"]}
    dependencies = {node: set() for node in owners.values()}
    for s in scenes:
        inputs = s["members"][:1] if s["whole"] else s["members"]
        for k in inputs:
            src = shots[k]["source"].get("shot")
            if src:
                dependencies[owners[k]].add(owners[src])
    if doc["cut"]:
        dependencies["final"] = {owners[k] for s in included(doc) for k in s["members"]}
    try:
        sequence = list(TopologicalSorter(dependencies).static_order())
    except CycleError:
        raise ValueError("接续关系存在自连或循环") from None
    return owners, dependencies, sequence


def tail_source(shot_id: str, label: str, media: dict) -> dict:
    return {"shot": shot_id, "version": label, "asset_id": media["asset_id"], "sha256": media["tail"]}


def _take(item: dict) -> dict | None:
    return item["takes"].get(item["selected"])


def render_version(doc: dict, s: dict) -> dict:
    """A render is derived from frozen assets. Editing a description never relabels an old render."""
    shots = doc["shots"]
    if s["whole"]:
        return s["whole"]
    assets, timeline, offset = [], [], 0
    for k in s["members"]:
        item = shots[k]
        take = _take(item)
        end = offset + item["seconds"]
        timeline.append({"shot_id": k, "start": offset, "end": end, "version": item["selected"]})
        assets.append(take["media"] if take else None)
        offset = end
    last = s["members"][-1]
    tail = tail_source(last, shots[last]["selected"], assets[-1]) if assets[-1] else None
    key = fingerprint({"assets": assets, "timeline": timeline})
    return {"mode": "per_shot", "assets": assets, "timeline": timeline, "id": key,
            "tail": tail, "boundaries_verified": False}


def whole_version(doc: dict, s: dict, media: dict, *, render_id: str, input_hash: str,
                  source_revision: int, model: str, parameters: dict, latest: dict) -> dict:
    """Internal result constructor for the render service. No client-supplied asset pointers."""
    if len(s["members"]) < 2 or not media.get("asset_id") or not media.get("tail") or not media.get("sha256"):
        raise ValueError("整场必须有多镜、唯一视频和出口")
    timeline, offset = [], 0
    inputs = {}
    for k in s["members"]:
        shot = doc["shots"][k]
        end = offset + shot["seconds"]
        timeline.append({"shot_id": k, "start": offset, "end": end})
        if k != s["members"][0] and shot["source"] and shot["source"].get("shot") != timeline[-2]["shot_id"]:
            raise ValueError("整场内部不能指定独立首帧或外部接续")
        inputs[k] = {"visual": shot["visual"], "subjects": {pid: latest[pid] for pid in shot["refs"]}}
        offset = end
    return {"mode": "whole_scene", "id": render_id, "members": list(s["members"]), "assets": [media],
            "timeline": timeline, "boundaries_verified": False, "inputs": inputs,
            "tail": tail_source(s["members"][-1], render_id, media), "model": model, "parameters": parameters,
            "source_revision": source_revision, "input_hash": input_hash,
            "source": binding(doc, s["members"][0])}


def binding(doc: dict, key: str) -> dict:
    src = doc["shots"][key]["source"]
    if "frame" in src:
        return {"frame": doc["shots"][key]["frames"][src["frame"]]}
    if "shot" in src:
        parent = src["shot"]
        for s in doc["scenes"]:
            if parent in s["members"] and s["whole"]:
                if parent != s["members"][-1]:
                    raise ValueError("只能引用整场出口，不能引用内部镜头")
                return s["whole"]["tail"]
        item = doc["shots"][parent]
        take = _take(item)
        if take and take["media"]:
            return tail_source(parent, item["selected"], take["media"])
        return {"shot": parent, "missing": True}
    return {}


def included(doc: dict):
    return [s for s in doc["scenes"] if s.get("included", True)]


def cut_ready(doc, report):
    """Excluded drafts only block the cut if an included clip consumes their output."""
    owners, deps, _ = validate(doc)
    needed = {owners[k] for s in included(doc) for k in s["members"]}
    stack = list(needed)
    while stack:
        for parent in deps[stack.pop()] - needed:
            needed.add(parent)
            stack.append(parent)
    if not needed or needed.intersection(report["planned"]):
        return False
    for error in report["errors"]:
        if error.get("shot_id") in owners and owners[error["shot_id"]] in needed:
            return False
        if error.get("scene_id") and any(owners[k] in needed for k in find_scene(doc,error["scene_id"])["members"]):
            return False
    return True


def cut_inputs(doc: dict) -> dict:
    """Pure regrouping of per-shot files changes neither playback nor price."""
    order, clips, words = [], [], []
    for s in included(doc):
        if s["whole"]:
            clips.append(s["whole"]["id"])
        for k in s["members"]:
            item = doc["shots"][k]
            order.append(k)
            if not s["whole"]:
                clips.append(item["selected"])
            words.append([item["narration"], item["seconds"]])
    result = {"final": fingerprint({"order": order, "clips": clips}),
              "voice": fingerprint({"text": [w[0] for w in words], "voice": doc["voice"]}),
              "captions": fingerprint({"items": words})}
    if doc.get("bgm"):
        result["bgm"] = fingerprint(doc["bgm"])
    return result


def analyze(doc: dict, latest: dict, missing: set[str]) -> dict:
    """Compare recorded inputs first. Forecast replacements in DAG order, independent of display."""
    owners, dependencies, sequence = validate(doc)
    g = graph.Graph()
    errors = []
    scenes, shots = doc["scenes"], doc["shots"]
    results = {}
    for s in scenes:
        result = results[s["id"]] = render_version(doc, s)
        for asset in result["assets"]:
            if not asset or not asset.get("tail") or asset["asset_id"] in missing:
                errors.append({"scene_id": s["id"], "code": "missing_video",
                               "asset_id": asset["asset_id"] if asset else None})

    def compare(unit, key, kind, now, used):
        g.nodes[key] = now
        g.edges.append(graph.Edge(key, unit, kind, used))

    for s in scenes:
        whole = s["whole"]
        for i, k in enumerate(s["members"]):
            item, unit = shots[k], owners[k]
            take = _take(item)
            if whole:
                recorded = whole["inputs"][k]
                compare(unit, "script:" + k, "script", item["visual"], recorded["visual"])
            elif take:
                recorded = take
                compare(unit, "script:" + k, "script", graph.script_version({"scene_summary": item["visual"]}),
                        take["script"])
            else:
                errors.append({"shot_id": k, "code": "missing_version"})
                continue
            used = recorded["subjects"]
            for pid in sorted(set(item["refs"]) | set(used)):
                if pid not in item.get("detached", []) and (pid not in latest or pid not in doc["subjects"] or pid not in item["refs"]):
                    errors.append({"shot_id": k, "code": "deleted_subject", "subject_id": pid})
                if pid in item.get("detached", []):
                    compare(unit, "removed:" + k + ":" + pid, "subject", "", used.get(pid, ""))
                else:
                    compare(unit, "subject:" + pid, "subject", latest.get(pid, ""), used.get(pid, ""))
            if whole and i:
                continue
            src = item["source"]
            if "frame" in src and src["frame"] in missing:
                errors.append({"shot_id": k, "code": "missing_frame", "asset_id": src["frame"]})
            current = binding(doc, k)
            expected = whole["source"] if whole else take["used_source"]
            if expected.get("missing"):
                errors.append({"shot_id": k, "code": "dangling_input"})
            compare(unit, "input:" + k, "chain", fingerprint(current), fingerprint(expected))

    if doc["cut"]:
        for kind, value in cut_inputs(doc).items():
            compare("final", "cut:" + kind, kind, value, doc["cut"].get(kind, ""))
        if not doc["final"] or doc["final"]["asset_id"] in missing:
            errors.append({"code": "missing_final"})

    direct = {key: sorted({r.kind for r in reasons}) for key, reasons in graph.stale(g).items()}
    planned = {}
    for key in sequence:
        reasons = set(direct.get(key, []))
        if any(parent in planned for parent in dependencies[key]):
            reasons.add("final" if key == "final" else "chain")
        if reasons:
            planned[key] = sorted(reasons)
    return {"results": results, "direct": direct, "planned": planned, "errors": errors,
            "ready": not errors and not planned,
            "estimate_cny": None if errors or planned else 0,
            "edges": sorted([src, dest] for dest, sources in dependencies.items() for src in sources)}


def projection(doc: dict) -> dict:
    """Compare frozen inputs only. Live catalog and disk availability are overlaid on every read."""
    report = analyze(doc, doc["subjects"], set())
    return {"hash": fingerprint(doc), "edges": report["edges"], "direct": report["direct"],
            "renders": {sid: result["id"] for sid, result in report["results"].items()}}
