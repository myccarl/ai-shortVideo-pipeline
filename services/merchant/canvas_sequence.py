"""Picture edits use integer frames. Voice and caption tracks keep their master clock."""
from fastapi import HTTPException
from pydantic import Field

from services.merchant.contracts import Form


class Slot(Form):
    shot_id: str = Field(pattern=r"^S[1-9][0-9]{0,8}$")
    origin_id: str
    frames: int = Field(ge=1, le=1800)


def arrangement(shots):
    return [Slot(shot_id=s["shot_id"], origin_id=s.get("origin_id", s["shot_id"]),
                 frames=s["end_frame"] - s["start_frame"]) for s in shots]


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
        start = end
    return dict(editor, master_shots=masters, shots=shots,
                photo_shots=[s["shot_id"] for s in shots if s["origin_id"] in editor["photo_origins"]])


def cues(sheet, shot, edits):
    """Clip the fixed dialogue track to a new picture interval for review."""
    start, end = shot["start_frame"], shot["end_frame"]
    rows = []
    for section in sheet.get("master_shots", sheet["shots"]):
        sid = section["shot_id"]
        overrides = edits.get(sid, {}).get("captions", {})
        for c in sheet["cues"][sid]:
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
