# Thread for Codex quick start

[Home and downloads](../README.en.md) · [简体中文](quick-start.md) · [Upgrade and rollback](upgrade.md#english)

## Install Thread for Codex 3.0.1

1. Sign in to Codex desktop. You need Python 3.9 or later and a Codex CLI with support for `codex plugin`. The plugin uses the Python standard library.
2. Check the version and platform on [GitHub Releases](https://github.com/ylimingtju/thread-for-codex/releases). Extract the entire v3.0.1 package for your system. On macOS, keep the extracted folder in a permanent location.
3. Open a terminal in the folder containing `install.py` and run the command for your system.

   | System | Install command |
   | --- | --- |
   | macOS | `python3 install.py` |
   | Windows PowerShell | `py -3 .\install.py` or `python .\install.py` |

4. Check which version the installer enabled. If Codex was running, let current tasks finish, then quit and reopen it. Review the plugin rules under **Settings → Hooks** before trusting any changes. [Hook notes](../plugins/codex-director/hooks/README.md#english)

## Assign your first task

Choose a chat in your project and say “Set this chat as the project coordinator.” You can also select and send Thread for Codex in the message box. If a coordinator already exists, check which chat is active.

For the fictional 小记 Notes example, start with two visible chats in your project named “UI” and “Tests.” Give the coordinator this request.

> Have the UI chat add dark colors and a theme switch to 小记 Notes. Ask the test chat to prepare a checklist now and run it once the UI is ready.

Check the receipt for assignments and queue status. After answering the theme question in the UI chat, select **← 返回协调者** (Back to coordinator). This link only switches chats. Send the coordinator this message.

> Please confirm that “follow the system theme on first launch and allow manual switching” is saved as a project decision and include it in the handoff to the test chat.

An active turn won’t update in real time. The next relevant assignment can carry the new decision to the test chat. Once the UI is ready, ask the coordinator, “Has the test chat received the theme decision? Where does the test run stand?” Open the test chat to check the instructions it received and any results.

The original request covers the test run. Once the UI meets the agreed condition, the coordinator can hand off the work. If Codex cannot trigger it immediately, the coordinator checks receipts and your latest instructions on your next message, then sends any step still due. You don’t need to repeat the request.

## Check progress and manage collaboration

Select **打开项目空间** (Open project space) at the end of a coordinator reply. The read-only sidebar shows three groups. Select a chat title to open it or expand **Token 用量** (Token usage) for input and output by model.

| Group | How to follow up |
| --- | --- |
| 等你回复 · Waiting for you | Open the chat to answer a question that needs your decision. |
| 进行中 · In progress | Check the summary for work underway, queued, or awaiting a handoff. Ask the coordinator about interruptions. |
| 已完成 · Completed | Review the delivery. A new assignment returns the worker to In progress. |

Chats already included in collaboration show their own activity even without an assignment from the current coordinator. Those with no verifiable task appear below the groups as “已纳入” (Included). The coordinator, archived chats, and excluded chats stay outside the groups. Manage collaboration in the coordinator chat. For example, ask “List the current roles and confirmed theme decisions” or “Bring the UI chat back into collaboration.”

If no worker fits, the coordinator can create a visible chat, name it, and record its role when Codex allows it. If creation or queuing is unavailable, the assignment stays pending. With notifications off, pending results are still available for review on your next message.

## Troubleshooting

- **CLI not found.** Add `--codex` followed by the executable’s full path to the install command. Windows checks the CLI bundled with Microsoft Store Codex first. Rerun the installer if your Python path changes.
- **Sidebar unavailable.** Try the right-hand tab menu or **打开项目空间** in the chat. You can also ask the coordinator for progress in chat. If only usage fails, select **重试用量** (Retry usage).
- **Next step missing.** Ask the coordinator to check the required delivery, any unanswered questions, and existing dispatch or queue receipts. Check the original chat before repeating an assignment with an uncertain outcome.

[Release notes](../CHANGELOG.md#v301) · [Privacy](../PRIVACY.md#english)
