# Thread for Codex

**Assign work from a Codex project dashboard, check progress, and follow up in each worker chat.**

[中文](README.md) · English

| System | Downloadable version | Package |
| --- | --- | --- |
| macOS | **v2.0.0** | [Download ZIP](https://github.com/ylimingtju/thread-for-codex/releases/download/v2.0.0/thread-for-codex-macos.zip) |
| Windows | **v2.0.0** | [Download ZIP](https://github.com/ylimingtju/thread-for-codex/releases/download/v2.0.0/thread-for-codex-windows.zip) |

[Installation](#install-and-start) · [v2.0.0 release notes](CHANGELOG.md#v200) · [Earlier tests and FAQ](docs/release-v1.1.0.md#en)

![Thread for Codex — One project chat. Parallel threads.](docs/images/github-cover.jpg)

https://github.com/user-attachments/assets/0856a18c-5c2a-4331-8852-6e93fce16e8e

![Thread for Codex v2.0 project dashboard preview](docs/images/panel-preview-v2.0.png)

For a city walking guide, set the direction in the coordinator chat, ask one worker to plan a route, and ask another to check the map. If the planner needs you to choose between the riverfront and the old town, its question appears in the sidebar. Open the original chat to answer.

The project space automatically includes unarchived main chats in the same Codex project. The coordinator considers each worker's responsibilities and recent assignments, and records the project goal and confirmed decisions. Workers receive project updates they have yet to see.

## Install and start

You need a signed-in Codex desktop app, a Codex CLI that supports `codex plugin`, and Python 3.9 or later. The plugin uses the Python standard library.

1. Download and extract the ZIP for your system. Run the install command from the source folder. Both ZIPs use the same commit and installer. You can also check out the Git tag `v2.0.0`. On macOS, keep the source in a folder you plan to retain.

   | System | Install command |
   | --- | --- |
   | Windows PowerShell | `py -3 .\install.py` |
   | macOS | `python3 install.py` |

   On Windows, you can also run `python .\install.py`. The installer first looks for the CLI bundled with Microsoft Store Codex, then checks PATH and the usual standalone installation path. Use `--codex 'C:\path\to\codex.exe'` to select a specific CLI. The installer prepares a local marketplace in the Codex data directory and records your Python path. Run it again if you move or change Python.

2. Open the chosen chat in a Codex project and send “Set this chat as the project coordinator.” You can also select and send Thread for Codex in the message box. Existing project chats appear automatically. Chats that have not received an assignment appear under **未派工旧串** (Unassigned existing chats). Each project has one coordinator, which you can change in the sidebar.

3. Give it a task, such as “Ask the route planner for two weekend routes and the map thread to check the stops.” Assignments go directly to an idle worker with no queued tasks. If the worker is busy, has work queued, or its availability is unclear, the assignment joins the native queue. Select **打开项目空间** (Open project space) at the end of a coordinator reply to open the dashboard. Select **← 返回协调者** (Back to coordinator) in a worker reply to return to the current coordinator.

To upgrade, rerun the install command for your system. After active tasks finish, quit and reopen Codex. Review `SessionStart`, `UserPromptSubmit`, and `Stop` under Settings → Hooks. If Codex reports that a hook has changed, trust the updated hook after review. Existing chats and project records that can be matched to the new project space are kept. [Hook notes](plugins/codex-director/hooks/README.md)

## Using the project dashboard

If Codex shows your project but the plugin cannot find it, reinstall from a checkout with the SQLite compatibility fix. Once active tasks finish, quit and reopen Codex. In the original main chat, send “Set this chat as the project coordinator.” The first successful registration provides an **Open project space** link for the reply.

Open **项目指挥台** (Project dashboard) in a project chat's side panel. The current chat determines the project and management permissions. The **打开项目空间** (Open project space) link in a new coordinator reply opens a local read-only view of that project. Reopen the same link without entering a pairing key. Older links and unconnected views show the connection steps, with an optional pairing key form.

The sidebar shows **Waiting for you**, **In progress**, **Replied**, **Shared Project Memory**, **Token Usage**, and **Completed**, in that order. The **Unassigned existing chats** and **Excluded from collaboration** sections appear at the bottom when they have entries.

| What you want to do | Where to go |
| --- | --- |
| Check progress or answer a question | Read the question or reply summary below a chat’s title. Select the title to open that chat. Queue status appears beside the title. |
| Edit a short name, responsibility, or status | Use the **⋯** menu next to a chat. Reopening a completed item keeps its summary. A follow-up starts a new turn. |
| Change the coordinator | Use **设为协调者** (Set as coordinator) in the chosen chat's sidebar or in its **⋯** menu. |
| Organize project chats | Select **整理线程** (Organize threads) in the coordinator’s sidebar. The coordinator reviews responsibilities and decisions, then excludes redundant chats. If the host cannot send the instruction, follow the prompt to copy and send it. |
| Exclude or restore a chat | Use the **⋯** menu to exclude a chat. Restore it under **已移出协作** (Excluded from collaboration). The chat and its history stay in Codex. |
| See overlapping file edits | The panel shows the chats and paths involved when active workers recently changed the same file. |
| Edit shared project memory | Expand **项目共享记忆** (Shared Project Memory) to review or edit the project brief and decisions. Workers receive unseen changes on later assignments or prompts. |
| See usage by model | Expand **Token 用量** (Token Usage) to see input, output, and totals. Usage for an existing worker starts with its first project assignment. |

## Local data and switching versions

The panel stores its registry at `~/.codex/codex-director/panel.sqlite3`, or under `CODEX_HOME` if set. It reads task status and token counts from Codex's local records. Refreshing the panel does not call a model. See the [privacy notes](PRIVACY.md).

If the original plugin is installed, the installer keeps it and enables Thread for Codex. To switch back, add `--restore-original` to the install command. If an open Codex window still shows the old plugin entry, save your work and reopen the app.

## Credits and license

Thread for Codex has its own version sequence starting at `1.0.0` and keeps the original skill name for existing projects. The workflow builds on Claire Novotny LLC's [Codex Director 0.8.18](https://github.com/novotnyllc/codex-director/tree/f3470cd1b8cdf45ebff110ea22ca5c311674841c). The sidebar integration follows the approach used by [Codex Agent Panel](https://github.com/ylimingtju/codex-agent-panel).

[How Claude Projects organizes threads](https://code.claude.com/docs/en/claude-projects#how-a-project-is-organized) · [MIT license](LICENSE) · [Release notes](CHANGELOG.md)
