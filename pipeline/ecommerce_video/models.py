"""带货视频数据结构。全部可 JSON 序列化，便于落盘 manifest 与断点续跑。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

# hero:     真图主视觉（商品原图居中 + 模糊背景），最稳
# scene:    真图抠图合成到 AI 生成的使用场景中
# detail:   真图局部特写（裁切放大）
# cta:      结尾下单卡（真图 + 价格/引导文案）
# ── 电商新管线新增（服装等需要「上身」的品类）──
# motion:    真图（去贴纸、裁竖屏）直接做首帧 → 图生视频，商品像素来自真图，适合做钩子
# part:      商品某个部位的特写（腰头 / 口袋 / 裤脚…，由素材体检定位），本地运镜
# lifestyle: AI 生成「模特穿着这件商品」的使用场景（以去贴纸后的商品图为参考），再图生视频
# fit:       全身/整体真图 + 版型字卡，本地运镜
ShotType = Literal["hero", "scene", "detail", "cta", "motion", "part", "lifestyle", "fit"]
SHOT_TYPES: tuple[str, ...] = ("hero", "scene", "detail", "cta", "motion", "part", "lifestyle", "fit")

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
    # 电商新管线：人工标注要抹掉的叠加物 [{"image": 0, "box": [x1,y1,x2,y2]}]（0~1 相对坐标）
    manual_overlays: list[dict] = field(default_factory=list)
    category_hint: str = ""    # 指定品类剧本（apparel / hard_goods），为空则自动判断
    target_sec: int = 0        # 目标片长（15 / 30），0 表示按品类剧本的默认范围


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
    # ── 电商新管线 ──
    playbook: str = "hard_goods"                           # 品类剧本，见 playbooks.py
    analyses: list[dict] = field(default_factory=list)     # 每张图的素材体检结果（assets.ImageAnalysis）
    clean_images: list[str] = field(default_factory=list)  # 抹掉角标/贴纸后的图，与 image_paths 对齐
    ref_images: list[str] = field(default_factory=list)    # 只含商品区域的参考图（给 AI 生成用）
    asset_warnings: list[str] = field(default_factory=list)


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
    part: str = ""             # part 类型：要特写的部位（见 assets.GARMENT_PARTS）
    # 运行期回填
    frame_path: str = ""
    clip_path: str = ""
    audio_path: str = ""
    audio_duration_ms: int = 0
    word_timestamps: list[dict] = field(default_factory=list)
    consistency_score: float | None = None
    attempts: int = 0
    fallback: str = ""         # 非空表示走了兜底（如 "ken_burns"）
    voice_receipt: dict = field(default_factory=dict)  # 逐镜有效参数及所对应的干声，随断点保存
    voice_pending: dict = field(default_factory=dict)  # 已进入发送阶段，未取得明确成功或拒绝结果
    video_tasks: list[dict] = field(default_factory=list)  # 逐次发单、取回、计费和验片状态
    clip_receipt: dict = field(default_factory=dict)  # 原镜生成当时实际使用的图片，续跑不重建凭据
    image_receipt: dict = field(default_factory=dict)  # 已发出的生图请求及返回文件摘要
    frame_regenerated: bool = False  # 复用原镜时另补的图片不能充任旧镜的首帧
    # ── 引导模式（见 guided.py）──
    choice: str = ""           # 人选的做法：ai / local / footage，空为按镜头类型默认
    needs: str = ""            # 等人决定的原因：mismatch（商品走样）/ failed（生成失败）/ budget（超出上限）
    needs_note: str = ""
    takes_allowed: int = 0     # 允许拍到第几条；每次重拍都要人点头才加一
    ai_frame: str = ""         # 改用商品图或实拍时收起的 AI 场景首帧，改回 AI 时不重复买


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
    task_key: str = ""  # 供应商和视频任务号的摘要，历史费用可为空


def to_dict(obj) -> dict:
    return asdict(obj)


def shot_from_dict(d: dict) -> Shot:
    known = {f for f in Shot.__dataclass_fields__}
    return Shot(**{k: v for k, v in d.items() if k in known})
