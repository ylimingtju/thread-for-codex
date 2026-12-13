# 项目角色与 Hook 信任 / Project roles and hook trust

升级后，在 Codex「设置 → Hooks」或命令行 `/hooks` 查看 Thread for Codex 的三条规则。若 Codex 提示规则有变化，审查并信任更新后的版本。

- `SessionStart` 在恢复聊天时识别项目角色并提示导航链接。执行串的返回链接指向当前协调者。
- `UserPromptSubmit` 向协调者提供分工、交卷摘要与文件撞车提醒，向执行串提供项目共识变更及相关撞车提醒。Hook 按本机 `.codex-global-state.sqlite`（旧版使用 `.codex-global-state.json`）和 `state_5.sqlite` 核对项目归属，并只从 `thread_history_1.sqlite` 的 `fileChange` 记录提取文件路径供提醒和交卷摘要使用。它不打开工作区源码，不自行上传文件记录。
- `Stop` 检查答复末行导航链接。漏链或目标错误时请求模型补正一次，保留完整正文和成果链接。宿主没有提供可检查的正文时，跳过补正。

`panel.sqlite3` 保存已读交卷回合、共享记忆同步位置和线程移出状态，也记录「整理线程」的 30 秒一次性点击确认。若面板无法直接发送整理请求，才尝试向剪贴板写入固定指令。插件不读取剪贴板原有内容。 [隐私说明](../../../PRIVACY.md)

## English

After upgrading, review the three Thread for Codex rules in **Settings → Hooks** or through `/hooks`. If Codex reports a change, review and trust the updated hook.

- `SessionStart` identifies the project role when a chat resumes and provides its navigation link. The worker's return link points to the current coordinator.
- `UserPromptSubmit` supplies responsibilities, delivery summaries, or file overlap warnings to the coordinator. Workers receive project updates and relevant warnings. The hook checks project membership against local `.codex-global-state.sqlite` (or `.codex-global-state.json` on older versions) and `state_5.sqlite` records. For warnings and delivery summaries, it extracts file paths from `fileChange` records in `thread_history_1.sqlite`. It does not open workspace source files or upload file records.
- `Stop` checks the last line of replies for the navigation link. If the link is missing or incorrect, it requests a single correction preserving the answer and its links. If the host supplies no answer text, the check is skipped.

`panel.sqlite3` stores read delivery positions, shared memory sync positions, and collaboration exclusions. It also records a one-time **Organize threads** click confirmation that expires after 30 seconds. If direct submission is unavailable, the plugin tries to write the fixed instruction to the clipboard. It does not read existing clipboard contents. [Privacy notes](../../../PRIVACY.md)
