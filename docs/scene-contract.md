# 可灵 3.0 整场生成的离线契约

2026-12-20 核对 [Kling Image to Video](https://kling.ai/document-api/apiReference/model/imageToVideo)、[视频注册表](../layers/L3_visual/providers/registry.py)、[单镜适配器](../layers/L3_visual/providers/kling3.py) 和 [本地计价配置](../config/settings.py)。本次只核对公开接口与仓库实现，未访问账号控制台，未提交真实任务。

**准入结论**　可以用模拟后端开发后续编排。所有工作区的原生整场购买均关闭。模型选项中的 `multi_shot` 表示文档能力，`available` 和 `price_verified` 沿用逐镜语义。可灵 3.0 新增 `scene.adapter=offline_only`、`scene.price_verified=false` 和 `scene.purchasable=false`。其他模型无此字段时也不提供整场入口。没有新增购买 API、数据库表、环境开关或模型降级路径。

## 能力矩阵

| 条件 | 公开接口或原有配置 | 5a 离线适配 | 目标工作区待核实 |
| --- | --- | --- | --- |
| 镜头与时长 | 1–6 镜，每镜至少 1 秒，合计等于视频时长，整段 3–15 整秒 | 整场 2–6 镜，每镜为整数秒。1 镜沿用原路径，原请求固定关闭多镜头 | 实际覆盖率、顺序和边界误差 |
| 提示 | 每镜最多 512 字符，总提示最多 3072，建议不超过 2500 | 含序号、时长、分隔符共计最多 2500。空白、分号、控制字符、换行和嵌套分镜标记拒绝，保留其余原文 | 中文长度口径与复杂动作表现 |
| 首尾帧与画幅 | 首帧必填，可带尾帧。JPEG / PNG，短边至少 300 像素，宽高比 0.4–2.5，至多 50 MB | 仅一张公共首帧，按实际字节校验 SHA-256、解码及精确画幅。支持 9∶16、16∶9、1∶1。上游尾帧可作为公共首帧，须记录来源版本 | 多镜头与尾帧能否同时控制，输出是否保持画幅 |
| 主体与控制 | 接口列出至多 3 个 Element，未核实多镜组合和固定种子 | 商品与已授权角色版本描述公共首帧来源。额外参考、Element、指定末帧、中途换首帧、独立机位和种子均拒绝 | 账号主体权限、组合限制、跨镜一致性 |
| 音频与分辨率 | 接口列出原生声或关闭及 720p、1080p、4k | 仅 720p 且关闭原生声。旁白不发送，禁止静默改配 | 高分辨率、原生声的地区限制和加价 |
| 地区与计价 | 原适配器区分北京、新加坡，单镜配置按秒计费 | 地区只纳入快照。模拟不连地区端点。无真实整场费率 | 地区、账号权限、合同币种、折扣、计费粒度、失败费用及账单明细 |
| 交付 | 沿用原接口的任务号与轮询结构，实际多镜回包待取样 | 可重放单文件、分段、重复、失败、超时、无效回包与坏媒体 | 文件数量、稳定结果标识、任务恢复时限、边界元数据 |

## 输入与使用

[SceneInput](../layers/L3_visual/scene_contract.py) 是内部只读快照。由可信调用方提供工作区、项目、场景、有序镜头、主体版本和授权、首帧候选及其内容摘要、可选接续来源和后端配置。字段严格校验，拒绝额外参数。原始旁白与画面分别存储。主体授权字段仅用于模拟，后续购买须从服务端重新确认资源归属和有效授权。

- `render_hash` 对包含时长和顺序的视觉快照计算 SHA-256。换商品版本、换首帧、换接续版本都会改变指纹。改回原文后指纹恢复。
- `narration_hash` 覆盖有序镜头 ID、时长和旁白。只改旁白不使视频失效。
- `example_quote` 为逐镜和整场分别绑定方式、视觉指纹、费率版本与汇率。改价需要重新报价，可复用原视觉产物。逐镜不足 3 秒时不给该方式的示例金额。

[请求构造器](../layers/L3_visual/providers/kling_scene.py) 单独构造 `POST /image-to-video/kling-3.0` 的请求体。不会调用单镜的截断、时长修正或降级逻辑。下例省略图片内容，使用虚构任务号和无效域名。

```json
{
  "contents": [
    {"type": "prompt", "text": "shot 1, 4, 推近蓝色手冲杯，展示杯身; shot 2, 4, 俯拍热水注入同一只杯子;"},
    {"type": "first_frame", "url": "<redacted>"}
  ],
  "settings": {"resolution": "720p", "duration": 8, "audio": "off", "multi_shot": true},
  "options": {"watermark_info": {"enabled": false}}
}
```

```json
{
  "submit": {"code": 0, "data": {"id": "mock-example"}},
  "poll": {"code": 0, "data": [{
    "id": "mock-example", "status": "succeeded",
    "outputs": [{"type": "video", "url": "https://media.invalid/0.mp4"}]
  }]}
}
```

**报价算例**　两镜各 4 秒，复用已选首帧。只算视频，按单镜示例费率 0.084 美元/秒、汇率 7.2、每个任务四舍五入到分，逐镜为 2.42 元加 2.42 元。假设整场同价则为 4.84 元。整场可购买金额始终为空。该示例不涉及预扣、结算或重试，不能据此判断哪种方式更便宜。

## 复现与验收

在仓库根目录使用已安装项目依赖、FFmpeg 和 ffprobe 的环境运行。

```sh
out=$(mktemp -d)
python -m scripts.scene_demo "$out" > "$out/example.json"
find "$out" -name '*.mp4' -exec ffprobe -v error -show_entries stream=codec_name,width,height,duration -of csv {} \;
python -m pytest -q tests/test_scene_contract.py tests/test_scene_provider.py tests/test_video_registry_round2.py tests/test_visual_planner.py
```

[模拟器](../layers/L3_visual/providers/fake_scene.py) 用本地 FFmpeg 生成无声色块，下载只用 MockTransport。先落盘任务号，再轮询。结果经 `safe_download` 检查并暂存，整组下载完成后发布，重放时校验文件哈希。超时后在同一目录重跑同一输入会沿用任务。目录按视觉指纹隔离，每种输出样例使用独立目录。此机制仅用于本地验收，不承担生产环境跨进程并发控制或账务幂等。

预期得到一个 8 秒文件与两个 4 秒文件。窗口 0–4、4–8 秒仅为脚本计划，`boundaries_verified=false`。不允许据此自动裁切真实视频。模拟器不评估语义、镜头覆盖或画面质量。

**真实试点前**　先核实上表待确认项并提供授权素材、逐项价格、总上限与停止条件，单独取得预算许可。再对两镜商品、三镜连续动作、两镜视角变化做逐镜与整场盲评。记录计费、漏镜、错序、错主体、耗时和可采用性。失败或超预算即停，未通过时保持关闭。创建项目仍可用原逐镜流程。
