# 隐私说明 / Privacy

## 简体中文

Thread for Codex 的面板和 Hook 在本机处理下列 Codex 记录。

- 读取 `.codex-global-state.sqlite`（旧版使用 `.codex-global-state.json`）和 `state_5.sqlite`，识别原生项目归属、聊天标识、标题和归档状态。查询任务时，从 `thread_history_1.sqlite` 读取相应回合的用户请求、最终答复和状态。从本地记录读取模型和 Token 计数，用于用量汇总。
- 文件撞车提醒和交卷摘要仅从本机 `thread_history_1.sqlite` 的 `fileChange` 记录提取文件路径。插件不打开工作区源码，不使用文件改动内容，也不自行把文件记录上传到外部服务。相关路径可能作为当前 Codex 聊天的提示上下文出现。
- 在 `~/.codex/codex-director/panel.sqlite3` 保存项目、聊天的派工时间和状态、配对码、分工、共享决定及来源、各执行串的同步位置、协调者已读的交卷回合和线程移出状态。设置了 `CODEX_HOME` 时使用对应目录。「整理线程」在此记录当前协调者的一次性点击确认，30 秒内有效。
- 「整理线程」无法通过面板直接发送时，才尝试把固定整理指令写入系统剪贴板。插件不读取剪贴板原有内容。
- 协调者回复中的「打开项目空间」包含随机的项目链接凭证，凭证保存在本机登记库。链接在同一 Codex 配置中提供该项目的只读访问，请仅在合适的范围内分享。

共享记忆的摘要或变更只提供给同一项目中参与协作的 Codex 聊天。派工、回复和带入上下文仍由 Codex 正常处理。通过插件之外的工具发送给 GitHub、ChatGPT 或其他服务的数据，适用相应服务的政策。用户及其工具决定是否同步或分享工作区生成的文件。

## English

The Thread for Codex panel and hooks process the following Codex records locally.

- The plugin reads `.codex-global-state.sqlite` (or `.codex-global-state.json` on older versions) and `state_5.sqlite` to identify native project membership, chat IDs, titles, and archive status. It reads user requests, final replies, and turn status from `thread_history_1.sqlite` when checking project work. It also reads local model and token counters to show usage.
- For file overlap warnings and delivery summaries, the plugin extracts file paths from local `fileChange` records in `thread_history_1.sqlite`. It does not open workspace source files, use the contents of file changes, or upload file records to an external service. Relevant paths can appear in the current Codex chat's context.
- The plugin stores projects, assignment start times, chat status, pairing keys, worker responsibilities, shared decisions with sources, per-worker sync positions, the coordinator's last-read delivery turns, and collaboration exclusions in `~/.codex/codex-director/panel.sqlite3`. When set, `CODEX_HOME` determines the base directory. **Organize threads** records a one-time confirmation for the current coordinator that expires after 30 seconds.
- If the panel cannot send the **Organize threads** request directly, it tries to write the fixed instruction to the system clipboard. It does not read existing clipboard contents.
- The **Open project space** link in coordinator replies contains a random token stored in the local registry. The link grants read-only access to that project in the same Codex profile. Share it only where that access is appropriate.

Shared memory summaries and updates go to participating Codex chats within the same project. Codex handles assignments, replies, and the supplied context as part of normal chat processing. Data sent to GitHub, ChatGPT, or other external services through separate tools is subject to those services' policies. Users and their tools control whether workspace files are shared or synced.
