# Moect 1.3.3

- 修复批量导出多个会话时，读到压缩消息可能导致软件闪退的问题。见 [#22](https://github.com/mofan6/Moect/issues/22)。
- 连接微信时，账号列表现在可以滚动，账号多的时候也能点到「连接并整理」。见 [#27](https://github.com/mofan6/Moect/issues/27)。
- 常用弹窗从窗口中央弹出，背景模糊随开合渐变，也减轻了重启后第一次打开弹窗的卡顿。
- 朋友圈的时间范围移到了筛选栏最左侧。取消会话批量选择时，列表会平滑滑回。点击任务里的文件大小，资源详情会弹出。
- 概览页隐藏了滚动条，仍可用滚轮。缓存占用平时会自动统计，遇到异常时可以手动重试。

谢谢 [@bsbofmusic](https://github.com/bsbofmusic) 找到了批量导出闪退的原因，还提交了修复。[PR #24](https://github.com/mofan6/Moect/pull/24)

## 下载与升级

- 安装版下载 `Moect-1.3.3-Setup-x64.exe`，运行安装程序即可升级。
- 便携版下载 `Moect-1.3.3-Windows-x64.zip`，完整解压后运行 `Moect.exe`。

支持 Windows 10 1809 及以上和 Windows 11（64 位）。

[使用指南](https://github.com/mofan6/Moect/blob/v1.3.3/docs/usage.md) · [对应源码](https://github.com/mofan6/Moect/tree/v1.3.3) · [反馈问题](https://github.com/mofan6/Moect/issues)
