# Thread for Codex 3.0.1

在一个 Codex 项目里，把目标交给协调者，让不同聊天分头处理。你可以随时看进度，点回负责的聊天追问细节。

简体中文 · [English](README.en.md)

[快速上手](docs/quick-start.md) · [升级与回退](docs/upgrade.md#中文) · [更新说明](CHANGELOG.md#v301)

[v3.0.1 发布说明与附件](https://github.com/ylimingtju/thread-for-codex/releases/tag/v3.0.1)

| 系统 | 版本 | 安装包 | 解压后在安装包根目录运行 |
| --- | --- | --- | --- |
| macOS | v3.0.1 | [thread-for-codex-macos.zip](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.1/thread-for-codex-macos.zip) | `python3 install.py` |
| Windows | v3.0.1 | [thread-for-codex-windows.zip](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.1/thread-for-codex-windows.zip) | PowerShell 中运行 `py -3 .\install.py` |

**本次修复**　新版 Codex 的项目归属识别已适配 SQLite。已纳入协作的历史串即使没收到当前协调者的派工，也能在右栏找到。

![Thread for Codex 3.0.1 中文封面](docs/images/v3/cover-zh.jpg)

## 视频演示 · 3 分 36 秒

[![小记 Notes 深色模式视频封面](docs/images/v3/video-cover.png)](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Thread-for-Codex-3.0.0-1080p-1.25x.mp4)

[1080p 视频](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Thread-for-Codex-3.0.0-1080p-1.25x.mp4) · [1440p 视频](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Thread-for-Codex-3.0.0-1440p-1.25x.mp4) · [中文字幕](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Notes-1.25x.zh.srt) · [英文字幕](https://github.com/ylimingtju/thread-for-codex/releases/download/v3.0.0/Notes-1.25x.en.srt)

*中文男声讲解，配中英文字幕。协作流程使用示例数据，03:00 起展示小记 Notes 的实际深浅色切换。*

<details>
<summary>查看 11 个章节</summary>

- `00:00` 给小记加上深色模式
- `00:12` 协调者、界面串与测试串
- `00:24` 选择安装包与 macOS 安装
- `00:44` 首次启用协调者
- `01:00` 交代需求与任务顺序
- `01:24` 在右栏查看进度
- `01:44` 决定首次打开时的主题
- `02:12` 界面交付后再测试
- `02:36` 查看交付与本地测试结果
- `03:00` 小记 Notes 实际操作
- `03:20` 协作流程回顾与项目入口

</details>

## 给小记 Notes 加上深色模式

如果界面和测试在两个聊天里推进，你得记着把配色决定转给测试串，还要判断界面何时可以开始测。下面用一个虚构项目演示如何把这些要求一次交代清楚。

![协调者与小记项目右栏全景](docs/images/v3/overview.png)

*在协调者聊天里安排工作，在右栏查看各串进度。*

> 给小记 Notes 增加深色模式。界面串负责配色和主题切换，测试串先准备检查项。等界面串交付后，再请测试串实际验证。

![小记深色模式的分工与先后顺序](docs/images/v3/workflow-zh.png)

*配色设计和准备检查项可以并行，实际测试要等界面交付。*

### 1. 看谁接手了任务

协调者按你点名的聊天或已有分工选串。界面串开始改界面，测试串可以同时准备检查项。收到派工或入队回执后，协调者简短说明分工，你就可以继续安排其他工作。

![界面串和测试串的派工示例](docs/images/v3/step-1-dispatch.png)

*查看派工回执，确认各串分别负责什么。*

### 2. 从右栏看进度

点协调者回复末尾的「打开项目空间」。右栏显示短摘要、原串入口和 Token 用量。你也可以留在协调者聊天里问进度。

| 分组 | 在小记里可能看到什么 |
| --- | --- |
| 等你回复 | 界面串需要你决定首次启动时的主题 |
| 进行中 | 测试串正在准备检查项，或任务已排队 |
| 已完成 | 某项工作已交付，点标题可查看结果 |

![等你回复、进行中、已完成三组状态](docs/images/v3/step-2-panel.png)

*先看「等你回复」，找到需要你决定的事项。*

### 3. 在界面串作决定

在界面串确认首次启动时的主题。点「← 返回协调者」只会切换聊天。回到协调者后，可以这样确认决定和交接安排。

> 请确认「首次启动默认跟随系统，允许手动切换」已记入项目决定，安排实测时把这条要求发给测试串。

测试串可能已经在准备检查项。新决定会随相关的后续派工传递，正在执行的回合不会因此实时更新。

![界面串中的首次启动主题选择](docs/images/v3/step-3-decision.png)

*首次启动跟随系统，之后仍可手动切换。*

### 4. 回到原串核对结果

最初的请求已包含实测。界面交付满足约定条件后，协调者按原委托接力。若无法即时触发，下次给协调者发消息时会先核对回执和最新指示，再补派仍需执行的步骤。无需重复委托，可以直接问进度。

> 测试串收到主题决定了吗？实测现在是待派、已排队，还是已开始？

有结果后，点简报中的原串链接，查看首次启动、手动切换和两套配色下的文字可读性检查结果。想了解某个按钮的对比度，可以直接在测试串追问。

![测试串的交付摘要和原串入口](docs/images/v3/step-4-result.png)

*回到原串查看测试结果，针对具体问题继续追问。*

![同一时刻的浅色与深色右栏及 Token 用量](docs/images/v3/themes.png)

*两种主题展示同一组任务和 Token 用量，图中为示例数据。*

## 派工、接力与通知

- **派工后可以继续聊天。** 目标空闲且没有待办时直发，忙碌、排队或状态不明时尝试加入原生队列。只有明确要求等待，协调者才留在当前回合等结果。
- **按交付条件接力。** 若 Codex 无法即时触发，下一次给协调者发消息时会先核对取消、改口和已有回执，再补派符合条件的步骤。无需重复交代。
- **在聊天中管理协作。** 调整分工、整理旧聊天、更新共享决定或切换协调者，都在聊天中提出。右栏只读，加载失败时仍可在聊天中继续。
- **完成通知和派工回执分开看。** Codex 支持并已开启原生通知时，可收到完成提醒。下次与协调者对话时补报结果和原串链接。请以派工或入队回执判断下一步是否已安排。

协调者空闲时的即时接力、免额外模型调用的聊天内直投、归档恢复及 Windows 3.0 安装与升级仍待桌面验收。[查看版本变化](CHANGELOG.md)

## 安装与启动

需要已登录的 Codex 桌面端、支持 `codex plugin` 的命令行和 Python 3.9 或以上。解压并运行上方对应命令，在项目聊天里说「把当前聊天设为本项目的协调者」，然后交代第一项任务。

[快速上手与常见问题](docs/quick-start.md) · [迁移与回退](docs/upgrade.md#中文) · [本机数据与隐私](PRIVACY.md#简体中文) · [Hook 设置](plugins/codex-director/hooks/README.md)

## 来源与许可

Thread for Codex 从 `1.0.0` 起独立编号，保留原来的技能调用名，方便已有项目继续使用。工作流基于 Claire Novotny LLC 的 [Codex Director 0.8.18](https://github.com/novotnyllc/codex-director/tree/f3470cd1b8cdf45ebff110ea22ca5c311674841c)，对话侧栏的接入方式参考了 [Codex Agent Panel](https://github.com/ylimingtju/codex-agent-panel)。

[Claude Projects 讨论串的官方说明](https://code.claude.com/docs/en/claude-projects#how-a-project-is-organized) · [MIT 许可证](LICENSE) · [版本说明](CHANGELOG.md)
