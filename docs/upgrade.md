# 升级与回退 / Upgrade and rollback

[中文](#中文) · [English](#english)

## 中文

本指南适用于 Thread for Codex 3.0.1。[首次安装](quick-start.md) · [发布与下载](https://github.com/ylimingtju/thread-for-codex/releases)

Windows 新装、迁移与回退仍待真机验收。

### 安装或更新

1. 等正在执行的任务结束。保留解压好的 v2.0.0 根目录，其中应有 `install.py` 和 `plugins`。升级前，另存一份插件数据备份。默认目录是 `~/.codex/codex-director`，指定了 `CODEX_HOME` 时使用该目录下的 `codex-director`。请在 Codex 退出后备份。
2. 将 3.0.1 解压到单独的目录，进入含有 `install.py` 的根目录。macOS 运行 `python3 install.py`，Windows PowerShell 运行 `py -3 .\install.py`。检查安装器报告的启用版本。
3. 重新打开 Codex，检查[插件规则](../plugins/codex-director/hooks/README.md)。回到原项目，让协调者列出当前分工、最近决定和待接力事项。派工记录不明时，先核对原串和队列。

### 第一次进入 3.0

| 本机记录 | 3.0 安装器的处理 |
| --- | --- |
| 仅有 v2 的 `panel.sqlite3` | 复制到独立的 `panel-v3.sqlite3`，保留原库。 |
| 已有 `panel-v3.sqlite3` | 继续使用已有的 3.0 库。 |
| 两者都没有 | 首次启用时创建 3.0 库。 |

每个项目首次整理会核对同项目旧聊天，包括已归档和曾移出协作的聊天。已有分工、决定及来源可以沿用。协调者可以将有用的串重新纳入协作。原生归档只在确需使用且获得授权时才尝试恢复，受 Codex 能力限制。项目归属不明时先核实。后续按变化更新。

### 切回 v2 或上游插件

**从 3.0 源码根目录**运行对应命令。将示例路径换成实际解压的 v2.0.0 根目录。两个选项互斥。

| 目标 | macOS | Windows PowerShell |
| --- | --- | --- |
| Thread for Codex v2.0.0 | `python3 install.py --restore-v2 "/path/to/v2.0.0"` | `py -3 .\install.py --restore-v2 "C:\Apps\v2.0.0"` |
| 已安装的上游 Codex Director | `python3 install.py --restore-original` | `py -3 .\install.py --restore-original` |

切回 v2 后使用 v2 的插件记录，3.0 的数据仍单独保留。两个版本的本地分工和决定不会自动双向合并。回退前后都应核对已送达或排队的任务，切换版本不会撤回原生消息。要再用 3.0，回到 3.0.1 安装目录运行普通安装命令。切换后重新打开 Codex，核对启用版本和原项目。

## English

This guide covers Thread for Codex 3.0.1. [First installation](quick-start.en.md) · [Releases and downloads](https://github.com/ylimingtju/thread-for-codex/releases)

Fresh installs, migration, and rollback on Windows still need desktop verification.

### Install or update

1. Let active tasks finish. Keep the extracted v2.0.0 folder containing `install.py` and `plugins`. Before upgrading, quit Codex and back up the plugin data directory. It defaults to `~/.codex/codex-director`, or the `codex-director` folder under `CODEX_HOME` when set.
2. Extract 3.0.1 into a separate folder and open the directory containing `install.py`. Run `python3 install.py` on macOS or `py -3 .\install.py` in Windows PowerShell. Check the version the installer enabled.
3. Reopen Codex and review the [hook rules](../plugins/codex-director/hooks/README.md#english). Return to the project and ask the coordinator for current roles, recent decisions, and pending handoffs. If dispatch status is unclear, check the original chat and queue first.

### First use of 3.0

| Local records | What the 3.0 installer does |
| --- | --- |
| Only the v2 file `panel.sqlite3` exists | Copies it to a separate `panel-v3.sqlite3` and keeps the original. |
| `panel-v3.sqlite3` already exists | Reuses the existing 3.0 database. |
| Neither file exists | Creates the 3.0 database on first use. |

The first review in each project covers existing chats in that project, including archived and previously excluded ones. It can reuse roles, decisions, and their sources. The coordinator can bring useful chats back into collaboration. Unarchiving in Codex requires a reason, authorization, and host support. Chats with uncertain membership need verification first. Later reviews focus on changes.

### Switch back to v2 or the upstream plugin

Run one command **from the 3.0 source folder**. Replace the example path with the extracted v2.0.0 folder. The two options are mutually exclusive.

| Target | macOS | Windows PowerShell |
| --- | --- | --- |
| Thread for Codex v2.0.0 | `python3 install.py --restore-v2 "/path/to/v2.0.0"` | `py -3 .\install.py --restore-v2 "C:\Apps\v2.0.0"` |
| Previously installed upstream Codex Director | `python3 install.py --restore-original` | `py -3 .\install.py --restore-original` |

Switching back to v2 uses its own plugin records and keeps the 3.0 database separate. Local roles and decisions do not sync back and forth between versions. Check sent and queued work before and after switching. Switching versions leaves native messages in place. To return to 3.0, run the normal install command from the 3.0.1 package folder. Reopen Codex and check the active version and project after each switch.
