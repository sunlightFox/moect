# Moect 2.0.0 · Linux 使用指南

适用于 64 位 Intel / AMD 图形桌面。推荐 Ubuntu 24.04、26.04 或 Debian 12 及以上版本。

## 下载安装

从 [2.0.0 发布页](https://github.com/mofan6/Moect/releases/tag/v2.0.0) 选择一个文件即可。

- Debian 和 Ubuntu 用户可安装 `Moect-2.0.0-Linux-amd64.deb`，再从应用菜单打开 Moect。
- 便携版请完整解压 `Moect-2.0.0-Linux-x86_64.tar.gz`，在解压目录用普通用户运行 `./Moect`。若系统缺少图形库或音频依赖，建议优先使用安装版。

## 打开备份

点「打开备份」，选择已解密的电脑微信 4.x 备份目录。若有本地媒体，选择同时包含 `db_storage` 或 `decrypted` 和 `msg` 的上级文件夹。填写本人 UID 可以帮助区分本人发出的消息和自己的朋友圈。

Linux 版不直接连接微信，不支持加密的原始数据库或手机迁移包。没有备份时可以先体验演示模式。

## 导出和更新

- 默认导出目录为 `~/Documents/Moect/exports`，可在设置中更改。ZIP 密码只在本次运行期间记住。
- 需要增量更新时，选择同一账号的新版备份，点击会话页「增量」，选择之前未压缩的 HTML 归档目录。首次导出可以指定时间段，请勿按关键词或消息类型筛选。
- 点左下角「检查更新」，发现新版后可前往 GitHub 发布页下载。软件不会自动安装。
- 只读 MCP 使用 `MoectMCP` 启动。具体配置见设置里的「MCP接口教程」。

[Linux 2.0.0 源码与运行说明](https://github.com/mofan6/Moect/tree/b6757eeeaa3e229be0261471fe8f16c6fec0b41d)
