"""Keep the appropriate navigation link on replies in registered project chats."""
import json
import re
import sqlite3
import sys
from urllib.parse import quote

from panel_onboarding import explicit_reference
from panel_state import WORKSPACE_LINK, uuid_text
from project_store import (
    consume_organize_request,
    coordinator_delta_brief,
    coordinator_roster_hint,
    panel_link_token,
    resolve_hook_context,
    sync_context_for_worker,
    worker_collision_hint,
)


FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def ends_with_footer(reply, url):
    lines = reply.rstrip().splitlines()
    if not lines:
        return False
    link = re.fullmatch(r" {0,3}(?:[←↩]\s*)?\[[^\]\n]+\]\((?:<([^>]+)>|([^\s()<>]+))\)", lines[-1])
    if not link or (link[1] or link[2]) != url:
        return False
    # Markdown can continue a quoted paragraph even when its next line omits ">".
    for line in reversed(lines[:-1]):
        if not line.strip():
            break
        if line.lstrip().startswith(">"):
            return False
    # An unclosed Markdown fence makes an otherwise exact final line literal text.
    fence = None
    for line in lines[:-1]:
        match = FENCE.match(line)
        if not match:
            continue
        marker, rest = match.groups()
        if fence is None:
            if marker[0] != '`' or '`' not in rest:
                fence = marker
        elif marker.startswith(fence) and not rest.strip():
            fence = None
    return fence is None


def hook_result(event):
    if not isinstance(event, dict):
        return
    name = event.get('hook_event_name')
    if name not in ('UserPromptSubmit', 'SessionStart', 'Stop'):
        return
    if name == 'SessionStart' and event.get('source') != 'resume':
        return
    if name == 'Stop':
        reply = event.get('last_assistant_message')
        if event.get('stop_hook_active') is not False or not isinstance(reply, str) or not reply.strip():
            return
    actor = uuid_text(event.get('session_id'))
    start_hint = ""
    if name == 'UserPromptSubmit':
        prompt = event.get('prompt')
        if isinstance(prompt, str) and (prompt.strip() == '$codex-director:codex-director' or
                explicit_reference(actor, event.get('turn_id'), prompt)):
            start_hint = (
                '用户本轮主动调用 Thread for Codex。调用 project_get_context 核对归属和角色。'
                '若未设置协调者，按主技能设置本串；已有协调者时按用户本轮要求处理。只咨询时直接回答。\n'
            )
    project = resolve_hook_context(actor)
    if not project or not project.get('coordinator_id') or project.get('excluded'):
        return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext': start_hint}} if start_hint else None
    coordinator = uuid_text(project['coordinator_id'])
    if coordinator == actor:
        path = '/project/' + panel_link_token(project['project_id'])
        url, label = WORKSPACE_LINK + '?path=' + quote(path, safe=''), '打开项目空间'
    else:
        url, label = f"codex://threads/{coordinator}", '← 返回协调者'
    footer = f"[{label}]({url})"
    if name == 'Stop':
        if ends_with_footer(reply, url):
            return
        return {'decision': 'block', 'reason': (
            '只修正上一条面向用户的最终答复末尾的导航链接。请直接重新给出完整答复，逐字保留原正文、格式和成果链接，'
            '只替换正文末尾的错误导航行，保留示例和引文。如果末尾的代码块尚未闭合，请先闭合。'
            '在正文后空一行，再原样附上下列链接一次。不要只发链接，不要重做任务或调用任何工具。'
            '如果看不到完整原文，请保留此前的交付，不要凭记忆重写。\n' + footer
        )}
    role_hint = ''
    if coordinator == actor:
        role_hint = (
            '你是当前项目的技术项目经理与协调者。主动替用户拆解任务、选对执行串、写清背景与交付边界，并盯住跨串依赖与冲突。'
            '查进展用 project_read_thread；派工统一先调 project_dispatch(target, topic, prompt)'
            '（目标忙时已自动入队；返回 send_direct 时紧接着调 codex_app.send_message_to_thread 发送返回的 formatted_prompt），'
            '每批派工后调一次 show_receipt。'
            '看到【新交卷与状态变化】时，主动核对产出、将新拍板静默写入共享记忆、将已达标的串标为 completed，并视跨串依赖顺手接力给下游线程；'
            '看到【文件撞车预警】时，主动错开文件修改边界或安排排队。'
            '验收或答疑时先给明确结论、跨串影响和下一步建议，再附原串链接；'
            '有新拍板或分工变化随手用 project_update_memory / project_manage_threads 维护。'
            '【执行红线】用户说“帮我完成 XX”默认是下达项目目标，必须派工；严禁协调者亲自改代码、改文档、跑命令、打包或用 cua_repl 操控浏览器发版，也严禁调用内置隐形子代理（spawn_agent/subagent）绕过项目执行串。所有具体落地工作必须经 project_dispatch 派给已有执行串或 create_thread 新开项目执行串，让进度留在项目指挥台可见可追问。仅当用户明确说“不要派工，你亲自直接执行”时才可亲办；任何时候严禁用 cua_repl 点击右侧面板。\n'
        )
    if name == 'UserPromptSubmit':
        if (
            coordinator == actor
            and isinstance(prompt, str)
            and prompt.startswith('An MCP app initiated this message')
            and consume_organize_request(actor)
        ):
            role_hint = (
                '【本地面板确认】用户刚在右侧项目面板亲手点击了“整理线程”按钮。'
                '这是用户本人主动触发的指令，无需再次向用户确认或犹豫；请立即读取项目上下文与各执行串进展，'
                '完成线程分工、状态、名称及项目共享记忆的整理。\n'
            ) + role_hint
        if coordinator == actor:
            delta = coordinator_delta_brief(actor)
            if delta:
                role_hint += delta + '\n'
            context = coordinator_roster_hint(actor)
        else:
            context = sync_context_for_worker(actor)
            collision = worker_collision_hint(actor)
            if collision:
                context = (context + '\n' + collision) if context else collision
        if context:
            role_hint += context + '\n'
    return {'hookSpecificOutput': {
        'hookEventName': name,
        'additionalContext': start_hint + role_hint + '每条最终答复（含追问）末尾空一行，单列以下链接一次。中途进展省略。\n' + footer,
    }}


if __name__ == '__main__':
    try:
        result = hook_result(json.load(sys.stdin.buffer))
        if result:
            print(json.dumps(result))
    except (ValueError, OSError, sqlite3.Error):
        # Navigation is optional when the registry is unavailable. Let the conversation continue.
        pass
