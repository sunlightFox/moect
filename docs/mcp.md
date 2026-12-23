# 用 MCP 分析聊天记录

Moect 的 MCP 接口让 Agent 分页读取本地聊天快照，无需先导出聊天文件。先在 Moect 里连接微信或打开已有解密备份，再把 MCP 服务添加到支持本地 stdio 的客户端。客户端启动服务后，Moect 主窗口可以关闭。

## 接入客户端

Windows 版的 `MoectMCP.exe` 和 `Moect.exe` 共用同目录的 `_internal` 文件夹。请保留完整目录，在支持 `mcpServers` 配置的客户端里填入 `MoectMCP.exe` 的实际路径。

```json
{
  "mcpServers": {
    "moect": {
      "command": "D:/Apps/Moect/MoectMCP.exe",
      "args": []
    }
  }
}
```

从源码运行时，按构建指南安装依赖，把 `command` 指向该环境的 `python.exe`，把仓库里的 `mcp_server.py` 的绝对路径放进 `args`。如果桌面版用 `--data-dir` 指定了数据目录，把同样的参数加到 MCP 启动参数里。[构建指南](build.md)

## 分析会话

- `list_conversations` 通过名称或会话 ID 找会话，只列基本信息。继续查看时，把 `next_offset` 传回 `offset`。
- `read_messages` 按会话 ID 读取消息，可以按正文或发送人搜索，也可以填 `start` 和 `end`。日期与未注明时区的时间使用北京时间。先返回最近一页，页内按时间从早到晚排列。继续读取更早的记录时，把 `next_cursor` 传回 `cursor`，并沿用原来的筛选条件。

例如可以让 Agent「找一下项目群，读取 12 月 1 日到 12 月 7 日的消息，整理已经确定的事项和待完成的工作」。单页最多 50 条，较长的消息可能截断，返回的 `text_truncated` 会标明。服务读取最近一次保存在 Moect 的快照。需要更新记录时，回 Moect 重新连接并整理。

## 聊天内容的可见范围

MCP 由客户端按需启动，只通过本地标准输入输出提供只读的会话与消息文本。配置后，客户端可以请求当前快照中的聊天内容。只想开放特定会话时，可在 `args` 中为每个允许的会话添加一组 `"--session", "会话 ID"`。如果客户端使用在线模型，它可能会把读到的文本发给模型服务。请按聊天内容的敏感程度选择客户端和会话范围。

升级前先在客户端停用 Moect MCP，以免运行中的 `MoectMCP.exe` 被 Windows 锁住。
