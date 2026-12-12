"""品类剧本：不同品类的带货视频拍法不同，镜头结构、可用镜头类型和写稿要求分开定义。

- hard_goods：原带货管线的结构（主视觉 / 场景合成 / 细节 / 下单卡），适合榨汁杯这类硬货
- apparel：服装（裤装、上衣、外套），重点是「穿上什么样」：真图动态钩子 → 卖点部位特写
  → 上身场景 → 版型 → 价格。只有一张上身图也能做。
"""
from __future__ import annotations

from dataclasses import dataclass

_APPAREL_WORDS = ("裤", "衣", "裙", "外套", "夹克", "卫衣", "毛衣", "衬衫", "T恤", "羽绒", "马甲", "西装", "套装", "风衣", "冲锋")


@dataclass(frozen=True)
class Playbook:
    key: str
    name: str
    shot_types: tuple[str, ...]
    min_shots: int
    max_shots: int
    min_chars: int
    max_chars: int
    structure: str        # 写进写稿提示词的结构说明
    type_guide: str       # 写进写稿提示词的镜头类型说明
    first_type: str       # 第一镜固定类型


HARD_GOODS = Playbook(
    key="hard_goods",
    name="硬货",
    shot_types=("hero", "scene", "detail", "cta"),
    min_shots=5, max_shots=7, min_chars=70, max_chars=150,
    structure="第1镜 hook（3 秒内抓住注意力：反常识/痛点提问/效果对比）→ pain（痛点）→ selling_point × 2~3 → proof（可选，只能用详情里有的事实）→ 最后一镜 cta（下单引导）。",
    type_guide=(
        "- hero：商品原图主视觉（hook 或 cta 常用）\n"
        "- scene：把商品放进真实使用场景（scene_prompt 只描述场景环境、光线、台面，不要描述商品本身，不要出现人手和文字）\n"
        "- detail：商品局部特写（适合讲材质、做工）\n"
        "- cta：结尾下单卡（必须是最后一镜）"
    ),
    first_type="hero",
)

APPAREL = Playbook(
    key="apparel",
    name="服装",
    shot_types=("motion", "part", "lifestyle", "fit", "cta"),
    min_shots=5, max_shots=7, min_chars=60, max_chars=120,
    structure=(
        "服装带货的核心是「穿上什么样、凭什么值、多少钱」，节奏要快，每镜 2~3 秒：\n"
        "第1镜 hook（type=motion，真图动起来，口播第一句就是钩子：天气/场景痛点或反差，不要自我介绍）\n"
        "→ selling_point × 2（type=part 特写对应部位，或 type=fit；每镜只讲一个卖点）\n"
        "→ selling_point（type=lifestyle，1~2 镜，换不同生活场景展示上身效果）\n"
        "→ selling_point（type=fit，讲版型/搭配/适合人群）\n"
        "→ 最后一镜 cta（价格 + 下单引导）。\n"
        "不要编造任何功能演示（例如泼水测试、保暖测试、拉伸测试），卖点只能来自标题和详情。"
    ),
    type_guide=(
        "- motion：真实商品图动起来（只用于第1镜），camera 用 push_in\n"
        "- part：商品某个部位特写，part 字段必须从【可特写部位】里选\n"
        "- lifestyle：模特穿着这件商品的生活场景，scene_prompt 用英文写人物和场景（如 'a young man walking on a city street at dusk, full body'），不要描述商品细节、不要出现文字\n"
        "- fit：整体上身图，讲版型、搭配\n"
        "- cta：结尾下单卡（必须是最后一镜）"
    ),
    first_type="motion",
)

PLAYBOOKS = {p.key: p for p in (HARD_GOODS, APPAREL)}


def pick_playbook(category: str = "", title: str = "", hint: str = "") -> Playbook:
    if hint in PLAYBOOKS:
        return PLAYBOOKS[hint]
    text = f"{category} {title}"
    if any(w in text for w in _APPAREL_WORDS):
        return APPAREL
    return HARD_GOODS
