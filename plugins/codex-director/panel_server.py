"""MCP Apps conversation panel for local Director chats."""
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from uuid import UUID

import native_queue
import panel_receipts
import panel_state
import project_store

ROOT = Path(__file__).resolve().parent
VERSION = json.loads((ROOT / '.codex-plugin/plugin.json').read_text(encoding='utf-8'))['version']
MIME = 'text/html;profile=mcp-app'
ENTRY = 'ui://director-panel/entry.html'
PANEL = 'ui://director-panel/threads.html'
WORKSPACE = 'ui://director-panel/workspace.html'
RECEIPT = 'ui://director-panel/receipt.html'
PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
RESOURCES = {ENTRY: '项目空间入口', PANEL: '项目指挥台', WORKSPACE: '项目空间', RECEIPT: '派工回执'}
ORGANIZE_PROMPT = '请整理当前项目的线程分工和共享记忆。'


VIEW_KEY = {'type': 'string', 'maxLength': 256, 'description': '当前项目的只读配对码'}
PANEL_LINK_TOKEN = {'type': 'string', 'pattern': r'^[A-Za-z0-9_-]{32}$'}
UUID_FIELD = {'type': 'string', 'format': 'uuid'}
BOOLEAN = {'type': 'boolean'}
STATUS = {'type': 'string', 'enum': ['completed', 'review']}
BRIEF = {'type': 'string', 'minLength': 0, 'maxLength': project_store.MAX_BRIEF_LEN}
REVISION = {'type': 'integer', 'minimum': 0}


def object_schema(fields, required=()):
    return {'type': 'object', 'properties': fields, 'required': list(required), 'additionalProperties': False}


THREAD_FIELDS = {
    'thread_id': UUID_FIELD,
    'alias': {'type': 'string', 'minLength': 0, 'maxLength': project_store.MAX_ALIAS_LEN},
    'role_note': {'type': 'string', 'minLength': 0, 'maxLength': project_store.MAX_ROLE_LEN},
    'excluded': BOOLEAN,
    'set_coordinator': BOOLEAN,
    'status': STATUS,
    'expected_turn_id': UUID_FIELD,
}
DECISION_ID = {'type': 'string', 'pattern': project_store.DECISION_ID_RE.pattern}
DECISION = object_schema({
    'id': DECISION_ID,
    'content': {'type': 'string', 'maxLength': project_store.MAX_DECISION_LEN},
    'source_thread_id': dict(UUID_FIELD, type=['string', 'null']),
}, ('content',))
DECISIONS = {'type': 'array', 'items': DECISION, 'maxItems': project_store.MAX_DECISIONS}
MEMORY_ACTIONS = object_schema({
    'upsert': DECISIONS,
    'delete_ids': {'type': 'array', 'items': DECISION_ID, 'maxItems': project_store.MAX_DECISIONS},
    'replace_all': DECISIONS,
})


def descriptor(name, title, description, fields, *, required=(), model=False, resource=None, writes=False):
    visibility = ['model'] if model else ['app']
    if model and resource:
        visibility.insert(0, 'app')
    meta = {'ui': {'visibility': visibility}}
    if resource:
        meta['ui']['resourceUri'] = resource
        meta['openai/outputTemplate'] = resource
        meta['openai/ui'] = {'preferredModelDisplayMode': 'fullscreen' if resource in (PANEL, WORKSPACE) else 'inline'}
    if name == 'show_panel':
        meta['openai/ui']['entrypoints'] = [{'type': 'thread'}]
    elif name == 'show_workspace':
        meta['openai/ui']['entrypoints'] = [{'type': 'global'}]
    elif name == 'open_panel_link':
        meta['openai/ui']['entrypoints'] = [{'type': 'deepLink', 'patterns': [panel_state.PANEL_LINK]}]
    return {
        'name': name, 'title': title, 'description': description,
        'inputSchema': object_schema(fields, required),
        '_meta': meta,
        'annotations': {'readOnlyHint': not writes, 'destructiveHint': False, 'openWorldHint': False},
    }


TOOLS = {tool['name']: tool for tool in (
    descriptor('project_get_context', '读取项目空间', '读取当前项目的协调者、本人角色与共享记忆。',
               {'view_key': VIEW_KEY}, model=True),
    descriptor('project_list_threads', '列出本项目线程', '列出同项目主聊及分工、状态和最近派工。',
               {'include_excluded': BOOLEAN}, model=True),
    descriptor('project_read_thread', '读取项目对话摘要', '只读同项目协作串的用户请求和最终答复，支持按简称、标题或 ID 指定。',
               {'thread_id': UUID_FIELD, 'target': {'type': 'string', 'maxLength': 240}, 'all_threads': BOOLEAN,
                'max_turns': {'type': 'integer', 'minimum': 1, 'maximum': 5}}, model=True),
    descriptor('project_dispatch', '统一派工入口',
               '协调者统一派工入口：按名称或 ID 定位同项目执行串，自动核对忙闲并附带未同步的项目共识。目标忙碌时直接入队；空闲时返回可直接交给 send_message_to_thread 的完整派工消息。',
               {'target': {'type': 'string', 'maxLength': 240},
                'topic': {'type': 'string', 'maxLength': 120},
                'prompt': {'type': 'string', 'maxLength': 50000},
                'force_queue': BOOLEAN},
               required=('target', 'topic', 'prompt'), model=True, writes=True),
    descriptor('project_manage_threads', '管理项目线程',
               '协调者可编辑简称、分工、协作范围和完成状态。项目尚无协调者时可自设，经用户明确指令可切换。',
               {**THREAD_FIELDS, 'updates': {'type': 'array', 'items': object_schema(THREAD_FIELDS), 'minItems': 1}},
               model=True, writes=True),
    descriptor('project_update_memory', '更新项目共享记忆', '仅协调者可更新项目简介与已确认决定。',
               {'brief': BRIEF, 'decisions': MEMORY_ACTIONS}, model=True, writes=True),
    descriptor('enqueue_task', '加入执行串队列', '仅协调者可按用户授权将独立任务加入同项目执行串的本机 Codex 队列。',
               {'threadId': UUID_FIELD, 'prompt': {'type': 'string', 'maxLength': 60000}},
               required=('threadId', 'prompt'), model=True, writes=True),
    descriptor('show_receipt', '派工回执', '在协调者对话中显示本轮派工回执。',
               {'view_key': VIEW_KEY}, model=True, resource=RECEIPT),
    descriptor('show_entry', '项目空间入口', '打开当前聊天的项目空间入口。', {'view_key': VIEW_KEY}, resource=ENTRY),
    descriptor('show_panel', '项目指挥台', '打开当前聊天的项目空间右栏。', {'view_key': VIEW_KEY}, resource=PANEL),
    descriptor('show_workspace', '项目空间', '打开项目链接指向的本机只读项目空间。', {}, resource=WORKSPACE),
    descriptor('open_panel_link', '项目指挥台', '从当前项目对话的链接打开右栏。',
               {'url': {'type': 'string', 'enum': [panel_state.PANEL_LINK]}}, required=('url',), resource=PANEL),
    descriptor('snapshot', '读取项目空间', '刷新当前项目的统一右栏。',
               {'view_key': VIEW_KEY, 'panel_link': PANEL_LINK_TOKEN, 'receipt_turn': UUID_FIELD}),
    descriptor('open_thread', '打开原生聊天', '按用户点击打开本项目的本地聊天。',
               {'view_key': VIEW_KEY, 'panel_link': PANEL_LINK_TOKEN, 'thread_id': UUID_FIELD},
               required=('thread_id',), writes=True),
    descriptor('request_organize', '确认整理请求', '按用户点击记录一次性整理确认。', {}, writes=True),
    descriptor('copy_organize_prompt', '复制整理指令', '按用户点击将整理项目线程的指令复制到本机剪贴板。',
               {'view_key': VIEW_KEY}, writes=True),
    descriptor('set_thread_status', '更改执行串状态', '协调者可标为已完成或重新打开这一回合。',
               {'thread_id': UUID_FIELD, 'expected_turn_id': UUID_FIELD, 'status': STATUS},
               required=('thread_id', 'expected_turn_id', 'status'), writes=True),
    descriptor('panel_manage_thread', '更新项目线程', '按用户点击设置角色、编辑分工、治理协作与更改完成状态。',
               THREAD_FIELDS, writes=True),
    descriptor('panel_update_memory', '保存共享记忆', '按用户点击保存项目简介与已确认决定。',
               {'brief': BRIEF, 'decisions': DECISIONS, 'expected_rev': REVISION},
               required=('brief', 'decisions'), writes=True),
)}


class ProtocolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def resource_content(uri):
    if uri not in RESOURCES:
        raise ProtocolError(-32002, '没有这个面板资源。')
    inline = uri in (ENTRY, RECEIPT)
    modes = {ENTRY: ['inline', 'fullscreen'], RECEIPT: ['inline'],
             PANEL: ['fullscreen'], WORKSPACE: ['fullscreen']}[uri]
    meta = {'ui': {'prefersBorder': False, 'csp': {'connectDomains': [], 'resourceDomains': []}},
            'openai/ui': {'availableDisplayModes': modes, 'preferredDisplayMode': modes[0]}}
    if inline:
        meta.update({'openai/widgetShowCodexWidgetInline': True, 'openai/widgetHideAttribution': True,
                     'openai/widgetHeightHint': 49, 'openai/widgetMinFrameHeight': 0})
    page = (ROOT / 'assets/threads.html').read_text(encoding='utf-8')
    view = {PANEL: 'panel', WORKSPACE: 'workspace', ENTRY: 'entry', RECEIPT: 'receipt'}[uri]
    page = page.replace('__DIRECTOR_VIEW__', view).replace('__DIRECTOR_VERSION__', VERSION)
    return {'uri': uri, 'mimeType': MIME, 'text': page, '_meta': meta}


def open_registered(data, target):
    try:
        uid = str(UUID(target))
    except (TypeError, ValueError, AttributeError):
        raise ValueError('聊天标识无效。') from None
    if uid != target or not data.get('paired'):
        raise ValueError('请先打开当前项目的面板。')
    titles = {row['thread_id']: row['title'] for row in data['threads']
              if row['thread_id'] and row['status'] not in ('archived', 'preparing')}
    if data.get('coordinator_id'):
        titles[data['coordinator_id']] = data['coordinator_name']
    if uid not in titles:
        raise ValueError('此聊天不属于当前面板，或已经归档。')
    url = 'codex://threads/' + uid
    try:
        if sys.platform == 'win32':
            os.startfile(url)
        else:
            subprocess.run(['/usr/bin/open', '-b', 'com.openai.codex', url], check=True,
                           capture_output=True, timeout=5)
        opened = True
    except (subprocess.SubprocessError, OSError):
        opened = False
    return {'opened': opened, 'url': url, 'title': titles[uid]}


def copy_to_clipboard(text):
    try:
        if sys.platform == 'win32':
            subprocess.run(['clip'], input=text.encode('utf-16le'), check=True, capture_output=True, timeout=5)
        else:
            subprocess.run(['/usr/bin/pbcopy'], input=text, text=True, encoding='utf-8', check=True,
                           capture_output=True, timeout=5)
        return {'copied': True, 'prompt': text}
    except (subprocess.SubprocessError, OSError):
        return {'copied': False, 'prompt': text}


def validate_schema(spec, value):
    kind = spec['type']
    if kind == ['string', 'null']:
        if value is None:
            return
        kind = 'string'
    if kind == 'object' and isinstance(value, dict):
        props = spec['properties']
        if value.keys() <= props.keys() and set(spec['required']) <= value.keys():
            for key, field in value.items():
                validate_schema(props[key], field)
            return
    elif kind == 'array' and isinstance(value, list):
        if spec.get('minItems', 0) <= len(value) <= spec.get('maxItems', len(value)):
            for item in value:
                validate_schema(spec['items'], item)
            return
    elif kind == 'boolean' and isinstance(value, bool):
        return
    elif kind == 'integer' and type(value) is int:
        if spec.get('minimum', value) <= value <= spec.get('maximum', value):
            return
    elif kind == 'string' and isinstance(value, str):
        if (spec.get('minLength', 1) <= len(value) <= spec.get('maxLength', 256)
                and ('enum' not in spec or value in spec['enum'])
                and ('pattern' not in spec or re.fullmatch(spec['pattern'], value))):
            if spec.get('format') == 'uuid':
                try:
                    panel_state.uuid_text(value)
                except ValueError as exc:
                    raise ProtocolError(-32602, '无效的工具参数。') from exc
            return
    raise ProtocolError(-32602, '无效的工具参数。')


SELF_SWITCH = re.compile(
    r'(?:请\s*)?(?:(?:把|将)\s*(?:当前|本|此)(?:聊天|线程|对话|讨论串|串)\s*'
    r'(?:设为|设置为|切换为|作为)|(?:设为|设置为|切换为))\s*'
    r'(?:(?:当前|这个|该|本)项目的?\s*)?(?:协调者|总讨论)[。！!.\s]*'
    r'|(?:please\s+)?(?:use|set|make)\s+this (?:chat|thread|conversation)\s+as\s+'
    r'(?:the )?(?:project coordinator|main discussion(?: for this project)?)[.!]?',
    re.IGNORECASE,
)


def user_requested_self_switch(actor, updates):
    if isinstance(updates, list):
        if len(updates) != 1:
            return False
        updates = updates[0]
    if (not updates.get('set_coordinator') or updates.get('thread_id', actor) != actor
            or set(updates) - {'thread_id', 'set_coordinator'}):
        return False
    try:
        with panel_state.readonly(panel_state.home() / 'thread_history_1.sqlite') as db:
            turn = panel_state.latest_turn(db, actor)
            if not turn or turn['status'] != 'inProgress':
                return False
            row = db.execute("""SELECT item_json FROM thread_items WHERE thread_id=? AND turn_id=?
                AND item_type='userMessage' ORDER BY rollout_ordinal DESC LIMIT 1""",
                             (actor, turn['turn_id'])).fetchone()
        if row:
            item = json.loads(row['item_json'])
            elements = item.get('content', []) if isinstance(item, dict) else []
            message = '\n'.join(part['text'] for part in elements if isinstance(part, dict)
                                and part.get('type') == 'text' and isinstance(part.get('text'), str))
            return bool(SELF_SWITCH.fullmatch(message.strip()))
    except (sqlite3.Error, KeyError, TypeError, ValueError):
        pass
    return False


def response(data, label=None):
    return {'content': [{'type': 'text', 'text': label if label is not None else json.dumps(data, ensure_ascii=False)}],
            'structuredContent': data}


def project_response(context):
    return response({field: value for field, value in context.items() if field != 'view_key'})


def call(params):
    name = params.get('name')
    args = params.get('arguments', {})
    if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
        raise ProtocolError(-32602, '无效的工具调用。')
    validate_schema(TOOLS[name]['inputSchema'], args)
    meta = params.get('_meta', {})
    try:
        if not isinstance(meta, dict):
            raise ValueError('宿主提供的聊天身份无效。')
        actor = panel_state.uuid_text(meta['threadId']) if 'threadId' in meta else None
        key = args.get('view_key')
        if meta.get('hostId', 'local') != 'local':
            raise ValueError('项目空间仅支持本机 Codex 聊天。')
        local_identity = bool(actor and meta.get('hostId') == 'local')
        if actor and 'hostId' not in meta:
            # Some desktop calls omit hostId. Verify the host's threadId in the local chat store.
            try:
                local_identity = not panel_state.local_thread(actor)['archived']
            except ValueError:
                pass
        writes = not TOOLS[name]['annotations']['readOnlyHint'] and name not in ('open_thread', 'copy_organize_prompt')
        if writes and not local_identity:
            raise ValueError('需要宿主提供的本机聊天身份。')
        if name == 'enqueue_task':
            return response(native_queue.enqueue(actor, args['threadId'], args['prompt']))
        if name == 'project_dispatch':
            return response(project_store.prepare_dispatch(actor, **args))
        if name == 'project_get_context':
            return project_response(project_store.get_context(actor, key))
        if name in ('project_list_threads', 'project_read_thread'):
            if not actor:
                raise ValueError('需要宿主提供的本机聊天身份。')
            if name == 'project_list_threads':
                return response({'threads': project_store.list_threads(actor, **args)})
            return response(project_store.read_thread_digest(actor, **args))
        if name == 'project_manage_threads':
            if 'updates' in args and len(args) != 1:
                raise ValueError('请使用单条更新或 updates 批量更新。')
            updates = args.get('updates', args)
            if updates == {'set_coordinator': True}:
                updates = {'thread_id': actor, **updates}
            if isinstance(updates, dict) and not updates:
                raise ValueError('请提供要修改的线程字段。')
            context = project_store.manage_threads(
                actor, updates=updates, allow_switch=user_requested_self_switch(actor, updates))
            # The first prompt hook ran before this chat became the coordinator.
            items = updates if isinstance(updates, list) else [updates]
            if context["current_role"] == "coordinator" and any(item.get("set_coordinator") for item in items):
                context["workspace_url"] = project_store.workspace_url(context["project_id"])
            return project_response(context)
        if name == 'project_update_memory':
            return project_response(project_store.update_memory(actor, **args))
        if name in ('set_thread_status', 'panel_manage_thread'):
            update = {'thread_id': actor, **args} if args == {'set_coordinator': True} else args
            project_store.manage_threads(actor, updates=update, panel=name == 'panel_manage_thread')
            if name == 'set_thread_status':
                label = '已标为完成。' if args['status'] == 'completed' else '已重新打开，未启动任务。'
                return response({'thread_id': args['thread_id'], 'status': args['status']}, label)
            return response(project_store.snapshot(actor, include_usage=True), '已更新项目线程。')
        if name == 'request_organize':
            return response(project_store.request_organize(actor), '已记录整理请求。')
        if name == 'panel_update_memory':
            project_store.update_memory(actor, brief=args['brief'], decisions={'replace_all': args['decisions']},
                                        panel=True, expected_rev=args.get('expected_rev'))
            return response(project_store.snapshot(actor, include_usage=True), '已保存项目共享记忆。')
        if name == 'show_receipt' or 'receipt_turn' in args:
            if 'panel_link' in args:
                raise ValueError('请在协调者对话中打开派工回执。')
            if name == 'show_receipt' and not actor:
                raise ValueError('请在协调者对话中打开派工回执。')
            return response(panel_receipts.receipt(actor, key, args.get('receipt_turn')), '派工回执')
        if name == 'show_workspace':
            # A global entrypoint has its own host thread. Scope it only after the View receives the link.
            return response(project_store.snapshot(), '项目空间')
        panel_link = args.get('panel_link')
        read_actor = actor
        if (key or panel_link) and actor and panel_state.thread_record(actor) is None:
            # An extension host UUID is not a native chat identity. Require a separate read-only grant.
            read_actor = None
        data = project_store.snapshot(read_actor, key, panel_link=panel_link,
                                      include_usage=name in ('show_panel', 'open_panel_link', 'snapshot'))
        if not local_identity:
            data['can_edit'] = False
        if name == 'open_thread':
            data = open_registered(data, args['thread_id'])
            label = '已请求打开聊天。' if data['opened'] else '桌面端未能打开聊天。'
        elif name == 'copy_organize_prompt':
            if not data.get('paired'):
                raise ValueError('请先打开当前项目的面板。')
            data = copy_to_clipboard(ORGANIZE_PROMPT)
            label = '已复制整理指令。' if data['copied'] else '桌面端未能自动复制。'
        elif not data.get('paired'):
            label = '请在 Codex 项目聊天中打开项目空间，或使用项目只读配对码。'
        else:
            label = f"{data['project_name']} · 项目指挥台"
    except (ValueError, PermissionError, KeyError, sqlite3.Error) as exc:
        label = '无法读取本地项目空间。' if isinstance(exc, (KeyError, sqlite3.Error)) else str(exc)
        return {'isError': True, 'content': [{'type': 'text', 'text': label}]}
    return response(data, label)


def handle(method, params):
    if not isinstance(params, dict):
        raise ProtocolError(-32602, 'Invalid params')
    if method == 'initialize':
        version = params.get('protocolVersion')
        return {'protocolVersion': version if version in PROTOCOLS else PROTOCOLS[0],
                'serverInfo': {'name': 'director-panel', 'title': '项目指挥台', 'version': VERSION},
                'capabilities': {'tools': {}, 'resources': {}}}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': list(TOOLS.values())}
    if method == 'tools/call':
        return call(params)
    if method == 'resources/list':
        return {'resources': [{'uri': uri, 'name': name, 'mimeType': MIME} for uri, name in RESOURCES.items()]}
    if method == 'resources/templates/list':
        return {'resourceTemplates': []}
    if method == 'resources/read':
        uri = params.get('uri')
        if not isinstance(uri, str):
            raise ProtocolError(-32602, 'Invalid URI')
        return {'contents': [resource_content(uri)]}
    raise ProtocolError(-32601, 'Method not found')


def serve():
    for line in sys.stdin:
        request_id = None
        try:
            try:
                msg = json.loads(line)
            except ValueError:
                raise ProtocolError(-32700, 'Parse error') from None
            if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or not isinstance(msg.get('method'), str):
                raise ProtocolError(-32600, 'Invalid request')
            if 'id' not in msg:
                continue
            request_id = msg['id']
            reply = {'result': handle(msg['method'], msg.get('params', {}))}
        except ProtocolError as exc:
            reply = {'error': {'code': exc.code, 'message': str(exc)}}
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            reply = {'error': {'code': -32603, 'message': '无法读取本地面板数据。'}}
        print(json.dumps({'jsonrpc': '2.0', 'id': request_id, **reply}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    serve()
