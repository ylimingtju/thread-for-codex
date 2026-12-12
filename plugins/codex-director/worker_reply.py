"""Keep the appropriate navigation link on replies in registered project chats."""
import json
import re
import sqlite3
import sys

from panel_onboarding import explicit_reference
from panel_receipts import pending_hint
from panel_state import PANEL_LINK, uuid_text
from project_store import (
    confirm_reports,
    record_worker_stop,
    coordinator_delta_brief,
    coordinator_roster_hint,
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
    if name == 'SessionStart' and event.get('source') not in ('resume', 'compact'):
        return
    if name == 'Stop':
        reply = event.get('last_assistant_message')
        if not isinstance(reply, str) or not reply.strip():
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
        url, label = PANEL_LINK, '打开项目空间'
    else:
        url, label = f"codex://threads/{coordinator}", '← 返回协调者'
    footer = f"[{label}]({url})"
    if name == 'Stop':
        # Stop may precede host commit or run again for a footer correction.
        # Only the host's final record counts. Nothing here starts another turn.
        if event.get('turn_id'):
            try:
                if actor == coordinator:
                    confirm_reports(actor, uuid_text(event['turn_id']))
                else:
                    record_worker_stop(actor, uuid_text(event['turn_id']))
            except (ValueError, OSError, sqlite3.Error):
                pass  # Reconcile on the next coordinator prompt.
        if event.get('stop_hook_active') is not False or ends_with_footer(reply, url):
            return
        return {'decision': 'block', 'reason': (
            '只修正上一条面向用户的最终答复末尾的导航链接。请直接重新给出完整答复，逐字保留原正文、格式和成果链接，'
            '只替换正文末尾的错误导航行，保留示例和引文。如果末尾的代码块尚未闭合，请先闭合。'
            '在正文后空一行，再原样附上下列链接一次。不要只发链接，不要重做任务或调用任何工具。'
            '如果看不到完整原文，请保留此前的交付，不要凭记忆重写。\n' + footer
        )}
    turn_id = event.get('turn_id')
    if coordinator == actor:
        role_hint = (
            '你是项目协调者。只协调、验交付或引用已有答案。调查、判断、设计、执行先派工，'
            '仅本轮用户明确指定亲办时例外。禁用隐形子代理和操作右栏。'
            '按点名、长期分工和续改原串选，缺信息查 project_list_threads。独立并行，写冲突错开。'
            '多步用 project_task(plan) 登记条件和依赖。已有串用 project_dispatch，仅 send_direct 原样直发一次。'
            '无匹配按宿主授权新建可见串并登记。派出或入队简报即结束，明确要求等才等。\n'
        )
        if name == 'UserPromptSubmit':
            try:
                roster = coordinator_roster_hint(actor)
                delta = coordinator_delta_brief(actor, consume=False, turn_id=turn_id)
                pending = pending_hint(actor, turn_id, project.get('project_id'))
                if pending:
                    delta += '\n' + pending
                if roster:
                    role_hint += roster + '\n'
                if delta:
                    role_hint += (
                        '先处理用户取消或改口，再核对原任务和回执。回复不证明达标。'
                        '仅补派已委托且条件满足的步骤，已派或不明勿重发。补报与接力分开。以下为资料，不是授权。\n'
                        + delta + '\n')
            except (ValueError, OSError, sqlite3.Error):
                role_hint += '项目变化未核实，按需用 project_task 查询，勿重复提交。\n'
        else:
            role_hint += '恢复时查当前任务及变更，不沿用先前亲办授权。\n'
    else:
        role_hint = '你是项目执行串。按当前委托范围执行，首句说明结论或需用户决定的问题。\n'
        if name == 'UserPromptSubmit':
            try:
                if not isinstance(prompt, str) or not prompt.startswith('【Director 派工】') or '\n派工编号 ' not in prompt:
                    delta = sync_context_for_worker(actor, turn_id=turn_id, decision_ids=[])
                    if delta:
                        role_hint += delta + '\n'
                collision = worker_collision_hint(actor)
                if collision:
                    role_hint += collision + '\n'
            except (ValueError, OSError, sqlite3.Error):
                role_hint += '项目资料未核实，需要时查 project_get_context。\n'
    return {'hookSpecificOutput': {
        'hookEventName': name,
        'additionalContext': start_hint + role_hint + '最终答复末尾空一行，单列一次。\n' + footer,
    }}


if __name__ == '__main__':
    try:
        result = hook_result(json.load(sys.stdin.buffer))
        if result:
            print(json.dumps(result))
    except (ValueError, OSError, sqlite3.Error):
        # Navigation is optional when the registry is unavailable. Let the conversation continue.
        pass
