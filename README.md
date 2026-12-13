# Thread for Codex

**在 Codex 的项目指挥台分派任务、查看进展，并回到各个执行串继续追问。**

中文 · [English](README.en.md)

| 系统 | 可下载版本 | 安装包 |
| --- | --- | --- |
| macOS | **v2.0.0** | [下载 ZIP](https://github.com/ylimingtju/thread-for-codex/releases/download/v2.0.0/thread-for-codex-macos.zip) |
| Windows | **v2.0.0** | [下载 ZIP](https://github.com/ylimingtju/thread-for-codex/releases/download/v2.0.0/thread-for-codex-windows.zip) |

[安装说明](#安装与启动) · [v2.0.0 更新说明](CHANGELOG.md#v200) · [早期版本实测与常见问题](docs/release-v1.1.0.md#zh)

![Thread for Codex：主线统筹，分线追问](docs/images/github-cover.jpg)

https://github.com/user-attachments/assets/0856a18c-5c2a-4331-8852-6e93fce16e8e

![Thread for Codex v2.0 项目指挥台示意](docs/images/panel-preview-v2.0.png)

比如做一份城市步行指南，可以在协调者聊天里定方向，让一个执行串规划路线、另一个核对地图。路线串需要你选河畔还是老城时，问题会出现在右栏，点标题就能在原串答复。

同一 Codex 项目内未归档的主聊天会自动纳入项目空间。协调者根据长期分工和最近的派工安排工作，并记录项目目标及已确认决定。执行串会收到尚未同步的项目共识。

## 安装与启动

需要已登录的 Codex 桌面端、支持 `codex plugin` 的 Codex 命令行，以及 Python 3.9 或以上。插件只使用 Python 标准库。

1. 下载并解压对应系统的 ZIP。在源码根目录运行安装命令。两份 ZIP 来自同一提交，使用同一安装器。也可用 Git 检出标签 `v2.0.0`。macOS 用户请选一个准备长期保留的目录。

   | 系统 | 安装命令 |
   | --- | --- |
   | Windows PowerShell | `py -3 .\install.py` |
   | macOS | `python3 install.py` |

   Windows 也可使用 `python .\install.py`。安装器优先使用 Microsoft Store 版 Codex 自带的命令行，再查找 PATH 中的 `codex.exe` 和常见独立安装路径。可用 `--codex 'C:\path\to\codex.exe'` 指定命令行程序。Windows 安装器会在 Codex 数据目录准备本地插件源并记录 Python 路径，更换 Python 后请重新运行安装器。

2. 在项目内打开选定的聊天并说「把当前聊天设为本项目的协调者」，也可在输入框选中并发送 Thread for Codex 插件。同项目的旧串自动显示，未收到派工的聊天在「未派工旧串」中。每个项目有一位协调者，可以从面板切换。

3. 接着说具体任务，例如「让路线串列出两个周末方案，让地图串核对沿途站点」。空闲且无待办的执行串会直接收到任务，忙碌、已有队列或状态不明的执行串会在原生队尾排队。点协调者回复末尾的「打开项目空间」可查看项目，点执行串回复末尾的「← 返回协调者」可回到当前协调者。

升级时，重新运行对应平台的安装命令。现有任务结束后退出并重新打开 Codex。在「设置 → Hooks」审查 `SessionStart`、`UserPromptSubmit` 和 `Stop`，如 Codex 提示规则有变化，请信任更新后的规则。已有聊天与可识别的项目记录会保留。 [Hook 说明](plugins/codex-director/hooks/README.md)

## 使用右侧项目指挥台

如果新版 Codex 能显示项目，但插件提示聊天不属于本地项目，请从包含 SQLite 兼容修复的源码目录重新安装。等正在运行的任务结束后，完全退出并重新打开 Codex，在原主聊天中发送「把当前聊天设为本项目的协调者」。首次登记成功后，回复末尾会有「打开项目空间」链接。

在项目聊天的侧栏打开「项目指挥台」，Codex 会根据当前聊天识别项目和管理权限。协调者新回复中的「打开项目空间」会打开该项目的本机只读视图，重开同一链接时无需再次输入配对码。旧链接或未连接的项目空间会显示连接入口，也可以展开「使用只读配对码」。

面板从上到下依次为「等你回复」「进行中」「已回复」「项目共享记忆」「Token 用量」「已完成」。有对应记录时，底部还会显示「未派工旧串」和「已移出协作」。

| 要做的事 | 操作 |
| --- | --- |
| 看进展或在原串答复 | 看各组标题下的问题或答复摘要。点聊天标题打开原串。排队等状态显示在标题旁。 |
| 调整简称、分工或状态 | 在执行串的「⋯」菜单编辑简称与分工，标为已完成或重新打开。重新打开会保留摘要，收到新追问后开始新一轮。 |
| 切换协调者 | 在目标聊天的右栏点「设为协调者」，或用对应条目的「⋯」菜单。 |
| 一键整理线程 | 在协调者右栏点「整理线程」。协调者会整理分工与共享决定，并把确认冗余的聊天移出协作。若宿主无法直接发送，按面板提示复制并发送指令。 |
| 移出或恢复协作 | 从条目的「⋯」菜单移出，在「已移出协作」中恢复。聊天历史保留。 |
| 看文件撞车提醒 | 两个活跃执行串近期修改同一文件时，面板顶部会提示相关聊天与路径。 |
| 编辑共享记忆 | 展开「项目共享记忆」查看或编辑项目简介和决定。后续派工或提问时，执行串会收到尚未同步的变动。 |
| 查看用量 | 展开「Token 用量」按模型查看输入、输出和合计，已有聊天从首次项目派工起算。 |

## 本机数据与版本切换

面板记录保存在 `~/.codex/codex-director/panel.sqlite3`；设置了 `CODEX_HOME` 时使用相应目录。面板从 Codex 本机记录读取任务状态和 Token 用量，刷新时无需调用模型。具体数据范围见 [隐私说明](PRIVACY.md)。

如果装过作者原版，安装器会保留它并启用 Thread for Codex。要切回原版，在安装命令后加 `--restore-original`。若已打开的 Codex 仍显示旧插件入口，保存工作后重新打开应用。

## 来源与许可

Thread for Codex 从 `1.0.0` 起独立编号，保留原来的技能调用名，方便已有项目继续使用。工作流基于 Claire Novotny LLC 的 [Codex Director 0.8.18](https://github.com/novotnyllc/codex-director/tree/f3470cd1b8cdf45ebff110ea22ca5c311674841c)，对话侧栏的接入方式参考了 [Codex Agent Panel](https://github.com/ylimingtju/codex-agent-panel)。

[Claude Projects 讨论串的官方说明](https://code.claude.com/docs/en/claude-projects#how-a-project-is-organized) · [MIT 许可证](LICENSE) · [版本说明](CHANGELOG.md)
