# 项目角色与 Hook 信任 / Project roles and hook trust

## 简体中文

安装 Thread for Codex 3.0.0 后，在 Codex「设置 → Hooks」或命令行 `/hooks` 查看三条规则。若提示规则发生变化，审阅后再信任。[隐私说明](../../../PRIVACY.md#简体中文)

- `SessionStart` 在恢复聊天或压缩上下文后提示角色和导航方式。协调者按需查询当前任务和变化，上一轮亲办的授权仅适用于当次委托。
- `UserPromptSubmit` 在你发消息时提供相关分工、项目变化及待核对事项。协调者优先处理取消或改口，核对交付条件、已送达和已排队的步骤，再补接仍获授权的任务。待补报结果附原串链接。
- `Stop` 有可用答复时检查末行链接，可请求一次更正。有回合标识时尝试登记执行串交付或核对协调者的补报。若最终记录尚不可读，下次对话再核对。这个事件本身不会开启下一串的回合。

切换版本后，重新打开 Codex 并核对「设置 → Hooks」中的规则。若回执缺失，请在协调者聊天里先核对原任务和队列。通知仅沿用 Codex 已支持并启用的设置，关闭通知仍可在下次对话补报。[升级与回退](../../../docs/upgrade.md#中文)

## English

After installing Thread for Codex 3.0.0, review the three rules under **Settings → Hooks** or through `/hooks`. Review any changes before trusting the updated rules. [Privacy notes](../../../PRIVACY.md#english)

- `SessionStart` supplies role and link guidance when a chat resumes or its context is compacted. The coordinator looks up current tasks and changes as needed. Permission to handle an earlier task personally applies only to that request.
- `UserPromptSubmit` provides relevant roles, changes, and pending checks when you send a message. The coordinator handles cancellations and revisions first, then checks delivery conditions, prior sends, and queue entries before assigning any authorized step still due. Pending reports include the original chat link.
- `Stop` checks the final link when reply text is available and can request one correction. With a turn ID, it tries to record a worker delivery or confirm a coordinator report. If the final record is unavailable, the next conversation provides another opportunity to check. This event alone does not start a turn in another chat.

After switching versions, reopen Codex and check **Settings → Hooks**. If a receipt is missing, ask the coordinator to check the original task and queue first. Notifications follow the settings available and enabled in Codex. With notifications off, the coordinator can still report pending results on your next message. [Upgrade and rollback](../../../docs/upgrade.md#english)
