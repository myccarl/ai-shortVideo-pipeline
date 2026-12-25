# 商品动效卡

带货视频结尾的「卖点价格卡」。工作台通过 `services/ecom/offer_card.py` 调用这里，再把卡片接到成片后面。

用网页写动画、逐帧截图合成视频。只需要 Node 22.19+、Chrome 和 FFmpeg，不调用付费接口。

```
npm ci --ignore-scripts
node render.mjs offer-card renders/card.mp4
node render.mjs offer-card renders/beans.mp4 offer-card/example-coffee-beans.json
```

可以换的内容写在 `offer-card/index.html` 开头：商品名、三条卖点、价格、行动文案、商品图、强调色。

- 动画只用 CSS，没有用 GSAP（它的许可对可视化动画工具有限制）。
- 示例里的价格和卖点是演示数据。
- 空闲时约 30 秒渲染一条，CPU 占满时要几分钟，所以工作台一次只渲染一条。
- Docker 镜像里已经带好 Node、无界面版 Chrome 和依赖。容器内存有限，所以镜像设了 `MOTION_WORKERS=1`（只开一个渲染进程）。
- 没装 Node、Chrome 或这里的依赖时，工作台会显示原因并关闭这个选项，不影响出片。
