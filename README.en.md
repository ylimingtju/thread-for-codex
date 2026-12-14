# Thread for Codex 3.0.1

Give one coordinator your goal in a Codex project. Separate chats handle the work. Follow progress in the sidebar and open the original chat to ask about a result.

[简体中文](README.md) · English

[Quick start](docs/quick-start.en.md) · [Upgrade and rollback](docs/upgrade.md#english) · [Release notes](CHANGELOG.md#v301)

[v3.0.1 release notes and assets](https://github.com/ylimingtju/thread-for-codex/releases/tag/v3.0.1)

| System | Version | Package | Run from the extracted package folder |
| --- | --- | --- | --- |
| macOS | v3.0.1 | [thread-for-codex-macos.zip](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.1/thread-for-codex-macos.zip) | `python3 install.py` |
| Windows | v3.0.1 | [thread-for-codex-windows.zip](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.1/thread-for-codex-windows.zip) | `py -3 .\install.py` in PowerShell |

**What changed**　The plugin now reads project membership from the new Codex SQLite settings. Older chats already included in collaboration stay visible even without a new assignment from the current coordinator.

![Thread for Codex 3.0.1 English cover](docs/images/v3/cover-en.jpg)

## Video walkthrough · 3:36

[![Video cover for the Notes dark mode walkthrough](docs/images/v3/video-cover.png)](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Thread-for-Codex-3.0.0-1080p-1.25x.mp4)

[1080p video](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Thread-for-Codex-3.0.0-1080p-1.25x.mp4) · [1440p video](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Thread-for-Codex-3.0.0-1440p-1.25x.mp4) · [Chinese subtitles](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Notes-1.25x.zh.srt) · [English subtitles](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Notes-1.25x.en.srt)

*Mandarin narration with Chinese and English subtitles. The collaboration scenes use sample data. At 03:00, see the Notes app switch between light and dark modes.*

<details>
<summary>View all 11 chapters</summary>

- `00:00` Add dark mode to Notes
- `00:12` Meet the coordinator, UI chat, and test chat
- `00:24` Choose a package and install on macOS
- `00:44` Set up the coordinator
- `01:00` Specify the goal and the order of work
- `01:24` Check progress in the sidebar
- `01:44` Choose the theme for first launch
- `02:12` Start testing once the UI is ready
- `02:36` Review the delivery and local test results
- `03:00` Try light and dark modes in Notes
- `03:20` Recap and project links

</details>

## Add dark mode to 小记 Notes

When design and testing happen in separate chats, you have to pass on each design decision and remember when the build is ready to test. In this fictional example, you give the coordinator both the goal and the order of work.

![Coordinator chat and the Notes sidebar](docs/images/v3/overview.png)

*Assign work in the coordinator chat and follow each worker in the sidebar.*

> Add dark mode to 小记 Notes. Have the UI chat work on colors and theme switching. Ask the test chat to prepare a checklist now and run the checks once the UI is ready.

![Task order for dark mode in Notes](docs/images/v3/workflow-en.png)

*The UI work and checklist can start together. The test run waits for the UI delivery.*

### 1. See who picked up the work

The coordinator uses the chats you name or their existing roles. The UI chat can start work while the test chat prepares its checklist. Once Codex confirms delivery or queuing, the coordinator tells you who has each task. You can assign something else right away.

![Example assignments for the UI and test chats](docs/images/v3/step-1-dispatch.png)

*Check the dispatch receipt to see who owns each task.*

### 2. Check the sidebar

Select **打开项目空间** (Open project space) at the end of a coordinator reply. The sidebar shows short updates, links to the original chats, and token usage. You can also ask for progress in the coordinator chat.

| Group | What you might see in Notes |
| --- | --- |
| 等你回复 · Waiting for you | The UI chat needs a decision about the theme on first launch |
| 进行中 · In progress | The test chat is preparing checks, or a task is queued |
| 已完成 · Completed | A worker has delivered an item. Open the title to see the result |

![Waiting for you, In progress, and Completed](docs/images/v3/step-2-panel.png)

*Start with Waiting for you to find decisions that need your input.*

### 3. Decide in the UI chat

Decide how the app should look on first launch in the UI chat. **← 返回协调者** (Back to coordinator) only opens the coordinator chat. Once there, you can send this message.

> Please confirm that “follow the system theme on first launch and allow manual switching” is saved as a project decision and include it in the handoff to the test chat.

The test chat may already be preparing its checklist. The decision travels with a relevant follow-up assignment. It won’t update a turn already in progress.

![First-launch theme choice in the UI chat](docs/images/v3/step-3-decision.png)

*Follow the system theme on first launch and allow manual switching later.*

### 4. Review the result in the original chat

Your original request already covers running the checks. Once the UI meets the agreed condition, the coordinator can hand off the test run. If Codex cannot trigger the handoff immediately, your next message prompts the coordinator to check existing receipts and your latest instructions before sending any step still due. You can simply ask for progress.

> Has the test chat received the theme decision? Is the test run awaiting dispatch, queued, or underway?

When results are available, follow the link in the summary to review first launch, manual switching, and text readability in both themes. Ask about a specific button’s contrast in the test chat.

![Example test summary and link to the original chat](docs/images/v3/step-4-result.png)

*Open the original chat to inspect results and ask a follow-up question.*

![Light and dark sidebars with token usage at the same moment](docs/images/v3/themes.png)

*Both themes show the same tasks and token counts using sample data.*

## Assignments, handoffs, and notifications

- **Keep assigning work.** The coordinator sends directly when the worker is idle with an empty queue. If it is busy, has work queued, or its status is unclear, the coordinator tries the native queue. It waits for results in the current turn only when asked.
- **Set conditions for the next step.** If Codex cannot start the handoff immediately, the coordinator checks for cancellations, changes, and prior receipts the next time you message it. It then sends any authorized step that is due. You can move on to another topic without repeating the request.
- **Manage collaboration in chat.** Change responsibilities, organize older chats, edit shared decisions, or switch coordinators in chat. The sidebar is read-only. You can keep working in chat if it fails to load.
- **Check completion and dispatch separately.** Codex can alert you when native notifications are supported and enabled. The coordinator catches you up with a result and link on your next message. Check the dispatch or queue receipt to see whether the next step has been assigned.

Immediate handoffs while the coordinator is idle, direct chat updates without another model call, archive restoration, and Windows 3.0 installs and upgrades still need desktop verification. [Release notes](CHANGELOG.md)

## Install and start

Use a signed-in Codex desktop app, a CLI that supports `codex plugin`, and Python 3.9 or later. Extract the package and run the command above for your system. In a project chat, say “Set this chat as the project coordinator.” Then give it your first task.

[Quick start and troubleshooting](docs/quick-start.en.md) · [Migration and rollback](docs/upgrade.md#english) · [Local data and privacy](PRIVACY.md#english) · [Hook settings](plugins/codex-director/hooks/README.md#english)

## Credits and license

Thread for Codex has its own version sequence starting at `1.0.0` and keeps the original skill name for existing projects. The workflow builds on Claire Novotny LLC's [Codex Director 0.8.18](https://github.com/novotnyllc/codex-director/tree/f3470cd1b8cdf45ebff110ea22ca5c311674841c). The sidebar integration follows the approach used by [Codex Agent Panel](https://github.com/ylimingtju/codex-agent-panel).

[How Claude Projects organizes threads](https://code.claude.com/docs/en/claude-projects#how-a-project-is-organized) · [MIT license](LICENSE) · [Release notes](CHANGELOG.md)
