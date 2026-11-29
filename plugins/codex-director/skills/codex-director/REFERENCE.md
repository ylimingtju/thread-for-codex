# 项目协调按需参考

日常使用[主规则](SKILL.md)。项目状态、问答摘要和共享记忆见[项目接口](references/project-panel.md#项目接口)。新建、直发、排队和等待见[Codex 原生工具](references/runtime-adapters.md)。

## 交接示例

- 续办同一任务时，只发本轮变化和实际版本。比如「按刚改过的第三章，核对第 382 行」。
- 换串接手时，给出上游交付物的位置和版本、目标段落、允许的操作及预期交付。依赖尚未交付时先等待。
- 独立复核时，给审核串相同的对象和版本。保留两边各自的依据，协调者汇报分歧和影响，并附原串链接。
- 整理线程时，先把仍生效的决定及来源放进共享记忆，再按实际分工更新简称、移出冗余串。

## 专项入口

用户点名、旧简报明确约定，或当前工作确实需要时，执行串可使用下列原调用名。普通派工可直接在原有聊天中进行。需要时只读取相应入口。

| 入口 | 适用工作 |
|---|---|
| [director-investigate](../director-investigate/SKILL.md) | 调查事实、追踪原因与证据 |
| [director-deep-plan](../director-deep-plan/SKILL.md) | 对多约束任务制定实施方案 |
| [director-build](../director-build/SKILL.md) | 实现指定功能并交付 |
| [director-review](../director-review/SKILL.md) | 对指定版本作独立审查 |
| [director-refactor](../director-refactor/SKILL.md) | 在指定边界内调整代码结构 |
| [director-optimize](../director-optimize/SKILL.md) | 度量并改善性能 |
| [director-orchestrate](../director-orchestrate/SKILL.md) | 协调多项存在依赖的交付 |
| [director-dynamic-workflow](../director-dynamic-workflow/SKILL.md) | 根据中间结果调整后续分工 |
| [director-browser-oracle](../director-browser-oracle/SKILL.md) | 在外部分享已获授权时通过浏览器取得第二意见 |

专项技能可用 `$codex-director:director-review` 这样的完整名称调用。具体模型和权限沿用用户及项目设置，涉及外部发送时按目标、内容和授权范围执行。
