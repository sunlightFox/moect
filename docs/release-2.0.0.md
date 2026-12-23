# Moect 2.0.0

- 会话导出快了，消息多、附件多的群聊尤其明显。感谢 [#40](https://github.com/mofan6/Moect/issues/40) 里分享的优化思路。
- 已经导出过的 HTML 聊天记录可以接着更新了。点「增量」，既能补上新消息，也能把之前没导出的更早记录补进去，批量导出也支持。
- 不想在列表里看到的会话可以批量隐藏，需要时到「设置 → 数据来源 → 隐藏列表」恢复。会话列表也能按常用导出和已导出条数排序。[#45](https://github.com/mofan6/Moect/issues/45)
- 朋友圈可以跨页勾选、只导出想保留的几条，翻页也更顺畅了。
- 修复了部分备份重复读取、漏导和时间筛选漏掉最后一秒内消息的问题。遇到损坏的消息库或不完整的归档时会给出提示。
- 新增 Linux 版。Mac 和 Linux 都可以从左下角检查更新，发现新版后直接前往 GitHub 下载。[#46](https://github.com/mofan6/Moect/issues/46)

## 怎么用增量更新

第一次导出时选 HTML，可以指定时间段。保留整个归档文件夹，先别压缩，也不要按关键词或消息类型筛选。下次打开同一账号的新快照或备份，点会话页的「增量」，选中原来的归档文件夹，核对要补的消息条数后再开始。批量归档选最外层的总目录即可。

## 下载与升级

- **Windows 安装版** 下载 `Moect-2.0.0-Setup-x64.exe`，运行安装程序即可升级。
- **Windows 便携版** 下载 `Moect-2.0.0-Windows-x64.zip`，完整解压后运行 `Moect.exe`。
- **Mac 预览版** 下载 `Moect-2.0.0-macOS-arm64.zip`，解压后将 `Moect.app` 拖到「应用程序」。
- **Linux 安装版** 在 Debian 或 Ubuntu 上安装 `Moect-2.0.0-Linux-amd64.deb`。
- **Linux 便携版** 下载 `Moect-2.0.0-Linux-x86_64.tar.gz`，完整解压后运行 `./Moect`。

Windows 版支持 Windows 10 1809 及以上和 Windows 11（64 位）。Mac 版需要 M 系列芯片和 macOS 14 或更高版本，Linux 版适用于 Intel / AMD 64 位图形桌面。

Mac 和 Linux 都支持打开本地已解密的电脑微信 4.x 备份，不能直接连接正在运行的微信。Mac 还支持未加密的 iPhone 访达备份。我手头没有 Mac，这次用 GitHub Actions 的 Apple Silicon 环境和演示数据测试了启动、预览和导出。Mac 应用使用临时签名，尚未经过 Apple 公证。

[Windows 指南](https://github.com/mofan6/Moect/blob/v2.0.0/docs/usage.md) · [Mac 指南](https://github.com/mofan6/Moect/blob/v2.0.0/docs/macos.md) · [Linux 指南](https://github.com/mofan6/Moect/blob/v2.0.0/docs/linux.md)

[Windows 源码](https://github.com/mofan6/Moect/tree/v2.0.0) · [Mac 源码](https://github.com/mofan6/Moect/tree/e11939d282c5918ebcad9982ef668742f4158a34) · [Linux 源码](https://github.com/mofan6/Moect/tree/b6757eeeaa3e229be0261471fe8f16c6fec0b41d) · [反馈问题](https://github.com/mofan6/Moect/issues)
