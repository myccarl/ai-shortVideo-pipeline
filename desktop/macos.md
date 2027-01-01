# 短视频工作台 · Mac 测试版

适用于 Apple 芯片（M1 及更新）和 macOS 15 或更高版本。非 Intel 版。
内置 Python、网页和 FFmpeg，不需要另装开发工具或 Docker。

1. 解压 Actions 下载的 ZIP，打开 ShortVideoStudio-arm64.dmg。
2. 将「短视频工作台」拖到 Applications，推出磁盘映像，从「应用程序」打开。
3. 工作台会在默认浏览器打开。菜单栏「短视频」可重新打开、查看数据目录或退出。
   退出时会等待已启动的生成任务完成。关闭浏览器标签页不等于退出。
4. 在设置中配置自己的服务密钥。密钥存入登录钥匙串；真实生成需要联网并可能计费。
   成片、记录和启动日志在 ~/短视频工作台/ 下。替换应用不会删除它们。

这是内部验证包，仅有本地临时签名，未经过 Apple Developer ID 签名和公证。
macOS 可能阻止打开。请先核对来源与 SHA-256，不要全局关闭系统安全保护。
卸载时退出应用并将其移到废纸篓，数据和钥匙串项目需另行清理。

## 构建与验证

Apple 芯片 Mac 上需 Xcode 命令行工具、Homebrew、Python 3.11 和 Node.js 24。
在仓库根目录依次执行以下命令，构建产物位于 output/macos：

    npm ci --prefix sl-vue
    python3.11 -m pip install pillow
    python3.11 -m scripts.build_macos_media output/media-arm64
    python3.11 -m scripts.build_macos
    python3.11 -m scripts.smoke_macos

FFmpeg 是独立命令行程序，使用 GPL 构建。应用内 Contents/Resources/bin/
提供 FFmpeg-GPLv3.txt 和 FFmpeg-build.txt（源码地址、校验值和编译选项）。
内置 Noto Sans CJK SC 字体，许可见 Contents/Resources/app/assets/NotoSansCJK-LICENSE.txt。
构建脚本见 scripts/build_macos_media.py。本测试流程不发布正式版本。
