from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    # ── DeepSeek ──
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_model: str = "deepseek-chat"
    one_click_writer_workspaces: str = ""  # Workspace IDs allowed to confirm paid story writing.

    # ── GLM (ZhipuAI) ──
    glm_api_key: str = ""
    glm_model_id: str = "glm-4-plus"
    glm_vision_model: str = "glm-4v"

    # ── 可灵 Kling（图生视频，v2-5-turbo std） ──
    kling_access_key: str = ""
    kling_secret_key: str = ""
    kling_base_url: str = "https://api-beijing.klingai.com"
    kling_video_model: str = "kling-v2-5-turbo"
    kling_cost_5s: float = 1.20
    kling_cost_10s: float = 2.40
    # ── Round 2：可灵新版 API（Kling 3.0 / 4.0 Flash），2026-12-10 按官方文档核实 ──
    # 新版接口只支持 API Key（Bearer）鉴权；旧 AK/SK 仅适用于旧版 /v1/videos/image2video。
    kling_api_key: str = ""
    # 生图（Image 3.0）单独的 API Key：图片和视频在可灵分开计费，可用不同账号/资源包；留空则用 KLING_API_KEY
    kling_image_api_key: str = ""
    # 新版生图用哪一版："4.0"（默认，2K，约 ¥0.4/张）或 "3.0"（1K，¥0.2/张）。两版资源包互不通用
    kling_image_version: str = "4.0"
    # 规划镜头时长前先把每段旁白合成出来量真实时长（可选时长的模型才用）；false = 按字数估算
    measure_narration_before_planning: bool = True
    # 用户没选角色时：每条视频由 LLM 现设计一个新角色并生成定妆照（不需要人物的选题就不放人）。
    # false = 旧行为，回退到第一个示例角色
    auto_cast: bool = True
    # 留空 = 跟随 KLING_BASE_URL 的地区（国内站 api-beijing / 国际站 api-singapore，两站新版接口路径相同，
    # 2026-12-12 已在国内站文档核实）
    kling_api_base_url: str = ""
    kling_video_unit_cny: float = 0.0  # CNY per video credit. Zero means no verified conversion rate.
    kling30_resolution: str = "720p"        # 720p | 1080p | 4k
    kling30_native_audio: bool = False      # True → settings.audio="native"（单价更高）

    # ── Round 2：视频模型能力层 ──
    video_provider_fallback: str = ""       # 主模型失败后依次尝试，如 "kling,atlascloud"
    usd_cny_rate: float = 7.2               # 美元计价模型换算人民币
    # Fliq（letsfliq.com）Seedance 2.5，可选后端；默认仍用可灵
    fliq_api_key: str = ""
    fliq_base_url: str = ""                 # 留空 = https://api.letsfliq.com/api/v3
    fliq_resolution: str = "720p"           # 480p | 720p | 1080p | 4K（不支持的值会直接报错）
    fliq_generate_audio: bool = False       # 管线自己配音，默认不要模型原生音频
    fliq_poll_timeout_sec: int = 900
    fliq_poll_interval_sec: float = 5
    fliq_download_hosts: str = "letsfliq.com"   # 下载白名单（含子域名），逗号分隔
    fliq_max_download_mb: float = 500
    fliq_usd_per_million_tokens: float = 0  # 官方没公开 token 单价；>0 时按实际用量算「实际费用」
    # 单价（美元/秒，720p）。kling30/kling40_flash 为官方定价页核实值；其余为估算，需按账单校准。
    kling25_usd_per_sec: float = 0.042
    kling30_usd_per_sec: float = 0.084
    kling30_audio_usd_per_sec: float = 0.126
    kling40_flash_usd_per_sec: float = 0.094
    # 国内站人民币单价（>0 时优先于美元价）：4.0 Flash 720p ¥0.6/秒（2026-12-12 国内站定价页）
    kling40_flash_cny_per_sec: float = 0.6
    kling_image_cny: float = 0.2            # Kling Image 3.0 1K 单张（国内站定价页）
    kling_image40_cny: float = 0.4          # Kling Image 4.0 2K 单张：16 units，3.0 为 8 units/¥0.2（2026-12-16 定价页）
    atlascloud_usd_per_sec: float = 0.081   # 官方页面数字互相矛盾（$0.022～$0.1），未核实
    muapi_cny_per_sec: float = 0.6          # 未核实
    uberllm_cny_per_sec: float = 0.6        # 未核实
    image_cost_cny: float = 0.2             # 单张文生图估算（首帧候选、三视图）
    tts_cost_cny_per_char: float = 0.0005
    vl_critic_cost_cny: float = 0.25
    frame_review_enabled: bool = True
    selection_tracking_enabled: bool = True
    ecom_canvas_workspaces: str = ""  # Frozen commercial canvases, requires merchant access.
    client_review_workspaces: str = ""  # Opt-in review links for frozen commercial drafts.
    merchant_workspaces: str = ""  # Individual accounts only, explicit workspace IDs.
    scene_graph_workspaces: str = ""  # Explicit workspace IDs only. No rendering or billing.
    scene_studio_workspaces: str = ""  # Opt-in branch editing and explicit port connections.
    scene_render_workspaces: str = ""  # Offline scene sandbox, also requires WEB_FAKE_PIPELINE.
    experiment_workspaces: str = ""  # Stage 6a: opt-in publish experiment definition & preview.
    experiment_import_workspaces: str = ""  # Stage 6d: manual metric imports.
    experiment_insight_workspaces: str = ""  # Stage 6e: opt-in, revocable experiment advice.
    scene_mock_whole_usd_per_sec: float = 0.084
    take_budget_enabled: bool = True
    frame_pair_pilot_workspaces: str = ""
    frame_review_call_cost_cny: float = 0.25  # 评审单次估价，非供应商账单
    frame_review_timeout_sec: float = 45
    # 首帧候选数（>1 时一次出多张并用 pick_best_candidate 选优；每多一张多一次文生图费用）
    first_frame_candidates: int = 1
    # 视频级候选数（>1 时每个镜头生成多条视频取最优；费用成倍，默认关闭）
    video_candidates: int = 1
    # 单项目预算上限（元），0 表示不限制
    project_budget_cny: float = 0.0
    # 生成排队：全站同时生成几条（受视频模型账号并发上限约束），每个客户（工作区）最多占几条
    generation_concurrency: int = 2
    generation_per_workspace: int = 1
    # 旁白每秒字数上限（5s≈40 字、10s≈82 字 → 约 8.2 字/秒）
    narration_chars_per_sec: float = 8.2
    # 保留视频模型生成的原生环境声/音效，混在旁白和 BGM 下面（默认去掉）
    keep_native_ambience: bool = False
    native_ambience_volume: float = 0.35

    # Langfuse end-to-end observability.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_enabled: bool = False

    # D41-B: Chinese-CLIP keyframe/prompt consistency warning.
    clip_consistency_enabled: bool = True
    clip_consistency_threshold: float = 0.22

    # D41-C: AV sync rescue after hard drift.
    av_rescue_enabled: bool = True
    av_rescue_tempo_max: float = 1.30
    av_rescue_pad_max_sec: float = 5.0
    av_rescue_rewrite_max_drift_sec: float = 15.0

    # ── 可灵文生图 (Image 3.0) ──
    kling_image_access_key: str = ""
    kling_image_secret_key: str = ""
    kling_image_model: str = "kling-v1-5"

    # ── Optional visual backends ──
    # 第三方后端结果下载（providers/safe_download.py）：本机代理是假 IP 模式（域名都解析到
    # 198.18.0.0/15）时仍允许下载；不用这类代理可设为 false。各后端自己的同名开关优先
    download_allow_fake_ip_dns: bool = True
    # 默认 Kling Image 3.0（旧版 kling-v1-5 已下线）；"kling" 仍走旧版接口
    visual_image_provider: str = "kling_image3"  # "kling_image3" | "kling" | "atlascloud" | "uberllm" | "atlara" | "aiapi_network" | "hopbase" | "openrouter" | "wanyou" | "imagineart"
    # 默认可灵 4.0 Flash（3～20 秒、720p、¥0.6/秒，自带的原生声默认不混入成片）；需要 KLING_API_KEY
    visual_video_provider: str = "kling4_flash"  # "kling4_flash" | "kling3" | "kling" | "fliq" | "atlascloud" | "muapi" | "uberllm" | "openrouter" | "wanyou" | "imagineart" | "loopling"
    atlascloud_api_key: str = ""
    atlascloud_media_base_url: str = "https://api.atlascloud.ai/api/v1"
    atlascloud_image_model: str = "bytedance/seedream-v5.0-lite"
    atlascloud_video_model: str = "bytedance/seedance-2.0-fast/image-to-video"
    atlascloud_video_resolution: str = "720p"
    atlascloud_video_generate_audio: bool = True
    muapi_api_key: str = ""
    muapi_media_base_url: str = "https://api.muapi.ai/api/v1"
    muapi_video_model: str = "seedance-2-image-to-video-fast"
    uberllm_api_key: str = ""
    uberllm_base_url: str = "https://api.martllm.com/v1"
    uberllm_image_model: str = "venice/seedream-v5-lite"
    uberllm_video_model: str = "bytedance/seedance-2-0-fast-image-to-video"
    uberllm_video_resolution: str = "720p"
    uberllm_video_audio: bool = False
    pixelrouter_api_key: str = ""
    pixelrouter_image_model: str = "auto"
    pixelrouter_max_usd: float = 0.10
    pixelrouter_upload_references: bool = False
    atlara_api_key: str = ""
    atlara_base_url: str = "https://api.atlara.ai/v1"
    atlara_image_model: str = "black-forest-labs/flux.2-klein-4b"
    # AI API (aiapi.network) text-to-image backend (optional)
    ai_api_key: str = ""
    aiapi_network_base_url: str = "https://api.aiapi.network/v1"
    aiapi_network_image_model: str = "z-image-turbo"
    # HopBase GPT Image text-to-image backend (optional)
    hopbase_api_key: str = ""
    hopbase_base_url: str = "https://api.hop-base.com/v1"
    hopbase_image_model: str = "gpt-image-2"
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_image_model: str = "black-forest-labs/flux.2-klein-4b"
    openrouter_video_model: str = "x-ai/grok-imagine-video-1.5-lite"
    openrouter_video_resolution: str = "480p"
    openrouter_video_generate_audio: bool = False
    openrouter_http_referer: str = "https://github.com/myccarl/ai-shortVideo-pipeline"
    openrouter_app_title: str = "myAiVideos"
    # 预估单价（美元/秒），只在 OpenRouter 没返回 usage.cost 时用来估算和卡预算；未核实，按账单校准
    openrouter_usd_per_sec: float = 0.10
    # 本机代理开了假 IP 模式（域名都解析到 198.18.0.0/15）时仍允许下载；不用这类代理可设为 false
    openrouter_allow_fake_ip_dns: bool = True
    # WanYou API (lxmone.xyz) backend (optional): Seedance 2.5/2.0, Wan 3.0, MiniMax H3, GPT-Image-2
    wanyou_api_key: str = ""
    wanyou_base_url: str = "https://lxmone.xyz/v1"
    wanyou_image_model: str = "gpt-image-2"
    wanyou_video_model: str = "seedance2.5-720s"
    wanyou_video_resolution: str = "720p"
    wanyou_video_generate_audio: bool = False
    wanyou_poll_timeout_sec: int = 900
    wanyou_poll_interval_sec: float = 5.0
    wanyou_cny_per_sec: float = 0.5
    wanyou_allow_fake_ip_dns: bool = True
    # ImagineArt backend (optional): imagineart-2.0 images, Seedance/Kling video on one key
    imagine_api_key: str = ""
    imagine_base_url: str = "https://api.imagine.art/v1"
    imagine_image_model: str = "imagineart-2.0"
    imagine_video_model: str = "seedance-2.0-frames"
    imagine_video_resolution: str = "720p"
    imagine_video_generate_audio: bool = False
    imagine_poll_timeout_sec: int = 900
    imagine_poll_interval_sec: float = 3.0
    # 预估单价（美元/秒）：seedance-2.0-frames 默认 720p 保守估算（公开成本表 43 credits/秒，
    # 按 $0.003/credit 约 $0.129/秒，向上取整）；未经真实账单校准，宁可高估不要低估
    imagine_usd_per_sec: float = 0.13
    imagine_allow_fake_ip_dns: bool = True
    # loopling backend (optional): image-to-video, several models on one key
    loopling_api_key: str = ""
    loopling_video_model: str = "seedance-2.0-mini"
    loopling_video_resolution: str = "720p"
    loopling_video_generate_audio: bool = False
    # 预估单价（美元/秒），用来卡预算；所选模型的公开价高于它时提交前报错，不会少预留
    loopling_usd_per_sec: float = 0.08

    # ── 带货视频 product_video ──
    product_budget_cny: float = 15.0            # 单条成片预算上限，超出后剩余镜头降级为本地运镜
    product_image_cost: float = 0.20            # 单张 AI 场景图估算成本（元），按实际账单校准
    product_tts_cost_per_char: float = 0.0005   # TTS 每字估算成本（元）
    product_llm_cost_per_call: float = 0.02     # 每次 LLM 调用估算成本（元）
    product_max_clip_retries: int = 1           # 单镜头一致性不过关时的重生成次数
    product_consistency_threshold: float = 7.0  # 商品一致性评分阈值（0~10）
    product_ai_motion_for_hero: bool = True     # hero/detail 镜头是否也用 AI 图生视频（否则本地运镜）
    product_voice: str = "chen_xing"            # 带货口播音色预设（见 layers/L4_audio/voiceover.py）
    product_voice_speed: float = 1.15
    product_voice_style: str = "用热情、真诚、语速偏快的带货主播语气，像在给朋友推荐好东西"

    # ── 飞书 Feishu ──
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    # 飞书开放平台「事件订阅」里的 Verification Token；设置后不带正确 token 的回调一律拒绝
    feishu_verification_token: str = ""

    # ── 火山引擎·豆包 TTS ──
    volcengine_tts_appid: str = ""
    volcengine_tts_access_token: str = ""
    volcengine_tts_secret_key: str = ""
    volcengine_tts_cluster: str = "volcano_tts"
    volcengine_tts_default_voice: str = "zh_female_wenrouxiaoya_uranus_bigtts"

    # ── PostgreSQL ──
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/myaivideos"

    # ── Redis ──
    redis_url: str = "redis://localhost:6379/0"

    # ── 热搜 ──
    trending_fetch_interval_min: int = 30
    trending_platforms: list[str] = Field(default=["douyin", "weibo", "bilibili"])

    # ── 路径 ──
    data_dir: Path = Field(default_factory=lambda: Path("data"))
    output_dir: Path = Field(default_factory=lambda: Path("output"))
    memory_path: Path = Field(default_factory=lambda: Path("cat_memory.json"))

    # ── 风格模板 ──
    style_templates_dir: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent / "style_templates"
    )

    # ── 角色 IP ──
    characters_config_path: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent / "characters.yaml"
    )

    # ── 并发 ──
    max_concurrent_jobs: int = 1
    enable_burn_captions: bool = True
    # ── 音频混音（第 1 轮：ducking + 淡入淡出 + 响度标准化）──
    bgm_ducking_enabled: bool = True
    bgm_ducking_threshold: float = 0.03
    bgm_ducking_ratio: float = 6.0
    bgm_ducking_attack_ms: float = 20.0
    bgm_ducking_release_ms: float = 350.0
    bgm_fade_in_sec: float = 1.0
    bgm_fade_out_sec: float = 1.5
    audio_loudnorm_enabled: bool = True
    audio_target_lufs: float = -14.0
    audio_target_tp_db: float = -1.5
    audio_target_lra: float = 11.0
    # ── 拼接与转场（第 1 轮：xfade）──
    default_transition_type: str = "fade"
    default_transition_duration_sec: float = 0.3
    # ── 首帧策略与一致性守卫（第 1 轮）──
    product_ref_in_first_frame: bool = True  # 无角色参考图时，用商品主图辅助首帧
    graph_dual_write: bool = True  # 仅控制会话写库后的工程图影子同步
    first_frame_strategy: str = "auto"  # auto | chain | fresh
    text_artifact_guard_blocking: bool = True
    text_artifact_max_retries: int = 2
    consistency_max_auto_retries: int = 1
    # Phase P P3：是否走旧链路（先视频后 TTS）。默认 False = 走 P3 新链路（先 TTS 估时再选视频档）
    # 旧链路保留兜底：如果 P3 出 bug 影响生产，env 设 USE_LEGACY_AV_PIPELINE=true 可一键回退
    use_legacy_av_pipeline: bool = False

    # ── yt-dlp ──
    ytdlp_cookies_file: str = ""   # 可选：浏览器导出的 cookies.txt 路径，B站需要登录态

    # ── 内容安全 ──
    blocked_keywords: list[str] = Field(
        default=["政治", "选举", "政党", "领导人", "抗议", "赌博", "色情", "毒品", "诈骗"]
    )

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
