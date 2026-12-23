# Moect 1.4.1

- 首次推出 Mac 预览版，可以打开本地备份，预览和导出聊天记录。
- 会话导出新增 SQLite 格式，方便导入 Chatlog Web。可以按时间和关键词筛选，也能批量导出、打包压缩。[#41](https://github.com/mofan6/Moect/issues/41)
- 新增只读 MCP 接口。接入后，Agent 可以直接查找会话、按需读取消息。设置里的「使用帮助」有接入教程。
- 修复了部分「拍一拍」消息被误认成视频号的问题。[#31](https://github.com/mofan6/Moect/issues/31)
- 统一了导出 HTML 顶栏和底栏的按钮样式，精简了会话筛选和右下角提示。

## 下载与升级

- **Windows 安装版** 下载 `Moect-1.4.1-Setup-x64.exe`，运行安装程序即可升级。
- **Windows 便携版** 下载 `Moect-1.4.1-Windows-x64.zip`，完整解压后运行 `Moect.exe`。
- **Mac 预览版** 下载 `Moect-1.4.1-macOS-arm64.zip`，解压后将 `Moect.app` 拖到「应用程序」。

Windows 版支持 Windows 10 1809 及以上和 Windows 11（64 位）。Mac 版需要 M 系列芯片和 macOS 14 或更高版本，应用使用临时签名，尚未经过 Apple 公证。

## 给 Mac 用户

这是 Moect 第一次上架 Mac 版，可能还有不少 Bug。我手头没有 Mac，只在 GitHub Actions 的 Apple Silicon 环境里用演示数据简单测了启动、预览和导出，还请用 Mac 的朋友自行下载试试。

目前只能打开本地备份，暂时不能直接连接正在运行的微信。可以用未加密的 iPhone 访达备份导出会话，也可以打开已解密的电脑微信 4.x 备份。后者如果有对应的数据库，还能导出朋友圈、表情包和收藏。暂不支持微信「迁移与备份」生成的专用备份包。

[Windows 使用指南](https://github.com/mofan6/Moect/blob/v1.4.1/docs/usage.md) · [Mac 使用指南](https://github.com/mofan6/Moect/blob/v1.4.1/docs/macos.md) · [Windows 源码](https://github.com/mofan6/Moect/tree/v1.4.1) · [Mac 源码](https://github.com/mofan6/Moect/tree/881538b70d21b29ca1ce2549594577ff17662b81) · [反馈问题](https://github.com/mofan6/Moect/issues)
