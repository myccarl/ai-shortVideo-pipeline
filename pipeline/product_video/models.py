"""带货视频数据结构。全部可 JSON 序列化，便于落盘 manifest 与断点续跑。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

# hero:     真图主视觉（商品原图居中 + 模糊背景），最稳
# scene:    真图抠图合成到 AI 生成的使用场景中
# detail:   真图局部特写（裁切放大）
# cta:      结尾下单卡（真图 + 价格/引导文案）
ShotType = Literal["hero", "scene", "detail", "cta"]
SHOT_TYPES: tuple[str, ...] = ("hero", "scene", "detail", "cta")

# 脚本段落角色，对应「钩子 → 痛点 → 卖点 → 背书 → 引导」
ShotRole = Literal["hook", "pain", "selling_point", "proof", "cta"]
SHOT_ROLES: tuple[str, ...] = ("hook", "pain", "selling_point", "proof", "cta")

# 允许的运镜（映射到 Kling camera_control，幅度都很小，防止商品变形）
CAMERA_MOVES: tuple[str, ...] = ("push_in", "pull_out", "pan_left", "pan_right", "static")


@dataclass
class ProductInput:
    title: str
    details: str
    image_paths: list[str]
    price: str = ""            # 例："¥59.9"，为空则不出价格标签
    price_note: str = ""       # 例："到手价" / "限时"
    cta_text: str = "点击下方小黄车"


@dataclass
class ProductProfile:
    """商品理解结果。只允许来自用户提供的信息与图片中可见的内容。"""
    name: str
    category: str
    appearance: str                    # 外观：颜色、材质、形状（给 AI 场景生成用）
    selling_points: list[str]          # 3~5 条，已过合规
    target_users: str = ""
    use_scenes: list[str] = field(default_factory=list)
    image_notes: list[str] = field(default_factory=list)   # 每张图拍的是什么（与 image_paths 对齐）
    best_hero_image: int = 0
    compliance_flags: list[str] = field(default_factory=list)


@dataclass
class Shot:
    index: int
    role: str                  # ShotRole
    type: str                  # ShotType
    narration: str             # 口播文案（已过合规）
    onscreen_text: str = ""    # 画面贴纸大字（≤10 字）
    image_index: int = 0       # 使用第几张商品图
    scene_prompt: str = ""     # scene 类型：场景描述（不描述商品本身）
    camera: str = "push_in"
    # 运行期回填
    frame_path: str = ""
    clip_path: str = ""
    audio_path: str = ""
    audio_duration_ms: int = 0
    word_timestamps: list[dict] = field(default_factory=list)
    consistency_score: float | None = None
    attempts: int = 0
    fallback: str = ""         # 非空表示走了兜底（如 "ken_burns"）


@dataclass
class ProductScript:
    hook_title: str            # 封面/首屏大标题
    shots: list[Shot]
    compliance_flags: list[str] = field(default_factory=list)

    @property
    def full_narration(self) -> str:
        return "".join(s.narration for s in self.shots)


@dataclass
class CostItem:
    kind: str                  # image / video / tts / llm
    amount: float              # 元
    note: str = ""


def to_dict(obj) -> dict:
    return asdict(obj)


def shot_from_dict(d: dict) -> Shot:
    known = {f for f in Shot.__dataclass_fields__}
    return Shot(**{k: v for k, v in d.items() if k in known})
