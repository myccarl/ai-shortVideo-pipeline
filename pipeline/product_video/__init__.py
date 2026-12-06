"""AI 带货视频生产线：标题 + 商品详情 + 商品参考图 → 15~30s 竖版带货成片。

核心原则：商品主体来自真实商品图，AI 只负责场景、运镜和包装，避免商品走样。
入口见 ``pipeline.product_video.runner.run_product_video``。
"""
