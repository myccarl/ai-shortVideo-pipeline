"""电商带货视频新管线（从 pipeline/product_video 复制而来，原管线保持不变）。

在原带货管线「商品主体来自真实商品图，AI 只负责场景、运镜和包装」的原则上，增加：
- 素材体检：识别并抹掉图里的角标 / 贴纸 / 文字，定位商品各部位，小图放大、裁竖屏
- 品类剧本：服装（单图也能做）与硬货分开编排镜头结构
- 服装专用镜头：真图图生视频钩子、部位特写、上身场景、版型字卡
入口见 ``pipeline.ecommerce_video.runner.run_ecom_video``，命令行 ``scripts/make_ecom_video.py``。
"""
