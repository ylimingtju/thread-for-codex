# 隐私说明 / Privacy

## 简体中文

Thread for Codex 3.0.1 在本机处理项目记录。默认数据目录为 `~/.codex/codex-director`。如果设置了 `CODEX_HOME`，则使用该目录下的 `codex-director`。

插件以只读方式从 `.codex-global-state.sqlite` 核对项目归属与本机聊天绑定。仅在该文件不存在时使用 `.codex-global-state.json`。插件还会按需读取 `state_5.sqlite`、`thread_history_1.sqlite` 和 `queue_1.sqlite`。文件冲突提醒使用 `fileChange` 中的路径，相关路径可能出现在聊天上下文里。

- **本机读取。** 插件核对 Codex 项目归属、聊天、回合和队列记录，按需读取标题、摘要、问答、相关文件路径及模型用量。首次整理也会评估可确认属于本项目的归档和曾移出协作的聊天。归档恢复另需授权。
- **本机保存。** 插件数据目录中的 `panel-v3.sqlite3` 可包含升级时复制的记录，以及候选聊天的标题和摘要、职责、共享决定及来源、任务范围和依赖、交付条件、派工尝试与队列标识、交付摘要、验收依据、补报和同步位置。切换版本后两份数据库分别保留。[迁移与回退](docs/upgrade.md#中文)
- **进入聊天的内容。** 派工正文、相关分工、决定变更和交付摘要可进入同项目的 Codex 对话，由 Codex 处理。右栏提供查看和原串跳转。管理操作在聊天中发起。完成提醒沿用 Codex 的通知设置。

## English

Thread for Codex 3.0.1 processes project records locally. The data directory defaults to `~/.codex/codex-director`, or the `codex-director` folder under `CODEX_HOME` when set.

The plugin opens `.codex-global-state.sqlite` read-only to check project membership and local chat bindings. It uses `.codex-global-state.json` only if the SQLite file is absent. It also reads `state_5.sqlite`, `thread_history_1.sqlite`, and `queue_1.sqlite` as needed. File overlap warnings use paths from `fileChange` records. Relevant paths can appear in chat context.

- **Local reads.** The plugin checks Codex project membership, chats, turns, and queue records. It reads titles, summaries, questions and answers, relevant file paths, and model usage as needed. The first review includes archived and previously excluded chats that can be matched to the project. Unarchiving requires separate permission.
- **Local storage.** In the plugin data directory, `panel-v3.sqlite3` can contain records copied during an upgrade, candidate titles and summaries, responsibilities, decisions and sources, task scope and dependencies, delivery conditions, dispatch attempts, queue IDs, delivery summaries, review evidence, and reporting and sync positions. Both databases remain separate when you switch versions. [Migration and rollback](docs/upgrade.md#english)
- **Chat context.** Codex processes assignment text, relevant roles, decision changes, and delivery summaries supplied to chats in the project. The sidebar displays progress and opens original chats. Management requests start in chat. Completion alerts follow Codex notification settings.
