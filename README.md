<div align="center">

<img src="docs/media/banner.en.webp" alt="myAiVideos · Open-source AI video studio" width="100%">

<h3>Animate a photo or turn a single idea into a finished film.</h3>

<p>Plan shots on a canvas, reuse characters, reshoot a few seconds or turn product photos into a product video.</p>

⭐ If myAiVideos saved you time, please [star the project on GitHub](https://github.com/myccarl/ai-shortVideo-pipeline). Every star encourages me to keep working on it.

[![Browse 24 effects](https://img.shields.io/badge/Explore-24_effects-ffd021?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects)
[![Live demo](https://img.shields.io/badge/Live_demo-Workbench-ff5c93?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/demo/)
[![Watch the 3-minute walkthrough on YouTube](https://img.shields.io/badge/Walkthrough-03%3A22-8fcbff?style=for-the-badge&labelColor=1e1e1e)](https://youtu.be/P93NH0ErwW4)
[![Website](https://img.shields.io/badge/Website-Showcase-1e1e1e?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/?lang=en)

[![Watch Travel in a Snap on YouTube with British English narration and English and Chinese subtitles](https://img.shields.io/badge/Travel_in_a_Snap-01%3A53-8fcbff?style=for-the-badge&labelColor=1e1e1e&logo=youtube)](https://youtu.be/3pTYo5gn92c)
[![Open the Travel in a Snap demo](https://img.shields.io/badge/Travel_in_a_Snap-Live_demo-ff5c93?style=for-the-badge&labelColor=1e1e1e)](https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=snap-trip)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE) [![Tests](https://github.com/myccarl/ai-shortVideo-pipeline/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/myccarl/ai-shortVideo-pipeline/actions/workflows/tests.yml) ![Python](https://img.shields.io/badge/Python-3.11+-3776ab) ![Vue](https://img.shields.io/badge/Vue-3-42b883)

**English** · [简体中文](README.zh-CN.md) · [Русский](README.ru.md) · [China mirror (AtomGit)](https://atomgit.com/myccarl/ai-shortVideo-pipeline)

**Desktop beta:** [Windows x64 (.exe)](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/ShortVideoStudio-Windows-x64.exe) · [Mac Apple silicon (.dmg)](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/ShortVideoStudio-arm64.dmg) · [Installation](#desktop-beta) · [Deploy the full workbench](#quick-start)

</div>

## ✨ Effect clips

Choose from **24 templates** for camera moves, lighting, transitions and product shots. Start with one photo for 18 effects. The other six use a start and end image, including **Whip pan** and all five transitions.

<table>
  <tr>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=orbit"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/orbit.webp"><img src="docs/media/effects/orbit.webp" width="210" alt="Orbit · 1 photo"></picture><br>Orbit</a></td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=neon"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/neon.webp"><img src="docs/media/effects/neon.webp" width="210" alt="Neon night · 1 photo"></picture><br>Neon night</a></td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=burn"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/burn.webp"><img src="docs/media/effects/burn.webp" width="210" alt="Burn through · 2 photos"></picture><br>Burn through</a> · 2 photos</td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=light_sweep"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/light_sweep.webp"><img src="docs/media/effects/light_sweep.webp" width="210" alt="Light sweep · 1 photo"></picture><br>Light sweep</a></td>
  </tr>
  <tr>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=dolly_zoom"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/dolly_zoom.webp"><img src="docs/media/effects/dolly_zoom.webp" width="210" alt="Dolly zoom · 1 photo"></picture><br>Dolly zoom</a></td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=first_snow"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/first_snow.webp"><img src="docs/media/effects/first_snow.webp" width="210" alt="First snow · 1 photo"></picture><br>First snow</a></td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=whip_pan"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/whip_pan.webp"><img src="docs/media/effects/whip_pan.webp" width="210" alt="Whip pan · 2 photos"></picture><br>Whip pan</a> · 2 photos</td>
    <td align="center" width="25%"><a href="https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=splash"><picture><source media="(prefers-reduced-motion: reduce)" srcset="sl-vue/src/assets/effects/splash.webp"><img src="docs/media/effects/splash.webp" width="210" alt="Splash · 1 photo"></picture><br>Splash</a></td>
  </tr>
</table>

These animations illustrate the templates. Click one to open it in the **read-only demo**. When you run the studio yourself, choose a supported duration (4–10 seconds) and aspect ratio (9:16, 1:1 or 16:9), then review the estimate. The selected model determines the result. Two-photo effects need end-frame support.

**[Browse all 24 effects →](https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects)** · [Watch the film samples](https://myccarl.github.io/ai-shortVideo-pipeline/?lang=en#showcase) · [Quick start](#quick-start)

## 🎬 Films made with myAiVideos

<!-- SHOWCASE:START  interim samples (3 shots, ~15 s each); full-length ones will replace them -->
| Story · cast "Lin Zhiqiu" | Explainer · pour-over coffee | Same topic, run again · cast "Lin Wan" |
|:---:|:---:|:---:|
| [<img src="site/media/dali-linzhiqiu.jpg" width="240" alt="Lin Zhiqiu">](https://myccarl.github.io/ai-shortVideo-pipeline/media/dali-linzhiqiu.mp4) | [<img src="site/media/coffee.jpg" width="240" alt="Pour-over coffee">](https://myccarl.github.io/ai-shortVideo-pipeline/media/coffee.mp4) | [<img src="site/media/dali-linwan.jpg" width="240" alt="Lin Wan">](https://myccarl.github.io/ai-shortVideo-pipeline/media/dali-linwan.mp4) |

<sub>Click a poster to play a three-shot sample. Each film combines Kling Image 4.0 keyframes, Kling 4.0 Flash clips, Chinese voiceover, music and captions. The two stories use the same premise with different leads.</sub>

| Keyframe (Image 4.0) | Portraits of cast characters | |
|:---:|:---:|:---:|
| <img src="site/media/still-coffee.jpg" width="200" alt="coffee keyframe"> | <img src="site/media/still-linzhiqiu.jpg" width="200" alt="Lin Zhiqiu"> | <img src="site/media/still-linwan.jpg" width="200" alt="Lin Wan"> |
<!-- SHOWCASE:END -->

## 🎛️ The workbench

### Travel in a Snap · From one selfie to a 30-second comedy

One snap takes you from your desk to a riverside hot pot. Follow the English walkthrough to compare five scenes, edit dialogue, switch subtitles and fine-tune lip sync. The video includes English and Chinese subtitles.

**[Watch on YouTube (1:53)](https://youtu.be/3pTYo5gn92c) · [Open the read-only demo](https://myccarl.github.io/ai-shortVideo-pipeline/demo/#/effects?use=snap-trip)**

[<img src="site/media/snap-trip-walkthrough.jpg" width="720" alt="Watch Travel in a Snap on YouTube with British English narration and English and Chinese subtitles">](https://youtu.be/3pTYo5gn92c)

[00:17 Choose a selfie](https://youtu.be/3pTYo5gn92c?t=17) · [00:22 Compare five scenes](https://youtu.be/3pTYo5gn92c?t=22) · [00:36 Edit dialogue and subtitles](https://youtu.be/3pTYo5gn92c?t=36)<br>
[01:03 Check lip sync](https://youtu.be/3pTYo5gn92c?t=63) · [01:18 Watch the short](https://youtu.be/3pTYo5gn92c?t=78)

### Walkthrough · From four photos to a 30-second restaurant ad

Huamei Bistro sent four photos. Follow the brief to the canvas, find the shot where the cook pours hot water into the pot, then try an earlier entrance for the owner while keeping the original cut.

[<img src="site/media/huamei-walkthrough.en.jpg" width="720" alt="Watch the Huamei Bistro walkthrough on YouTube, 3:22. English narration and captions over the Chinese interface.">](https://youtu.be/P93NH0ErwW4)

[00:15 Write the brief](https://youtu.be/P93NH0ErwW4?t=15) · [00:43 Test the motion](https://youtu.be/P93NH0ErwW4?t=43) · [01:13 Find shot 8 on the canvas](https://youtu.be/P93NH0ErwW4?t=73)<br>
[01:36 Try another opening](https://youtu.be/P93NH0ErwW4?t=96) · [01:52 Check reuse and credits](https://youtu.be/P93NH0ErwW4?t=112) · [02:52 Watch the finished ad](https://youtu.be/P93NH0ErwW4?t=172)

We edited the footage, added voiceover and captions locally, then imported the cut for review. Branching requires creative mode.

### From a client order to delivery · Phase 7

For example, at **00:06.200** a café owner asks for a shot of milk being poured and a new weekend dine-in price of ¥16.90 per cup. The editor can jump to shot 2 from the comment, make the changes and send both versions back for comparison.

| Step | What you can do |
|---|---|
| Order and script | Create a shop profile and open an order for one product. Record permissions, budget and revision rounds. Confirm a three-shot script or register an existing cut. |
| Commercial canvas | Review an authorized MP4 as a whole. On eligible three-shot Web projects, replace footage and rebuild the price card. With registered local shots, layers and tracks, edit the sequence, visuals, transitions, captions, voiceover, music and sound effects. Save a new version. |
| Mobile review | Clients can send one list of comments on moments, ranges or the whole video without a studio account. Track each request, send a revision and let the client compare versions and confirm the changes. |
| Approval and delivery | Check the film, both covers and post copy. Enable downloads separately after final approval. Record receipt, publication, income, expenses and time, then open another order for the same shop. |

Merchant features are off by default. Enable them per workspace for individual accounts. The public demo omits the client page. To share a link, serve the review page over trusted HTTPS at an address the client’s phone can reach.

[Setup and walkthrough](docs/operations-manual.md#phase-7) · [Mobile review](docs/client-review.en.md) · [Approval, delivery and repeat orders](docs/merchant-delivery.en.md)

### Explore the studio

[![Workbench with creation tools and recent projects](site/media/workbench.en.jpg)](https://myccarl.github.io/ai-shortVideo-pipeline/demo/)

[Explore the workbench](https://myccarl.github.io/ai-shortVideo-pipeline/demo/) with sample projects. Start from a topic, a reference video or product photos. The studio and review page support English, Chinese and Russian. Switching languages leaves the video, copy and comments in their original language.

## 🎨 The canvas

<p align="center"><img src="site/media/canvas.en.jpg" alt="The canvas: lead, places and props linked to every shot" width="100%"></p>

The whole film sits on one canvas. The lead, places and props are linked to each shot. Change one and the canvas flags only the affected shots for a reshoot.

| | |
|---|---|
| **Lead, places and props**<br>Save them once in the library and reuse them across projects. | **Combine pictures into a first frame**<br>Pick up to ten pictures, say how they should sit together, and confirm the price. |
| **Edit a still, then reshoot**<br>Grab a frame from any take for free, change it with one sentence, and film again from there. | **Reshoot a few seconds**<br>Only the marked part is redone; the rest and the sound stay. Kling 3.0 and Seedance 2.5 can redo any part. |
| **Drafts first, finals later**<br>Shoot 480p drafts, then turn the ones you like into 1080p. Seedance 2.5 only, and not yet tried with a paid call. | **Groups, search and a minimap**<br>Fold shots into groups and jump to any line, place or note. |

## ✨ Why use it

| | |
|---|---|
| 🧑‍🎤 **Your own characters**<br>Brand mascots, shop owners, hosts: upload photos or generate a turnaround once, and every shot keeps the same face; with none picked, each video casts a new person. | 🛍️ **Product videos**<br>Turn product photos and selling points into a 9:16 video with voiceover, captions, a logo and an end card. Add an optional price card lasting about 5 seconds. Each claim is checked for compliance. |
| 🎞️ **Per-shot review**<br>Each clip waits for your OK; a one-line note regenerates just that clip, and earlier takes stay one click away. | 💰 **Costs in plain sight**<br>An estimate before anything is generated, every clip and voice line on the bill, per-video budgets and monthly limits. |
| 🏢 **Multi-customer**<br>Username/password sign-in, one workspace per customer, isolated data and separate limits. | 🔌 **Choose a model**<br>Configure Kling, Seedance or other providers. Regular films can use ordered fallback. Effect clips stay on the model you chose. |
| ✍️ **Research, then write**<br>Before writing, a fact sheet (facts, numbers, real cases) is gathered and only what is solid gets used; an editor pass scores drafts on specificity, information and freshness and strips stock phrases. | ⏱️ **Picture fits the voice**<br>Each line of narration is synthesized and timed first, and every shot is sized to it, so the video no longer ends before the voiceover. |

### Product videos

[<img align="left" src="site/media/price-card.jpg" alt="Play the price card (about 5 seconds)" width="110">](https://myccarl.github.io/ai-shortVideo-pipeline/media/price-card.mp4)

**[Watch the price card (about 5 seconds)](https://myccarl.github.io/ai-shortVideo-pipeline/media/price-card.mp4)**

Add your logo, colours and selling points to a vertical video. The closing card animates the price locally without an extra model call.

<br clear="left">

## 🆚 Compared with the usual options

| | myAiVideos | Generic one-click generators | Commercial SaaS |
|---|:---:|:---:|:---:|
| Self-hosted, your data stays yours | ✅ | ✅ | — |
| Custom characters, consistent across shots | ✅ | — | Partly |
| Per-shot review and regeneration | ✅ | — | Partly |
| Product videos + brand kits | ✅ | — | ✅ |
| Customer workspaces and monthly limits | ✅ | — | ✅ |
| Every model charge traceable | ✅ | — | Partly |
| Pricing | Model API costs only | Model API costs only | Monthly subscription |

> Not ready to deploy? The [live demo](https://myccarl.github.io/ai-shortVideo-pipeline/demo/) lets you click through every page on sample data, free. To run the whole flow locally at zero cost, set `WEB_FAKE_PIPELINE=1` (see below).

## Desktop beta

Turn product photos and selling points into a vertical video with voiceover and captions. The desktop app bundles Python, the web UI and FFmpeg, so you don't need Docker to run it. For the canvas, effect templates, team workspaces or closing price cards, [deploy the full workbench](#quick-start).

| Platform | Direct download | Installation |
| --- | --- | --- |
| Windows x64 | [Windows installer (.exe)](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/ShortVideoStudio-Windows-x64.exe) | Run the installer. Windows DPAPI encrypts your keys locally. |
| Apple silicon Mac, macOS 15+ | [Mac disk image (.dmg)](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/ShortVideoStudio-arm64.dmg) | Open the DMG and drag **短视频工作台** to Applications. Use **短视频** in the menu bar to reopen the browser or quit. Keys stay in your login Keychain. |

Check the [SHA-256 checksums](https://github.com/myccarl/ai-shortVideo-pipeline/releases/download/desktop-v0.1.0-beta.1/SHA256SUMS.txt) before installing. The Windows installer is unsigned. The Mac app is ad-hoc signed but has no Developer ID signature or notarization. Your OS may block it. See the [beta release and FFmpeg sources](https://github.com/myccarl/ai-shortVideo-pipeline/releases/tag/desktop-v0.1.0-beta.1) or build from source for [Mac](desktop/macos.md) or [Windows](scripts/build_desktop.py).

Videos and logs are in `~/短视频工作台/` on Mac and `%USERPROFILE%\短视频工作台\` on Windows. Enter your own DeepSeek, Zhipu GLM, Kling and Volcengine Speech keys in **Settings**. Generating videos requires an internet connection and may incur provider charges.

## Quick Start

### Prerequisites

- Docker Desktop ≥ 24
- Node.js ≥ 20 (only for frontend development)
- Python ≥ 3.11 (only if running locally without Docker, or running tests on host)

### One-Click Start

```bash
# 1. Clone and prepare env
git clone https://github.com/myccarl/ai-shortVideo-pipeline.git
cd ai-shortVideo-pipeline
cp .env.example .env
# Edit .env to fill in at least the required AI provider API keys.

# 2. Start backend (postgres + redis + orchestrator + worker)
docker compose up -d postgres redis orchestrator worker

# 3. Run database migrations
docker compose exec -T orchestrator alembic upgrade head

# 4. (Optional) Start Java gateway
docker compose up -d gateway

# 5. Start frontend
cd sl-vue && npm install && npm run dev
```

Health checks:

- Python API: <http://localhost:8000/health>
- Java Gateway: <http://localhost:8080/actuator/health>
- Frontend: <http://localhost:5173>

### Local Web Workbench (No Feishu / Optional Zero-Cost Fake Pipeline)

You can run the full video creation workflow (New Project → Plan Selection → Storyboard Editing → Clip-by-Clip Review → Final Video Playback/Download & 1–10 Rating) directly in a desktop browser without Feishu:

```bash
# 1. Start PostgreSQL (or use an existing instance) and run migrations
docker compose up -d postgres
alembic upgrade head

# 2. Start FastAPI backend (set WEB_FAKE_PIPELINE=1 for local zero-cost ffmpeg-synthesized mock mode)
WEB_FAKE_PIPELINE=1 uvicorn main_v2:app --host 0.0.0.0 --port 8000 --reload
# Accounts: customers sign in with a username + password; each customer is a workspace with its own data
# and an optional monthly spending limit. Create the first administrator once:
#   python scripts/create_account.py --username <name> --admin
# then add customers and their accounts on the「客户管理」page.
# Security: when WEB_ACCESS_TOKEN is unset, only loopback requests (127.0.0.1 / ::1) are allowed without an
# account; non-loopback requests need an account (or WEB_ACCESS_TOKEN, entered on the sign-in page,
# which acts as an administrator). Do NOT put a production token in VITE_WEB_ACCESS_TOKEN
# (Vite bakes VITE_* vars into built JS files).

# 3. Start Vue 3 Web Workbench frontend (in another terminal)
cd sl-vue
cp .env.example .env   # VITE_USE_MOCK=false by default; proxies /api -> http://localhost:8000
npm install
npm run dev
```

Open <http://localhost:5173> in your browser. The **带货视频** tab in the header makes e-commerce product videos from the same page (see below).
> **Warning**: `WEB_FAKE_PIPELINE=1` replaces external LLM / Kling / TTS / BGM calls with deterministic local fakes and ffmpeg-synthesized MP4/JPG files. Never enable it in production.

For Windows / macOS / Linux specific scripts, scenario presets, and troubleshooting, see [`docs/启动-停止脚本.md`](docs/启动-停止脚本.md).

### Configuration

Core environment variables (full list in `.env.example`):

| Variable | Purpose |
|---|---|
| `DEEPSEEK_API_KEY` | Text LLM |
| `GLM_API_KEY` | Multimodal moderation |
| `KLING_API_KEY` | Kling's new API (default video model 4.0 Flash, and 3.0) |
| `KLING_IMAGE_API_KEY` | Kling Image 4.0 (images and video are billed separately, so it can be its own key; empty = `KLING_API_KEY`) |
| `KLING_ACCESS_KEY` / `KLING_SECRET_KEY` | Kling's legacy API (2.5 Turbo and older), only for those models |
| `VISUAL_IMAGE_PROVIDER` / `VISUAL_VIDEO_PROVIDER` | The code defaults to `kling_image3` / `kling4_flash`. Both values in `.env.example` are `kling`, so check your `.env` after copying. |
| `VIDEO_PROVIDER_FALLBACK` | Fallback order for regular film clips only, e.g. `kling,atlascloud` (empty = no fallback) |
| `DOWNLOAD_ALLOW_FAKE_IP_DNS` | Allow result downloads behind a local fake-IP proxy (198.18.0.0/15); set `false` if you don't use one |
| `ATLASCLOUD_API_KEY` | Optional Atlas Cloud Media API backend when `VISUAL_IMAGE_PROVIDER` or `VISUAL_VIDEO_PROVIDER` is `atlascloud` |
| `MUAPI_API_KEY` | Optional MuAPI [Seedance 2 image-to-video API](https://muapi.ai/seedance-2) backend when `VISUAL_VIDEO_PROVIDER` is `muapi` |
| `UBERLLM_API_KEY` | Optional [MartLLM](https://martllm.com/docs/media) backend (image and video models on one key) when `VISUAL_IMAGE_PROVIDER` or `VISUAL_VIDEO_PROVIDER` is `uberllm` |
| `OPENROUTER_API_KEY` | Optional [OpenRouter](https://openrouter.ai) backend (image `/api/v1/images` and video `/api/v1/videos`) when `VISUAL_IMAGE_PROVIDER` or `VISUAL_VIDEO_PROVIDER` is `openrouter` |
| `WANYOU_API_KEY` | Optional [WanYou API (`lxmone.xyz`)](https://lxmone.xyz) backend (image `/v1/images/*` and Seedance 2.5 / 2.0, Wan 3.0, MiniMax H3 video `/v1/videos`) when `VISUAL_IMAGE_PROVIDER` or `VISUAL_VIDEO_PROVIDER` is `wanyou` |
| `IMAGINE_API_KEY` | Optional [ImagineArt](https://platform.imagine.art/docs) backend (imagineart-2.0 images, Seedance / Kling video on one key) when `VISUAL_IMAGE_PROVIDER` or `VISUAL_VIDEO_PROVIDER` is `imagineart` |
| `LOOPLING_API_KEY` | Optional [loopling](https://loopling.ai/developers) image-to-video backend (Seedance, Kling and other models on one key, [get a key](https://loopling.ai/developers/keys)) when `VISUAL_VIDEO_PROVIDER` is `loopling` |
| `FLIQ_API_KEY` | Optional [Fliq](https://letsfliq.com/docs) Seedance 2.5 image-to-video backend when `VISUAL_VIDEO_PROVIDER` is `fliq` |
| `PIXELROUTER_API_KEY` | Select VISUAL_IMAGE_PROVIDER=pixelrouter for live images. PIXELROUTER_IMAGE_MODEL=auto, PIXELROUTER_MAX_USD=0.10 per image. Only enable PIXELROUTER_UPLOAD_REFERENCES for images you may share by temporary link (2 hours). Retry the same request at the same output path to recover a paid job. Keep the adjacent .pixelrouter.json receipt private (it may include a temporary reference URL). It is removed after download. Check provider activity before discarding a failed receipt or changing inputs. |
| `ATLARA_API_KEY` | Optional [Atlara](https://atlara.ai) text-to-image backend (OpenAI-compatible images API, FLUX.2 models) when `VISUAL_IMAGE_PROVIDER` is `atlara` |
| `AI_API_KEY` | Optional [AI API (aiapi.network)](https://aiapi.network) text-to-image backend (OpenAI-compatible images API) when `VISUAL_IMAGE_PROVIDER` is `aiapi_network`. Text only: negative prompts are not sent, and a request with a character or product reference image stops with an error before anything is charged. The default `z-image-turbo` reads the first 800 characters of a prompt; `AIAPI_NETWORK_IMAGE_MODEL` selects another model. |
| `HOPBASE_API_KEY` | Optional [HopBase](https://hop-base.com/en/docs/media/gpt-image) text-to-image backend. Set `VISUAL_IMAGE_PROVIDER=hopbase` and use a key in the GPT Image (all models) group. `HOPBASE_IMAGE_MODEL` defaults to `gpt-image-2`. Negative prompts are ignored and reference images are rejected before submission. Set `IMAGE_COST_CNY` for the workbench estimate. |
| `VOLCENGINE_TTS_*` or `MINIMAX_TTS_*` | Speech synthesis |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | Tracing (optional) |
| `GATEWAY_AUTH_JWT_SECRET` | JWT signing key for Java gateway (≥ 32 bytes) |

## Feature Details

- **Effect clips** use [24 templates](config/effect_templates.yaml). Choose a model, duration and framing, then confirm the price. Retrieving a pending result costs nothing extra. Starting another paid generation requires confirmation.
- **Seven-layer pipeline architecture**: Topic (L1) → Creative (L2) → Visual (L3) → Audio (L4) → Post-production (L5) → Distribution (L6) → Optimization (L7). Layers are decoupled and independently replaceable.
- **Multi-model failover + circuit breaker**: Java gateway aggregates DeepSeek / Qwen / GLM with Resilience4j protection; failed providers are automatically rotated.
- **AI consistency governance**
  - Prompt anchoring: maintain visual identity of subjects across video segments
  - CLIP text-image consistency gating: reject off-prompt keyframes early
  - Audio-video sync auto-rescue: 4-tier strategy (audio tempo / video pad / narration rewrite)
- **Full-stack observability**: `trace_id` propagated across Java/Python; Langfuse call-tree visibility.
- **Metering & rate limiting**: AOP aspect captures token / cost without code changes, aggregated by tenant.
- **Pluggable visual backends**: choose the image and video model by config (`VISUAL_IMAGE_PROVIDER` / `VISUAL_VIDEO_PROVIDER`), with optional fallback for regular films (`VIDEO_PROVIDER_FALLBACK`). Video: Kling 4.0 Flash (default) / 3.0 / 2.5, Atlas Cloud, MuAPI, MartLLM, Fliq, OpenRouter, WanYou, ImagineArt, loopling; image: Kling Image 4.0 (default) / 3.0, Atlas Cloud, MartLLM, Atlara, AI API (aiapi.network), HopBase, OpenRouter, WanYou, ImagineArt. Unsupported parameters fail loudly instead of being silently changed, and cost is tracked per clip.
- **Safe result downloads**: every third-party backend downloads through one module (`safe_download`): https only, public addresses only, every redirect re-checked, API keys sent only to the provider's own host, size limits, MP4 / image header checks.
- **Canvas**: lead, places and props as reusable assets, first frames combined from several pictures, still edits, partial reshoots, drafts then finals, shot groups, search and a minimap (see [The canvas](#-the-canvas)).
- **Resume after an interruption**: if the server restarts while a film is being made, **续跑** (Resume) goes back to the first shot you have not approved. A shot that is already filmed returns to review and is not filmed or paid for again; a video still running at the provider is collected first.
- **E-commerce product videos**: product photos + selling points → a 9:16 product video with voiceover, captions, price tag and an optional closing price card (`pipeline/ecommerce_video`), with claim compliance checks and resumable paid steps. Run it from the command line or from the **带货视频** page of the web workbench: upload photos, set a budget, watch progress, then play, download or resume.
- **Post-publish feedback loop**: send the creator-dashboard export (Douyin / WeChat Channels, `.xlsx` / `.csv`) to the Feishu bot; rows are matched to generated videos by title, viral videos are flagged automatically and feed topic ranking (L1) and the structure library (L2). See [`docs/metrics-import.md`](docs/metrics-import.md).
- **Production-ready**: SSE progress streaming, single-segment regeneration, rolling log archives.

## Tech Stack

| Layer | Components |
|---|---|
| Orchestration (Python) | FastAPI · asyncio · Pydantic · SQLAlchemy (asyncpg) · Alembic · ARQ |
| Gateway (Java) | Spring Boot 3.5 · WebClient · Resilience4j · Caffeine · Prometheus |
| Frontend | Vue 3 · Vite · Vue Flow · Pinia · Tailwind |
| Data | PostgreSQL · Redis · MinIO |
| Observability | Langfuse · cross-language trace context |
| AI Models | DeepSeek · Zhipu GLM-4V · Kling (2.5 / 3.0 / 4.0 Flash) · Seedance 2.x and others via optional backends · Volcengine / MiniMax TTS · faster-whisper |
| Containers | Docker Compose |

## Architecture

```
                +----------------+
                |  Client / Bot  |
                +--------+-------+
                         |
                +--------v-------+
                |  Java Gateway  |  JWT / TraceId / Router / Breaker / Meter
                +--------+-------+
                         |
                +--------v-------+
                | FastAPI orch.  |  webhook · session · job orchestration
                +--+---------+---+
                   |         |
        +----------v---+   +-v-----------+
        |  ARQ Worker  |   |  7-layer    |
        +-----+--------+   |  pipeline   |
              |            +-+-----------+
              |              |
   +----------v--+    +------v-----------------+
   | Redis(queue)|    | DeepSeek / Kling / TTS |
   +-------------+    +------------------------+
```

For details, see [`architecture.md`](architecture.md).

## Project Structure

```
myAiVideos/
├── api/                  FastAPI routes (webhook, storyboard, clip, web workbench, e-commerce jobs)
├── config/               Settings, Skill templates, characters, styles
├── core/                 trace context, langfuse client, logging, scheduler
├── db/                   SQLAlchemy models, Alembic migrations
├── integrations/         External model client wrappers
├── services/             Channel-agnostic services: generation orchestrator, character assets, post-publish feedback, web e-commerce jobs
├── pipeline/             Standalone product-video pipelines (ecommerce_video, product_video)
├── motion/               Price card motion graphics (HyperFrames, see motion/README.md)
├── site/                 Website (GitHub Pages)
├── skills/               Agent skills (short-video storyboard)
├── layers/               Seven-layer pipeline
│   ├── L1_trending/      Topic discovery / ranking
│   ├── L2_creative/      Script generation, prompt orchestration, anchoring
│   ├── L3_visual/        Text-to-image, image-to-video, CLIP consistency; providers/ = backend registry
│   ├── L4_audio/         TTS, mixing, duration planning
│   ├── L5_postprod/      AV sync, rescue, captions, cover
│   ├── L6_distribution/  Publish card back to the client (publishing is manual)
│   └── L7_optimization/  Quality scoring, data feedback
├── scripts/              Ops & backfill scripts
├── sl-vue/               Vue 3 frontend
├── gateway/              Java Spring Boot gateway (see gateway/README.md)
├── tests/                pytest test suite
├── docs/                 Module reference docs
├── docker-compose.yaml   Multi-container orchestration
├── Dockerfile            Python image
└── main_v2.py            FastAPI entrypoint
```

## Documentation Index

- [`architecture.md`](architecture.md) — Overall architecture and data flow
- [Operations manual](docs/operations-manual.md) ([简体中文](docs/操作使用手册.md) · [Русский](docs/operations-manual.ru.md)) covers client orders and delivery, Feishu integration, testing and maintenance.
- [`docs/启动-停止脚本.md`](docs/启动-停止脚本.md) — Cross-platform start / stop / log / troubleshooting guide
- [`gateway/README.md`](gateway/README.md) — Java gateway (auth, routing, failover, circuit breaker, metering)
- [`docs/metrics-import.md`](docs/metrics-import.md) — Importing post-publish metrics (Feishu / web API / CLI) and how rows are matched (Chinese)
- [`docs/adding-a-visual-backend.md`](docs/adding-a-visual-backend.md) — How to add an image / video backend (read this before a provider PR)

## Development

### Run tests

```bash
# In the container
docker compose exec -T orchestrator pytest tests/ -q

# Or locally (Python 3.11+, ffmpeg on PATH); no API keys or network needed
pip install -r requirements.txt
pytest -q
```

CI ([`.github/workflows/tests.yml`](.github/workflows/tests.yml)) runs the backend suite on Python 3.11 and 3.12 plus the frontend type-check and unit tests on every pull request and every push to `main`.

### End-to-End Smoke Test (`scripts/smoke_real_e2e.py`)

> ⚠️ **WARNING — Real API Costs**: Running `scripts/smoke_real_e2e.py` without `--fake` invokes real commercial LLM, Kling video generation, and TTS APIs and **incurs real API charges**. Always pass `--max-cost` (in CNY); the script refuses to run if the estimated cost exceeds the cap.

```bash
# Real API smoke run (headless, bypasses Feishu & Web; capped at ¥5.00, 2 clips)
python scripts/smoke_real_e2e.py \
  --theme "为什么很多人越自律越焦虑" \
  --style hot_news_commentary \
  --clips 2 \
  --max-cost 5

# Zero-cost local fake-pipeline dry run (still executes real ffmpeg xfade/mixer/loudnorm/captions)
python scripts/smoke_real_e2e.py \
  --theme "为什么很多人越自律越焦虑" \
  --clips 3 \
  --choice 2 \
  --max-cost 5 \
  --fake
```

Outputs the final MP4 along with `quality_report.json` and `quality_report.md` (metrics + any degradation warnings) in the same output folder.

### Video model A/B comparison (`scripts/ab_providers.py`)

> ⚠️ **WARNING — Real API Costs**: without `--fake` this calls several paid video models. `--max-cost` is required and the run is refused when the estimate exceeds it.

Same storyboard, first frames, character references, voiceover and post-production; only the video model changes. Outputs one video per model, `ab_report.md`, and a blind-rating page `ab_compare.html`.

```bash
python scripts/ab_providers.py --fake --storyboard scripts/ab_storyboards/sample_3clips.json \
  --providers kling,kling3,kling4_flash,atlascloud --max-cost 50
```

### E-commerce product video (`scripts/make_ecom_video.py`)

> ⚠️ **WARNING — Real API Costs**: without `--fake` this calls paid vision, LLM, image, video and TTS APIs. Set `--budget`.

```bash
python scripts/make_ecom_video.py --fake \
  --title "冲锋裤男秋冬加绒加厚直筒休闲运动裤" \
  --details "加绒加厚，软壳面料，直筒版型" \
  --images path/to/pants.webp --price "¥89" --price-note "到手价"
```

Output goes to `output/ecommerce/<job_id>/` (`final.mp4`, `cover.jpg`, `report.json`). Re-running with the same `--job-id` resumes without paying again for finished clips.

**From the web workbench**: open **带货视频** → **新建带货视频**, fill in the title and selling points, upload 1–6 photos (jpg / png / webp, ≤ 10 MB each), choose the video model and a budget (capped at ¥50), then submit.

- The job page shows progress through 8 stages, then plays the video and offers a download, with per-item cost and warnings (stickers removed from photos, compliance flags, problems found in the final video).
- A job that failed, is still waiting on the video API, or was cut off by a server restart has a **继续生成** button; it resumes from where it stopped without paying again for finished clips.
- Jobs made with the command-line script are listed too (read-only). Only one generation runs at a time, shared with regular projects.
- With `WEB_FAKE_PIPELINE=1` the whole flow runs locally at zero cost.
- The optional closing price card (卖点价格卡) runs for about 5 seconds and shows up to three selling points and a rolling price. It renders locally at no extra cost. It requires Node 22.19+, Chrome and `cd motion && npm ci --ignore-scripts`. If a dependency is missing, the workbench disables the option and explains why. Rebuild the Docker image with `docker compose build orchestrator` to include all three.
- API: `/api/v1/web/ecom` (`options`, `jobs`, `jobs/{id}`, `jobs/{id}/resume`, `jobs/{id}/video`).

### Import post-publish metrics (`scripts/import_metrics.py`)

```bash
python scripts/import_metrics.py 抖音作品数据.xlsx --dry-run   # preview matches, write nothing
python scripts/import_metrics.py 抖音作品数据.xlsx
```

The same import runs when the file is sent to the Feishu bot, or via `POST /api/v1/web/metrics/import`.

### After Python code changes

```bash
docker compose build orchestrator
docker compose up -d --force-recreate --no-build orchestrator worker
```

> Note: `docker compose restart` does **not** rebuild the image. Use the two commands above for source code changes.

### Database migrations

```bash
docker compose exec -T orchestrator alembic upgrade head
# Create a new migration
docker compose exec -T orchestrator alembic revision -m "your message"
```

### Website and live demo (GitHub Pages)

The website lives in `site/`. The read-only demo under `demo/` uses a recorded snapshot (`VITE_DEMO=1`) and runs without a backend. Select GitHub Actions under Settings → Pages → Source. The Pages workflow publishes relevant changes on `main`.

```bash
# Re-record the demo data; the sample stills and clips are in scripts/demo/media/.
# Needs what the price card needs: Node 22.19+, Chrome and `cd motion && npm ci --ignore-scripts`
python scripts/demo/record_snapshot.py
# Preview demo mode locally
cd sl-vue && VITE_DEMO=1 npx vite
```

The homepage plays the 30-second trailer in the selected language (`?lang=en`, `?lang=zh`, or `?lang=ru`). The three cuts are in `site/media/promo-{en,zh,ru}.mp4`. The Pages build copies gallery previews from `sl-vue/src/assets/effects/` to `media/effects/`. Edit `site/media/showcase.json` to change the film samples and their localized titles and tags.

## Contributing

Issues and pull requests are welcome. For substantial changes, please open an issue first to discuss the design.

Adding an image or video provider? Follow [`docs/adding-a-visual-backend.md`](docs/adding-a-visual-backend.md): one new module that registers itself, downloads through `safe_download`, honest capabilities and cost, mocked tests. CI must pass.

## License

MIT — see [`LICENSE`](LICENSE).

## Acknowledgements

This project integrates several excellent open-source models and commercial AI services, including but not limited to: DeepSeek, Zhipu GLM, Kling AI, MuAPI, Volcengine TTS, faster-whisper, Langfuse, Resilience4j.
