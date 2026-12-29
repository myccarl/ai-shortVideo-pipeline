"""Picture edits use integer frames. Voice and caption tracks keep their master clock."""
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from services.merchant.contracts import Form


class Transition(Form):
    effect: Literal["fade", "fadeblack", "wipeleft", "wiperight", "slideleft", "circleopen"]
    frames: int = Field(ge=1)


class Slot(Form):
    shot_id: str = Field(pattern=r"^S[1-9][0-9]{0,8}$")
    origin_id: str
    transition: Transition | None = None
    frames: int = Field(ge=1, le=1800)


def arrangement(shots):
    return [Slot(shot_id=s["shot_id"], origin_id=s.get("origin_id", s["shot_id"]),
                 transition=s.get("transition"), frames=s["end_frame"] - s["start_frame"]) for s in shots]


def arrange(editor, sequence):
    if sequence is None or sequence == arrangement(editor["shots"]):
        return editor
    masters = editor.get("master_shots", editor["shots"])
    sources = {s["shot_id"]: s for s in masters}
    bound = {s["shot_id"]: s.get("origin_id", s["shot_id"]) for s in masters + editor["shots"]}
    if not editor.get("pictures_hash") or len({s.shot_id for s in sequence}) != len(sequence):
        raise HTTPException(422, "请核对画面分轨与镜头编号")
    shots, start = [], 0
    for i, slot in enumerate(sequence):
        sid, origin = slot.shot_id, slot.origin_id
        if origin not in sources or bound.get(sid, origin) != origin:
            raise HTTPException(422, "请从本片的原镜头中选择素材")
        source = sources[origin]
        end = start + slot.frames
        a, b = round(start * 1000 / 30), round(end * 1000 / 30)
        # Rolling a cut forward keeps the outgoing tail of the next clip in sync.
        first = max(source["start_frame"], start) if end == source["end_frame"] else source["start_frame"]
        shots.append(dict(source, index=i, shot_id=sid, origin_id=origin, source_frame=first,
                          source_end=source["end_frame"], start_frame=start, end_frame=end,
                          start_ms=a, end_ms=b, duration_ms=b-a))
        if t := slot.transition:
            if i+1 == len(sequence) or t.frames > min(slot.frames, sequence[i+1].frames):
                raise HTTPException(422, "转场需要下一镜，时长不能超过相邻镜头中较短的一镜")
            shots[-1]["transition"] = t.model_dump()
        start = end
    return dict(editor, master_shots=masters, shots=shots,
                photo_shots=[s["shot_id"] for s in shots if s["origin_id"] in editor["photo_origins"]])


def timed_cues(sheet, sid):
    """A recut can split one master cue into independently timed visible spans."""
    times = sheet.get("caption_times", {})
    for cue in sheet["cues"][sid]:
        spans = times.get(sid + "." + cue["id"])
        if spans is None:
            yield cue
        else:
            for a, b in spans:
                yield dict(cue, start_frame=a, end_frame=b)


def cues(sheet, shot, edits):
    """Clip the dialogue track to a picture interval for rendering and review."""
    start, end = shot["start_frame"], shot["end_frame"]
    rows = []
    for section in sheet.get("master_shots", sheet["shots"]):
        sid = section["shot_id"]
        overrides = edits.get(sid, {}).get("captions", {})
        for c in timed_cues(sheet, sid):
            a, b = max(start, c["start_frame"]), min(end, c["end_frame"])
            if a >= b:
                continue
            text = overrides.get(c["id"], c["text"])
            # The same caption may straddle an old cut that is now inside this shot.
            if rows and (rows[-1]["id"], rows[-1]["text"], rows[-1]["end_frame"]) == (c["id"], text, a):
                rows[-1]["end_frame"] = b
            else:
                rows.append(dict(c, start_frame=a, end_frame=b, text=text,
                                 crossing=c["crossing"] or a != c["start_frame"] or b != c["end_frame"]))
    return rows


def transition_shots(shots):
    return {s["shot_id"] for a, b in zip(shots, shots[1:]) if a.get("transition") for s in (a, b)}


def transitions(graph, shots, pictures, fps):
    """Blend clean shots before drawing titles. Each run keeps its original frame count."""
    i = 0
    while i < len(shots) - 1:
        if not shots[i].get("transition"):
            i += 1
            continue
        start = i
        while i < len(shots) - 1 and shots[i].get("transition"):
            i += 1
        run = shots[start:i+1]
        base = run[0]["start_frame"]
        for j, shot in enumerate(run):
            sid = shot["shot_id"]
            before = run[j-1]["transition"] if j else None
            after = shot.get("transition")
            # xfade starts at 0% on the first frame. One extra handle gives
            # exactly N intermediate frames, including for a one-frame cut.
            head = before["frames"] // 2 + 1 if before else 0
            tail = (after["frames"] + 1) // 2 if after else 0
            clip = f"[pad{sid}]"
            graph.append(f"{pictures[sid]}fps={fps},tpad=start_mode=clone:start={head}:stop_mode=clone:stop={tail},"
                         f"format=yuv444p,settb=1/{fps},setpts=N{clip}")
            if not before:
                stream = clip
                continue
            offset = shot["start_frame"] - base - head
            duration = (before["frames"] + 1) / fps
            graph.append(f"{stream}{clip}xfade=transition={before['effect']}:duration={duration:.8f}:"
                         f"offset={offset/fps:.8f}[mix{sid}]")
            stream = f"[mix{sid}]"
        # Restore shot boundaries for the same per-shot title and adjustment path.
        graph.append(f"{stream}format=yuv420p,split={len(run)}" + "".join(f"[part{s['shot_id']}]" for s in run))
        for shot in run:
            sid = shot["shot_id"]
            a, b = shot["start_frame"] - base, shot["end_frame"] - base
            pictures[sid] = f"[joined{sid}]"
            graph.append(f"[part{sid}]trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS{pictures[sid]}")
