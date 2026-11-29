# Codex 原生讨论串工具

## 设置协调者

用 `director-panel.project_get_context` 确认项目及当前角色。项目无协调者时，用 `project_manage_threads` 自设。项目已有协调者时，按用户明确要求切换到指定的同项目主聊天。可在右栏直接点击「设为协调者」。原生改名、置顶和归档按用户授权使用 `set_thread_title`、`set_thread_pinned` 和 `set_thread_archived`。

## 新建、直发和排队

- 用户明确要求新开聊天时，用 `create_thread` 传当前项目的真实 ID，并沿用用户指定模型和强度。工作树须用户要求且项目支持。
- 给已有串派独立任务时，优先调 `director-panel.project_dispatch(target, topic, prompt)`（工具自动核对忙闲、注入未同步共识并补齐格式）。返回 `queued` 表示已自动加入原生队列；返回 `send_direct` 时，立刻调用 `send_message_to_thread(hostId="local", threadId=..., prompt=formatted_prompt)` 发送。如需强制入队可传 `force_queue: true`。
- 只在用户明确要求立即补充同一在办任务时才直接追加说明。保留已有聊天当前设置，除非用户指定更换。
- 成功的新建、直发和入队回执由插件关联到项目。只有 `clientThreadId` 的新建暂显示「准备中」，待正式 ID 到达后再打开、读取或续派。派发结果不明时先核对回执和队列，避免重复发出。

## 等待与核对

用户明确要求等待时，用 `wait_threads` 追踪 1–8 个目标。第一次传各目标的 `hostId` 和 `threadId`，后续加上上次的 `afterCursor`。新用户消息可打断等待。其他情形用派工回执查看。

用 `director-panel.project_read_thread` 核对交付是否对应本轮请求。摘要只含最近问答，需要更多上下文时可单独读取该串并增加轮数。确认交付后附原串链接，用户可直接进入原串追问。
