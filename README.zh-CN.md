<div align="center">

<img src="docs/media/banner.webp" alt="myAiVideos · 开源 AI 视频创作工作台" width="100%">

<h3>一张图片生成特效短片，一句选题制作完整视频。</h3>

<p>专业画布 · 跨镜头角色一致性 · 局部重拍 · 电商带货 · 逐镜头成本追踪</p>

⭐ 如果这个项目帮你省了时间，欢迎花两秒钟[给 GitHub 主仓库点个 Star](https://github.com/myccarl/ai-shortVideo-pipeline)。每一颗星都是我持续维护这个开源项目的动力。

[![浏览 24 款特效](https://img.shields.io/badge/特效短片-24_款模板-ffd021?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects)
[![在线体验](https://img.shields.io/badge/在线体验-工作台-ff5c93?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/demo/)
[![观看上手实录，3 分 21 秒](https://img.shields.io/badge/上手实录-03%3A21-8fcbff?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/media/huamei-walkthrough-zh.mp4)
[![官网](https://img.shields.io/badge/官网-作品与介绍-1e1e1e?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/?lang=zh)

[![在 YouTube 观看「响指旅行」工作台实录，英式英语讲解，中英双语字幕](https://img.shields.io/badge/响指旅行-01%3A53-8fcbff?style=for-the-badge&labelColor=1e1e1e&logo=youtube)](https://youtu.be/3pTYo5gn92c)
[![打开「响指旅行」在线演示](https://img.shields.io/badge/响指旅行-在线演示-ff5c93?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=snap-trip)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE) [![Tests](https://github.com/myccarl/ai-shortVideo-pipeline/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/myccarl/ai-shortVideo-pipeline/actions/workflows/tests.yml) ![Python](https://img.shields.io/badge/Python-3.11+-3776ab) ![Vue](https://img.shields.io/badge/Vue-3-42b883)

[English](README.md) · **简体中文** · [Русский](README.ru.md) · [国内镜像（AtomGit）](https://atomgit.com/myccarl/ai-shortVideo-pipeline)

**桌面测试版下载：** [Windows x64 (.exe)](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/ShortVideoStudio-Windows-x64.exe) · [Mac 苹果芯片 (.dmg)](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/ShortVideoStudio-arm64.dmg) · [安装说明](#桌面测试版) · [部署完整工作台](#快速开始)

</div>

## ✨ 特效短片

**24 款模板**，涵盖运镜、光效氛围、转场和商品展示。18 款只需一张图，另外 6 款需要首尾两张图，包括「甩镜切换」和全部 5 款转场。

<table>
  <tr>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=orbit"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/orbit.webp"><img src="docs/media/effects/orbit.webp" width="210" alt="环绕主角 · 单图"></picture><br>环绕主角</a></td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=neon"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/neon.webp"><img src="docs/media/effects/neon.webp" width="210" alt="霓虹夜色 · 单图"></picture><br>霓虹夜色</a></td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=burn"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/burn.webp"><img src="docs/media/effects/burn.webp" width="210" alt="燃烧转场 · 双图"></picture><br>燃烧转场</a> · 双图</td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=light_sweep"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/light_sweep.webp"><img src="docs/media/effects/light_sweep.webp" width="210" alt="流光扫过 · 单图"></picture><br>流光扫过</a></td>
  </tr>
  <tr>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=dolly_zoom"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/dolly_zoom.webp"><img src="docs/media/effects/dolly_zoom.webp" width="210" alt="希区柯克变焦 · 单图"></picture><br>希区柯克变焦</a></td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=first_snow"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/first_snow.webp"><img src="docs/media/effects/first_snow.webp" width="210" alt="初雪 · 单图"></picture><br>初雪</a></td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=whip_pan"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/whip_pan.webp"><img src="docs/media/effects/whip_pan.webp" width="210" alt="甩镜切换 · 双图"></picture><br>甩镜切换</a> · 双图</td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=splash"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/splash.webp"><img src="docs/media/effects/splash.webp" width="210" alt="水花飞溅 · 单图"></picture><br>水花飞溅</a></td>
  </tr>
</table>

上方动图为模板示意，点击即可在**只读演示**中打开对应模板。自行部署后，可按模型能力选择 4–10 秒时长及 9:16、1:1 或 16:9 画幅，确认报价后生成。实际效果取决于所选模型，双图模板需支持指定尾帧。

**[浏览全部 24 款特效 →](https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects)** · [观看成片样例](https://myccarl.github.io/ai-shortVideo-pipeline/?lang=zh#showcase) · [快速开始](#快速开始)

## 🎬 实际成片

<!-- SHOWCASE:START  临时样片（每条 3 个镜头、约 15 秒），完整长度的样片之后替换 -->
| 情感故事 · 角色「林知秋」 | 知识科普 · 手冲咖啡 | 同一选题再跑一次 · 角色「林晚」 |
|:---:|:---:|:---:|
| [<img src="site/media/dali-linzhiqiu.jpg" width="240" alt="林知秋">](https://myccarl.github.io/ai-shortVideo-pipeline/media/dali-linzhiqiu.mp4) | [<img src="site/media/coffee.jpg" width="240" alt="手冲咖啡">](https://myccarl.github.io/ai-shortVideo-pipeline/media/coffee.mp4) | [<img src="site/media/dali-linwan.jpg" width="240" alt="林晚">](https://myccarl.github.io/ai-shortVideo-pipeline/media/dali-linwan.mp4) |

<sub>点击海报播放。每条样片包含 3 个镜头，由工作台用可灵 Image 4.0 生成关键帧、可灵 4.0 Flash 生成视频，再合成中文配音、配乐和字幕。左右两条故事用同一选题，分别由林知秋和林晚出镜。</sub>

| 关键帧（Image 4.0） | 现设计角色的定妆照 | |
|:---:|:---:|:---:|
| <img src="site/media/still-coffee.jpg" width="200" alt="手冲咖啡关键帧"> | <img src="site/media/still-linzhiqiu.jpg" width="200" alt="林知秋定妆照"> | <img src="site/media/still-linwan.jpg" width="200" alt="林晚定妆照"> |
<!-- SHOWCASE:END -->

## 🎛️ 创作工作台

### 响指旅行 · 一张自拍，怎么拍成 30 秒喜剧？

一个响指，从家里到江边吃火锅。跟着英文界面实录，对比五场人物造型、修改台词、切换字幕，再逐句核对口型。视频采用英式英语讲解，配中英双语字幕。

**[观看 YouTube 宣传片（1 分 53 秒）](https://youtu.be/3pTYo5gn92c) · [打开在线演示（只读）](https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=snap-trip)**

[<img src="site/media/snap-trip-walkthrough.jpg" width="720" alt="在 YouTube 观看「响指旅行」工作台实录，英式英语讲解，中英双语字幕">](https://youtu.be/3pTYo5gn92c)

[00:17 选择自拍](https://youtu.be/3pTYo5gn92c?t=17) · [00:22 对比五场造型](https://youtu.be/3pTYo5gn92c?t=22) · [00:36 编辑台词与字幕](https://youtu.be/3pTYo5gn92c?t=36)<br>
[01:03 逐句校时](https://youtu.be/3pTYo5gn92c?t=63) · [01:18 看完整短片](https://youtu.be/3pTYo5gn92c?t=78)

### 上手实录 · 4 张照片，怎么拍成 30 秒餐馆短片？

华美小酒馆提供了老板、门头、排骨和火锅的照片。跟着这次实录，从一句拍摄需求开始，在画布上找到「沿锅边加热水」的第 8 镜，再试试让老板提前出场，同时保留原版。

[<img src="site/media/huamei-walkthrough.jpg" width="720" alt="播放华美小酒馆中文实录，3 分 21 秒，720p">](https://myccarl.github.io/ai-shortVideo-pipeline/media/huamei-walkthrough-zh.mp4)

[00:14 输入需求](https://myccarl.github.io/ai-shortVideo-pipeline/media/huamei-walkthrough-zh.mp4#t=14.433) · [00:45 试拍动作](https://myccarl.github.io/ai-shortVideo-pipeline/media/huamei-walkthrough-zh.mp4#t=45) · [01:14 在画布找第 8 镜](https://myccarl.github.io/ai-shortVideo-pipeline/media/huamei-walkthrough-zh.mp4#t=73.767)<br>
[01:38 调整开场、保留原版](https://myccarl.github.io/ai-shortVideo-pipeline/media/huamei-walkthrough-zh.mp4#t=97.533) · [01:54 看复用和点数](https://myccarl.github.io/ai-shortVideo-pipeline/media/huamei-walkthrough-zh.mp4#t=113.633) · [02:51 看完整成片](https://myccarl.github.io/ai-shortVideo-pipeline/media/huamei-walkthrough-zh.mp4#t=170.667)

本例在本地完成剪辑、配音和字幕，再导入工作台逐镜查看。新建分支需开启创作模式。

### 商家接单、审片与交付 · 阶段 7

以咖啡店的样稿为例，店主可以在 **00:06.200** 留言「第二镜换成倒奶实拍，周末堂食价改为每杯 16.90 元」。制作人可以从批注回到原镜头，把修改版和原版一起发给店主对比。

| 环节 | 在工作台能做什么 |
|---|---|
| 接单与脚本 | 建门店档案，按商品开工单，登记素材许可、预算和修改轮次。确认三镜脚本，或补录已有成片。 |
| 商业画布 | 导入授权 MP4 看整片。符合条件的 Web 三镜稿可换实拍、重做价格卡。已登记分轨和图层的本机多镜稿可逐镜剪辑，调画面、转场、字幕、配音、配乐和音效，另存新版。 |
| 手机审片 | 客户无需工作台账号，按时间点、区间或整片集中提交意见。制作人逐条处理并重新送审，客户对比两版后确认修改。 |
| 终审与交付 | 核对视频、双封面和发布文案，终审通过后单独授权下载。登记签收、实际发布、收支和工时，再为同店开下一单。 |

商家功能默认关闭，按工作区为个人账号启用。公开演示不含客户审片页。给客户手机发链接前，需先部署手机可访问的可信 HTTPS 站点。

[启用和操作步骤](docs/操作使用手册.md#phase-7) · [手机审片](docs/client-review.md) · [终审、交付与复购](docs/merchant-delivery.md)

### 体验工作台

[![新版工作台的创作入口和最近项目](site/media/workbench.jpg)](https://myccarl.github.io/ai-shortVideo-pipeline/demo/)

[打开工作台演示](https://myccarl.github.io/ai-shortVideo-pipeline/demo/)，从选题、参考视频或商品图开始，查看示例项目。工作台和审片页可切换中文、英语和俄语。切换语言不会翻译视频、文案或批注。

## 🎨 画布

<p align="center"><img src="site/media/canvas.jpg" alt="画布：主角、场景和道具连到每个镜头" width="100%"></p>

整部片子摊开在一张画布上。主角、场景和道具都和用到它们的镜头连着线，换掉其中一个，只有相关的镜头会提示重拍。

| | |
|---|---|
| **主角、场景、道具**<br>在素材库里存一次，每个项目都能用。 | **多图合成首帧**<br>最多选十张图，写一句怎么摆，确认价格后合成这个镜头的第一帧。 |
| **定格改图**<br>从任意一版里免费截一帧，一句话改好，再从这一帧重新开拍。 | **只重拍几秒**<br>只重做圈出的那一段，其余画面和声音保留。可灵 3.0 和 Seedance 2.5 可以重拍任意位置。 |
| **先样片，后正片**<br>先出 480p 样片，满意的再出 1080p。仅支持 Seedance 2.5，尚未用付费调用实测。 | **分组、搜索、小地图**<br>镜头按段收起，台词、地点、备注都能搜到并直接跳过去。 |

## ✨ 为什么用它

| | |
|---|---|
| 🧑‍🎤 **自己的角色**<br>品牌 IP、店主、主持人都能建成角色，上传照片或一键生成三视图，所有镜头同一张脸；不指定角色时，每条视频现设计一个新人物。 | 🛍️ **带货成片**<br>用商品图和卖点生成 9:16 竖屏视频，带配音、字幕、品牌标识和片尾。结尾可加价格卡（约 5 秒），卖点逐条做合规校验。 |
| 🎞️ **逐镜头审核**<br>每段生成完先审，不满意写一句意见只重做这一段，历史版本随时切回。 | 💰 **成本看得见**<br>开拍前估价，每个镜头、每次配音都记账；单片预算、每月额度，超了就停。 |
| 🏢 **多客户**<br>账号密码登录，每个客户一个工作区，数据隔离、额度分开算。 | 🔌 **选择模型**<br>支持可灵、Seedance 和多家聚合平台。常规成片可配置后备模型，特效短片只使用你确认的模型。 |
| ✍️ **先调研再写稿**<br>写稿前先整理素材卡（事实、数字、真实案例），只用有把握的内容；主编审稿按具体性、信息量、新意打分，去掉套话。 | ⏱️ **音画对齐**<br>先把每段旁白合成出来量真实时长，再定每个镜头多长，画面不再比配音短一截。 |

### 电商带货

[<img align="left" src="site/media/price-card.jpg" alt="播放价格卡（约 5 秒）" width="110">](https://myccarl.github.io/ai-shortVideo-pipeline/media/price-card.mp4)

**[播放价格卡样例（约 5 秒）](https://myccarl.github.io/ai-shortVideo-pipeline/media/price-card.mp4)**

上传商品图和卖点，套用品牌包，生成带配音、字幕和标识的竖屏视频。片尾价格卡在本地渲染，卖点依次出现，价格滚动定格，无需额外调用模型。

<br clear="left">

## 🆚 和常见方案比

| | myAiVideos | 通用一键成片工具 | 商业 SaaS |
|---|:---:|:---:|:---:|
| 私有部署，数据在自己手里 | ✅ | ✅ | — |
| 自建角色，跨镜头长相一致 | ✅ | — | 部分 |
| 逐镜头审核与重生成 | ✅ | — | 部分 |
| 带货成片 + 品牌包 | ✅ | — | ✅ |
| 多客户工作区与月度额度 | ✅ | — | ✅ |
| 每一笔模型花费可追溯 | ✅ | — | 部分 |
| 费用 | 只付模型调用费 | 只付模型调用费 | 按月订阅 |

> 不想先部署？[在线体验](https://myccarl.github.io/ai-shortVideo-pipeline/demo/) 用示例数据把每个页面都点一遍，不花钱。想不花钱跑通完整流程，本地设 `WEB_FAKE_PIPELINE=1` 即可（见下文）。

## 桌面测试版

只想用商品图和卖点做带配音、字幕的竖屏视频？桌面版内置 Python、网页和 FFmpeg，安装后无需 Docker。需要专业画布、特效模板、多人协作或片尾价格卡，请[部署完整工作台](#快速开始)。

| 系统 | 直接下载 | 安装与使用 |
| --- | --- | --- |
| Windows x64 | [Windows 安装包 (.exe)](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/ShortVideoStudio-Windows-x64.exe) | 双击运行安装程序。密钥由 Windows DPAPI 加密保存在本机。 |
| Apple 芯片 Mac，macOS 15 及以上 | [Mac 磁盘映像 (.dmg)](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/ShortVideoStudio-arm64.dmg) | 打开 DMG，把「短视频工作台」拖到「应用程序」。用菜单栏的「短视频」重新打开或退出。密钥保存在登录钥匙串。 |

安装前请核对 [SHA-256 校验值](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/SHA256SUMS.txt)。Windows 安装包未做代码签名，Mac 应用只有临时签名，未使用 Apple Developer ID 签名，也未公证，系统可能阻止运行。可查看[版本说明与 FFmpeg 源码](https://github.com/myccarl/ai-shortVideo-pipeline/releases/tag/desktop-v0.1.0-beta.1)，或从源码构建 [Mac 版](desktop/macos.md)和 [Windows 版](scripts/build_desktop.py)。

作品和日志默认保存在用户主目录下的「短视频工作台」文件夹。两种桌面版都需要在「设置」中填入自己的 DeepSeek、智谱 GLM、可灵和火山引擎语音密钥。实际生成需要联网，服务商可能收费。

## 快速开始

### 环境要求

- Docker Desktop ≥ 24
- Node.js ≥ 20（仅前端开发用）
- Python ≥ 3.11（仅本地直跑 / 跑测试用）

### 一键启动

```bash
# 1. 克隆并准备环境变量
git clone https://github.com/myccarl/ai-shortVideo-pipeline.git
cd ai-shortVideo-pipeline
cp .env.example .env
# 编辑 .env，至少填入 AI 模型 API key

# 2. 启动后端（postgres + redis + orchestrator + worker）
docker compose up -d postgres redis orchestrator worker

# 3. 跑数据库迁移
docker compose exec -T orchestrator alembic upgrade head

# 4.（可选）启动 Java 网关
docker compose up -d gateway

# 5. 启动前端
cd sl-vue && npm install && npm run dev
```

健康检查：

- Python API：<http://localhost:8000/health>
- Java Gateway：<http://localhost:8080/actuator/health>
- 前端：<http://localhost:5173>

### 本机启动 Web 工作台（无需飞书 / 支持本地零成本假管线）

不接飞书即可在电脑浏览器完成**新建选题 → 写稿选方案 → 编辑分镜 → 逐段生成与审核 → 成片播放下载与 1–10 打分**全流程：

```bash
# 1. 启动 PostgreSQL（或使用已有实例）并执行数据库迁移
docker compose up -d postgres
alembic upgrade head

# 2. 启动后端 FastAPI（本地联调可加 WEB_FAKE_PIPELINE=1 开启假管线模式，无需外部 API Key）
WEB_FAKE_PIPELINE=1 uvicorn main_v2:app --host 0.0.0.0 --port 8000 --reload
# 账号：客户用用户名和密码登录，每个客户一个工作区，可设每月额度。先创建第一个管理员（只需一次）：
#   python scripts/create_account.py --username <用户名> --admin
# 之后在「客户管理」页面添加客户和账号。
# 安全说明：未设置 WEB_ACCESS_TOKEN 时仅放行本机回环地址（127.0.0.1 / ::1），非本机访问一律返回 401。
# 局域网/生产环境部署时请在服务端设置 WEB_ACCESS_TOKEN，并在页面右上角「访问令牌」按钮中输入（仅存于浏览器 localStorage）。
# 切勿在生产构建中配置 VITE_WEB_ACCESS_TOKEN（Vite 会将 VITE_* 变量打入前端 JS 产物，该变量仅供本机开发使用）。

# 3. 新开终端启动前端 Vue 3 工作台
cd sl-vue
cp .env.example .env   # 默认 VITE_USE_MOCK=false，Vite 自动将 /api 代理到 http://localhost:8000
npm install
npm run dev
```

打开浏览器访问 <http://localhost:5173> 即可使用工作台。顶部「带货视频」可在同一页面做电商带货视频（见下文）。
> **提示**：`WEB_FAKE_PIPELINE=1` 会将 LLM / 可灵 / TTS / BGM 替换为本地确定性模拟，并用 `ffmpeg` 现场合成可播放的 9:16 MP4 与封面图，仅用于本机演示与自动化测试，**严禁在生产环境开启**。

详细步骤、不同场景启动方式、故障排查见 [`docs/启动-停止脚本.md`](docs/启动-停止脚本.md)。

### 配置说明

核心环境变量（完整列表见 `.env.example`）：

| 变量 | 用途 |
|---|---|
| `DEEPSEEK_API_KEY` | 文本 LLM |
| `GLM_API_KEY` | 多模态审核 |
| `KLING_API_KEY` | 可灵新版接口（默认视频模型 4.0 Flash，及 3.0）|
| `KLING_IMAGE_API_KEY` | 可灵 Image 4.0 生图（图片和视频分开计费，可单独配；留空用 `KLING_API_KEY`）|
| `KLING_ACCESS_KEY` / `KLING_SECRET_KEY` | 旧版可灵接口（2.5 Turbo 等），只在选用旧模型时需要 |
| `VISUAL_IMAGE_PROVIDER` / `VISUAL_VIDEO_PROVIDER` | 代码默认值为 `kling_image3` / `kling4_flash`。`.env.example` 中两项均为 `kling`，复制后请核对 `.env` 中的实际配置。|
| `VIDEO_PROVIDER_FALLBACK` | 常规成片的后备视频模型顺序，特效短片不自动切换，如 `kling,atlascloud`（留空不回退）|
| `DOWNLOAD_ALLOW_FAKE_IP_DNS` | 本机代理是假 IP 模式（198.18.0.0/15）时仍允许下载结果；不用这类代理可设 `false` |
| `ATLASCLOUD_API_KEY` | 可选 Atlas Cloud Media API 后端；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `atlascloud` 时使用 |
| `MUAPI_API_KEY` | 可选 MuAPI [Seedance 2 图生视频接口](https://muapi.ai/seedance-2)后端；当 `VISUAL_VIDEO_PROVIDER` 设为 `muapi` 时使用 |
| `UBERLLM_API_KEY` | 可选 [MartLLM](https://martllm.com/docs/media) 后端（一个 key 同时调用图片和视频模型）；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `uberllm` 时使用 |
| `OPENROUTER_API_KEY` | 可选 [OpenRouter](https://openrouter.ai) 后端（图片 `/api/v1/images` 与视频 `/api/v1/videos`）；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `openrouter` 时使用 |
| `WANYOU_API_KEY` | 可选 [万有引力 API（`lxmone.xyz`）](https://lxmone.xyz) 后端（图片 `/v1/images/*` 及 Seedance 2.5 / 2.0、Wan 3.0、MiniMax H3 视频 `/v1/videos`）；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `wanyou` 时使用 |
| `IMAGINE_API_KEY` | 可选 [ImagineArt](https://platform.imagine.art/docs) 后端（imagineart-2.0 生图、Seedance / Kling 视频，一个 key 通用）；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `imagineart` 时使用 |
| `LOOPLING_API_KEY` | 可选 [loopling](https://loopling.ai/developers?lang=zh) 图生视频后端（Seedance、Kling 等模型，一个 key 通用，[获取 key](https://loopling.ai/developers/keys?lang=zh)）；当 `VISUAL_VIDEO_PROVIDER` 设为 `loopling` 时使用 |
| `FLIQ_API_KEY` | 可选 [Fliq](https://letsfliq.com/docs) Seedance 2.5 图生视频后端；当 `VISUAL_VIDEO_PROVIDER` 设为 `fliq` 时使用 |
| `PIXELROUTER_API_KEY` | 设置 VISUAL_IMAGE_PROVIDER=pixelrouter 启用付费生图。默认模型 auto，PIXELROUTER_MAX_USD 每张上限 0.10 美元。只有允许通过临时链接共享角色图时才启用 PIXELROUTER_UPLOAD_REFERENCES（两小时过期）。 重试时请使用相同的请求和输出路径。请妥善保管旁边的 .pixelrouter.json 回执（可能包含临时参考图链接），下载完成后会自动删除。丢弃失败的回执或更改输入前，请先核对平台记录。 |
| `ATLARA_API_KEY` | 可选 [Atlara](https://atlara.ai) 文生图后端（兼容 OpenAI 的图片接口，FLUX.2 模型）；当 `VISUAL_IMAGE_PROVIDER` 设为 `atlara` 时使用 |
| `AI_API_KEY` | 可选 [AI API (aiapi.network)](https://aiapi.network) 文生图后端（兼容 OpenAI 的图片接口）；当 `VISUAL_IMAGE_PROVIDER` 设为 `aiapi_network` 时使用。仅文生图：不发送负面提示词；带角色或商品参考图的请求会在提交前报错，不扣费。默认的 `z-image-turbo` 只读取提示词的前 800 个字符，可用 `AIAPI_NETWORK_IMAGE_MODEL` 换其他模型 |
| `HOPBASE_API_KEY` | 可选 [HopBase](https://hop-base.com/en/docs/media/gpt-image) 文生图后端。设置 `VISUAL_IMAGE_PROVIDER=hopbase`，使用 GPT Image (all models) 分组的密钥。`HOPBASE_IMAGE_MODEL` 默认为 `gpt-image-2`。忽略负面提示词，带参考图的请求会在提交前报错。可用 `IMAGE_COST_CNY` 设置工作台的单张估算费用。 |
| `VOLCENGINE_TTS_*` 或 `MINIMAX_TTS_*` | 语音合成 |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | 链路观测（可选）|
| `GATEWAY_AUTH_JWT_SECRET` | Java 网关 JWT 签名（≥ 32 字节）|

## 功能详解

- **特效短片**支持 [24 款模板](config/effect_templates.yaml)。选好模型、时长和画幅后确认报价。已提交的任务可免费取回待返回的结果，重新付费生成需要再次确认。
- **七层管线架构**：选题（L1）→ 创意（L2）→ 视觉（L3）→ 音频（L4）→ 后期（L5）→ 分发（L6）→ 优化（L7），层间解耦、可独立替换
- **多模型 failover + 熔断**：Java 网关聚合 DeepSeek / Qwen / GLM，Resilience4j 熔断保护，模型故障自动切换
- **AI 一致性治理**
  - Prompt 锚定：多段视频主体视觉一致性
  - CLIP 图文一致性门控：拦截跑题关键帧
  - 音画同步自动救援：4 档策略（音频变速 / 视频补齐 / 旁白重写）
- **全链路可观测**：trace_id 跨 Java/Python 双语言透传，Langfuse 调用树观测
- **计量与限流**：AOP 切面无侵入统计 token / 成本，按租户聚合
- **可插拔视觉后端**：文生图、图生视频模型按配置切换（`VISUAL_IMAGE_PROVIDER` / `VISUAL_VIDEO_PROVIDER`），常规成片可按顺序回退（`VIDEO_PROVIDER_FALLBACK`）。视频：可灵 4.0 Flash（默认）/ 3.0 / 2.5、Atlas Cloud、MuAPI、MartLLM、Fliq、OpenRouter、万有引力、ImagineArt、loopling；文生图：可灵 Image 4.0（默认）/ 3.0、Atlas Cloud、MartLLM、Atlara、AI API (aiapi.network)、HopBase、OpenRouter、万有引力、ImagineArt。不支持的参数直接报错、不偷偷改，每段记成本
- **安全下载**：所有第三方后端的结果都经同一个模块（`safe_download`）下载：只认 https、只连公网地址、每次跳转重新校验、API key 只发给服务商自己的域名、限制大小、校验 MP4 / 图片文件头
- **画布**：主角、场景、道具可复用，多图合成首帧，定格改图，片段重拍，先样片后正片，镜头分组、搜索和小地图（见 [画布](#-画布)）
- **中断后续跑**：成片途中服务重启，点「续跑」会回到第一个还没通过的镜头。已经拍好的镜头直接回到待审核，不重拍、不重复扣费；视频接口那边还没取回的任务会先取回
- **电商带货视频**：商品图 + 卖点 → 9:16 带货成片（配音、字幕、价格牌，结尾可选价格卡），含宣传语合规检查，付费步骤可断点续跑（`pipeline/ecommerce_video`）。命令行和网页工作台「带货视频」页都能用：网页上传商品图、设预算、看进度，完成后直接播放、下载或续跑
- **发布数据回流**：把创作者后台导出的作品数据（抖音 / 视频号，`.xlsx` / `.csv`）直接发给飞书机器人，按标题对应到生成的视频，自动标记爆款，反哺选题（L1）和爆款结构库（L2）。见 [`docs/metrics-import.md`](docs/metrics-import.md)
- **生产化能力**：SSE 实时进度、单段重生成、滚动日志归档

## 技术栈

| 层 | 组件 |
|---|---|
| 编排（Python） | FastAPI · asyncio · Pydantic · SQLAlchemy(asyncpg) · Alembic · ARQ |
| 网关（Java） | Spring Boot 3.5 · WebClient · Resilience4j · Caffeine · Prometheus |
| 前端 | Vue 3 · Vite · Vue Flow · Pinia · Tailwind |
| 数据 | PostgreSQL · Redis · MinIO |
| 可观测 | Langfuse · trace context propagation |
| AI 模型 | DeepSeek · Zhipu GLM-4V · 可灵（2.5 / 3.0 / 4.0 Flash）· 可选后端接入 Seedance 2.x 等 · 火山引擎 / MiniMax TTS · faster-whisper |
| 容器 | Docker Compose |

## 架构总览

```
                +----------------+
                |   前端 / 飞书  |
                +--------+-------+
                         |
                +--------v-------+
                |  Java Gateway  |  JWT / TraceId / Router / Breaker / Meter
                +--------+-------+
                         |
                +--------v-------+
                |  FastAPI 编排  |  webhook · session · 任务编排
                +--+---------+---+
                   |         |
        +----------v---+   +-v-----------+
        |  ARQ Worker  |   | 7 层流水线  |
        +-----+--------+   +-+-----------+
              |              |
   +----------v--+    +------v-----------------+
   | Redis(队列) |    | DeepSeek / Kling / TTS |
   +-------------+    +------------------------+
```

更多细节见 [`architecture.md`](architecture.md)。

## 项目结构

```
myAiVideos/
├── api/                  FastAPI 路由（webhook、storyboard、clip、网页工作台、带货视频任务）
├── config/               配置、Skill 模板、角色、风格
├── core/                 trace context、langfuse 客户端、日志、调度
├── db/                   SQLAlchemy 模型、Alembic 迁移
├── integrations/         外部模型客户端封装
├── services/             与渠道无关的服务：生成编排、角色资产、发布数据回流、网页带货任务
├── pipeline/             独立的带货视频管线（ecommerce_video、product_video）
├── motion/               价格卡动效（HyperFrames，见 motion/README.md）
├── site/                 官网（GitHub Pages）
├── skills/               智能体技能（短视频分镜）
├── layers/               七层管线主体
│   ├── L1_trending/      选题：热搜抓取与排序
│   ├── L2_creative/      创意：脚本生成、Prompt 编排、锚定
│   ├── L3_visual/        视觉：文生图、图生视频、CLIP 一致性；providers/ 为后端注册表
│   ├── L4_audio/         音频：TTS、混音、时长规划
│   ├── L5_postprod/      后期：音画同步、救援、字幕、封面
│   ├── L6_distribution/  分发：成片回传发布卡片（发布需手动）
│   └── L7_optimization/  优化：质量评分、数据回流
├── scripts/              运维脚本、回填脚本
├── sl-vue/               Vue 3 前端
├── gateway/              Java Spring Boot 网关（见 gateway/README.md）
├── tests/                pytest 测试
├── docs/                 模块文档
├── docker-compose.yaml   多容器编排
├── Dockerfile            Python 镜像
└── main_v2.py            FastAPI 入口
```

## 文档目录

- [`architecture.md`](architecture.md) —— 总体架构与数据流
- [操作使用手册](docs/操作使用手册.md)（[English](docs/operations-manual.md) · [Русский](docs/operations-manual.ru.md)）涵盖商家工单与交付、飞书接入、测试和日常维护。
- [`docs/启动-停止脚本.md`](docs/启动-停止脚本.md) —— 跨平台启停 / 日志 / 排障指南
- [`gateway/README.md`](gateway/README.md) —— Java 网关（鉴权 / 路由 / failover / 熔断 / 计量）
- [`docs/metrics-import.md`](docs/metrics-import.md) —— 发布数据回流：飞书 / 网页接口 / 命令行导入，以及如何对应到视频
- [`docs/adding-a-visual-backend.md`](docs/adding-a-visual-backend.md) —— 接入新的文生图 / 视频后端（提交服务商 PR 前请先读，英文）

## 开发

### 跑测试

```bash
# 容器内
docker compose exec -T orchestrator pytest tests/ -q

# 或本机（Python 3.11+，PATH 里有 ffmpeg），不需要 API key，也不联网
pip install -r requirements.txt
pytest -q
```

每个 PR 和每次推送到 `main` 都会自动跑 CI（[`.github/workflows/tests.yml`](.github/workflows/tests.yml)）：Python 3.11 / 3.12 后端测试，以及前端类型检查和单元测试。

### 真实端到端冒烟脚本（`scripts/smoke_real_e2e.py`）

> ⚠️ **费用提示：会产生真实 API 费用！** 不带 `--fake` 运行该脚本会直接调用真实的 LLM、可灵视频生成与语音合成 API 并产生费用。务必设置 `--max-cost`（人民币上限），预估成本超过上限时脚本会直接拒绝运行。

```bash
# 真实 API 端到端冒烟（不经过飞书和 Web，直接调用 orchestrator；限制 2 段、预算上限 ¥5）
python scripts/smoke_real_e2e.py \
  --theme "为什么很多人越自律越焦虑" \
  --style hot_news_commentary \
  --clips 2 \
  --max-cost 5

# 零成本本地假管线演练（不调付费 API，但仍真实走完转场、混音、响度与字幕流程）
python scripts/smoke_real_e2e.py \
  --theme "为什么很多人越自律越焦虑" \
  --clips 3 \
  --choice 2 \
  --max-cost 5 \
  --fake
```

运行完成后，会在成片同目录输出最终 MP4 以及 `quality_report.json`、`quality_report.md`（包含响度、字幕、转场等指标与所有降级告警）。

### 视频模型 A/B 对比（`scripts/ab_providers.py`）

> ⚠️ **费用提示：不带 `--fake` 会调用多家付费视频模型。** `--max-cost` 必填，预估超出直接拒绝运行；单价未核实的模型会单独提示。

同一份分镜、同一组首帧和角色参考图、同一条配音和后期，只换视频模型；输出各家成片、`ab_report.md` 和可盲评的 `ab_compare.html`（并排同步播放，先打分再揭晓模型名）。

```bash
# 零成本演练
python scripts/ab_providers.py --fake --storyboard scripts/ab_storyboards/sample_3clips.json \
  --providers kling,kling3,kling4_flash,atlascloud --max-cost 50
# 真实对比（需在 .env 配好对应密钥，可灵新版接口要 KLING_API_KEY）
python scripts/ab_providers.py --storyboard scripts/ab_storyboards/sample_3clips.json \
  --providers kling,kling4_flash --max-cost 30
```

可选模型与能力见 Web「新建项目」页的「视频模型」下拉，或 `docs/round2_report.md` 的能力表。

### 电商带货视频（`scripts/make_ecom_video.py`）

> ⚠️ **费用提示**：不带 `--fake` 会调用付费的视觉理解、写稿、文生图、图生视频和配音接口，请用 `--budget` 设上限。

```bash
python scripts/make_ecom_video.py --fake \
  --title "冲锋裤男秋冬加绒加厚直筒休闲运动裤" \
  --details "加绒加厚，软壳面料，直筒版型" \
  --images path/to/pants.webp --price "¥89" --price-note "到手价"
```

产物在 `output/ecommerce/<job_id>/`（`final.mp4`、`cover.jpg`、`report.json`）。同一 `--job-id` 再次运行会断点续跑，已生成的付费镜头不会重复扣费。

**网页工作台**：打开「带货视频」→「新建带货视频」，填标题和卖点，上传 1–6 张商品图（jpg / png / webp，单张 ≤ 10MB），选视频模型和预算（上限 50 元），提交即开始。

- 详情页显示 8 个阶段的进度，完成后可播放、下载，并列出费用明细和提示（商品图上抹掉的贴纸、合规提示、成片检查问题）。
- 失败、等待视频接口返回、或服务重启中断的任务有「继续生成」按钮，从中断处续跑，已生成的付费镜头不重复扣费。
- 命令行脚本做的任务也会列出（只读）。同一时间只跑一个生成任务，与普通视频项目共用。
- 开 `WEB_FAKE_PIPELINE=1` 时全流程在本机零成本跑通。
- 片尾可选配卖点价格卡（约 5 秒），最多展示三条卖点，价格滚动定格。本机渲染不另收费。需安装 Node 22.19+ 和 Chrome，并执行 `cd motion && npm ci --ignore-scripts`。缺少依赖时，工作台会关闭该选项并说明原因。Docker 镜像已包含这三样，重新构建即可（`docker compose build orchestrator`）。
- 接口：`/api/v1/web/ecom`（`options`、`jobs`、`jobs/{id}`、`jobs/{id}/resume`、`jobs/{id}/video`）。

### 导入发布数据（`scripts/import_metrics.py`）

```bash
python scripts/import_metrics.py 抖音作品数据.xlsx --dry-run   # 只看匹配结果，不写库
python scripts/import_metrics.py 抖音作品数据.xlsx
```

把文件直接发给飞书机器人，或调用 `POST /api/v1/web/metrics/import`，效果相同。

### 修改 Python 代码后

```bash
docker compose build orchestrator
docker compose up -d --force-recreate --no-build orchestrator worker
```

> 注意：`docker compose restart` **不会**重新构建镜像，源代码改动需走上面两步。

### 数据库迁移

```bash
docker compose exec -T orchestrator alembic upgrade head
# 创建新迁移
docker compose exec -T orchestrator alembic revision -m "your message"
```

### 官网与在线体验（GitHub Pages）

官网源文件在 `site/`。只读演示（`VITE_DEMO=1`）使用离线数据快照，部署在 `demo/` 下，无需后端。首次部署在 Settings → Pages → Source 选择 GitHub Actions，后续由 Pages 工作流在 `main` 有相关变更时发布。

```bash
# 重新录演示数据，示例画面在 scripts/demo/media/
# 需要价格卡的运行环境：Node 22.19+、Chrome，以及 cd motion && npm ci --ignore-scripts
python scripts/demo/record_snapshot.py
# 本地预览演示模式
cd sl-vue && VITE_DEMO=1 npx vite
```

官网可用 `?lang=zh`、`?lang=en` 或 `?lang=ru` 切换语言。首屏按当前语言播放 30 秒宣传片，对应 `site/media/promo-{zh,en,ru}.mp4`。Pages 构建时把工作台预览素材从 `sl-vue/src/assets/effects/` 复制到 `media/effects/`，供特效区使用。成片样例及三语标题和标签由 `site/media/showcase.json` 管理。

## 贡献

欢迎提交 Issue 与 Pull Request。建议先通过 Issue 讨论较大改动的设计方向。

接入新的文生图 / 视频服务商，请按 [`docs/adding-a-visual-backend.md`](docs/adding-a-visual-backend.md)：新增一个自注册的模块、下载走 `safe_download`、如实声明能力和成本、测试全部 mock。CI 必须通过。

## License

MIT —— 详见 [`LICENSE`](LICENSE)。

## 致谢

本项目集成了多个优秀开源模型与商业 AI 服务，包括但不限于：DeepSeek、智谱 GLM、可灵 AI、火山引擎 TTS、faster-whisper、Langfuse、Resilience4j。
