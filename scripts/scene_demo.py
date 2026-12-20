"""Run with python -m scripts.scene_demo OUTPUT_DIR. Always offline."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
from decimal import Decimal
from pathlib import Path

from PIL import Image

from layers.L3_visual.providers.fake_scene import FakeSceneProvider
from layers.L3_visual.providers.kling3 import KLING30_PATH
from layers.L3_visual.providers.kling_scene import build_scene_payload
from layers.L3_visual.scene_contract import (
    ExampleRates, FirstFrame, SceneInput, SceneSettings, Shot, SubjectVersion, example_quote,
)


def example() -> tuple[SceneInput, bytes]:
    buf = io.BytesIO()
    Image.new("RGB", (720, 1280), "#194f89").save(buf, "PNG")
    frame = buf.getvalue()
    scene = SceneInput(
        workspace_id="sample", project_id="blue-cup", scene_id="S1",
        shots=(
            Shot(shot_id="body", visual="推近蓝色手冲杯，展示杯身", seconds=4, narration="看杯身的蓝釉。"),
            Shot(shot_id="pour", visual="俯拍热水注入同一只杯子", seconds=4, narration="慢慢注水。"),
        ),
        duration=8, subjects=(SubjectVersion(kind="product", subject_id="cup", version="v1", authorized=True),),
        first_frame=FirstFrame(candidate_id="chosen-1", sha256=hashlib.sha256(frame).hexdigest()),
        settings=SceneSettings(config_version="offline-v1"),
    )
    return scene, frame


async def demo(folder: Path) -> dict:
    scene, frame = example()
    rates = ExampleRates(version="example-v1", single_usd_per_sec=Decimal("0.084"), cny_per_usd=Decimal("7.2"))
    request = build_scene_payload(scene, frame)
    request["contents"][1]["url"] = "<redacted>"
    samples = {}
    for mode in ("single", "segments", "duplicate", "timeout", "failed", "invalid"):
        fake = FakeSceneProvider(folder / mode, mode)
        samples[mode] = await fake.poll("mock-example", len(scene.shots))
        for output in samples[mode]["data"][0]["outputs"]:
            output["url"] = "https://media.invalid/" + output["url"].split("/")[-1]
        if mode in ("single", "segments"):
            await fake.render(scene, frame)
    return {
        "offline": True, "endpoint": KLING30_PATH, "input": scene.model_dump(mode="json"),
        "request": request, "submit": {"code": 0, "data": {"id": "mock-example"}},
        "poll_fixtures": samples, "quote": example_quote(scene, rates),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(json.dumps(asyncio.run(demo(parser.parse_args().output)), ensure_ascii=False, indent=2))
