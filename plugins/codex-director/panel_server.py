"""MCP Apps conversation panel for local Director chats."""
from collections import deque
from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import time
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
RECEIPT = 'ui://director-panel/receipt.html'
PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
RESOURCES = {ENTRY: '项目空间入口', PANEL: '项目指挥台', RECEIPT: '派工回执'}


VIEW_KEY = {'type': 'string', 'maxLength': 256, 'description': '当前项目的只读配对码'}
PANEL_SESSION = {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}
SESSION_SECRET = secrets.token_bytes(32)
HANDLED_OPERATIONS = deque(maxlen=128)
UUID_FIELD = {'type': 'string', 'format': 'uuid'}
BOOLEAN = {'type': 'boolean'}
STATUS = {'type': 'string', 'enum': ['completed', 'review']}
BRIEF = {'type': 'string', 'minLength': 0, 'maxLength': project_store.MAX_BRIEF_LEN}
REVISION = {'type': 'integer', 'minimum': 0}
TASK_ID = {'type': 'string', 'maxLength': 128}
STEP = {
    'task_id': TASK_ID, 'step_id': TASK_ID, 'version': {'type': 'integer', 'minimum': 1},
    'depends_on': {'type': 'array', 'items': TASK_ID, 'maxItems': 32},
    'condition': {'type': 'string', 'maxLength': 1000},
}
TARGET = {'type': 'string', 'maxLength': 240}
TOPIC = {'type': 'string', 'maxLength': 120}
PROMPT = {'type': 'string', 'maxLength': 50000}
LIMIT = {'type': 'integer', 'minimum': 1, 'maximum': 50}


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
        meta['openai/ui'] = {'preferredModelDisplayMode': 'fullscreen' if resource == PANEL else 'inline'}
    if name == 'show_panel':
        meta['openai/ui']['entrypoints'] = [{'type': 'thread'}]
    elif name == 'open_panel_link':
        meta['openai/ui']['entrypoints'] = [{'type': 'deepLink', 'patterns': [panel_state.PANEL_LINK]}]
    return {
        'name': name, 'title': title, 'description': description,
        'inputSchema': object_schema(fields, required),
        '_meta': meta,
        'annotations': {'readOnlyHint': not writes, 'destructiveHint': False, 'openWorldHint': False},
    }


TOOLS = {tool['name']: tool for tool in (
    descriptor('project_get_context', '读取项目空间', '默认取身份与项目摘要。decisions_after 按版本取决定，include_details 取完整资料。',
               {'view_key': VIEW_KEY, 'include_details': BOOLEAN, 'decisions_after': REVISION, 'limit': LIMIT}, model=True),
    descriptor('project_list_threads', '列出本项目线程', '按分工和近期任务查候选。首次整理时含归档和移出项，按游标续查。',
               {'include_excluded': BOOLEAN, 'include_archived': BOOLEAN, 'query': TARGET,
                'cursor': {'type': 'string', 'maxLength': 512}, 'limit': LIMIT}, model=True),
    descriptor('project_read_thread', '读取项目对话摘要', '只读同项目协作串的用户请求和最终答复，支持按简称、标题或 ID 指定。',
               {'thread_id': UUID_FIELD, 'target': {'type': 'string', 'maxLength': 240}, 'all_threads': BOOLEAN,
                'max_turns': {'type': 'integer', 'minimum': 1, 'maximum': 5}}, model=True),
    descriptor('project_dispatch', '统一派工入口',
               '已授权的独立任务。仅 send_direct 时原样直发一次。queued 已入队，其他结果先核对。接力沿用 task_id、step_id 和 version。',
               {**STEP, 'target': TARGET, 'topic': TOPIC, 'prompt': PROMPT, 'force_queue': BOOLEAN,
                'decision_ids': {'type': 'array', 'items': DECISION_ID, 'maxItems': project_store.MAX_DECISIONS},
                'retry': BOOLEAN},
               required=('target', 'topic', 'prompt'), model=True, writes=True),
    descriptor('project_task', '核对任务与接力',
               'plan 登记已委托步骤和依赖。status 查任务，cancel/revise 取消或改口，reconcile 核回执，deliveries 分页取交付，review 按条件及证据核定。',
               {**STEP, 'action': {'type': 'string', 'enum': [
                   'plan', 'status', 'cancel', 'resume', 'revise', 'reconcile', 'deliveries', 'review']},
                'target': TARGET, 'topic': TOPIC, 'scope': {'type': 'string', 'maxLength': 800}, 'attempt_id': TASK_ID,
                'event_id': REVISION, 'after': REVISION, 'limit': LIMIT,
                'accepted': BOOLEAN, 'evidence': {'type': 'string', 'maxLength': 2000}, 'needs_user': BOOLEAN},
               required=('action',), model=True, writes=True),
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
    descriptor('open_panel_link', '项目指挥台', '从当前项目对话的链接打开右栏。',
               {'url': {'type': 'string', 'enum': [panel_state.PANEL_LINK]}}, required=('url',), resource=PANEL),
    descriptor('snapshot', '读取项目空间', '刷新当前项目的统一右栏。',
               {'view_key': VIEW_KEY, 'receipt_turn': UUID_FIELD, 'include_usage': BOOLEAN,
                'panel_session': PANEL_SESSION}),
    descriptor('open_thread', '打开原生聊天', '按用户点击打开本项目的本地聊天。',
               {'view_key': VIEW_KEY, 'thread_id': UUID_FIELD, 'panel_session': PANEL_SESSION},
               required=('thread_id',), writes=True),
    descriptor('set_thread_status', '更改执行串状态', '协调者可标为已完成或重新打开这一回合。',
               {'thread_id': UUID_FIELD, 'expected_turn_id': UUID_FIELD, 'status': STATUS},
               required=('thread_id', 'expected_turn_id', 'status'), model=True, writes=True),
)}


class ProtocolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def resource_content(uri):
    if uri not in RESOURCES:
        raise ProtocolError(-32002, '没有这个面板资源。')
    inline = uri != PANEL
    modes = {ENTRY: ['inline', 'fullscreen'], RECEIPT: ['inline'], PANEL: ['fullscreen']}[uri]
    meta = {'ui': {'prefersBorder': False, 'csp': {'connectDomains': [], 'resourceDomains': []}},
            'openai/ui': {'availableDisplayModes': modes, 'preferredDisplayMode': modes[0]}}
    if inline:
        meta.update({'openai/widgetShowCodexWidgetInline': True, 'openai/widgetHideAttribution': True,
                     'openai/widgetHeightHint': 49, 'openai/widgetMinFrameHeight': 0})
    page = (ROOT / 'assets/threads.html').read_text(encoding='utf-8')
    view = {PANEL: 'panel', ENTRY: 'entry', RECEIPT: 'receipt'}[uri]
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
              if row['thread_id'] and not row.get('excluded') and row['status'] not in ('archived', 'preparing')}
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


def project_response(context, *, full=False):
    omit = {'view_key'} if full else {'view_key', 'threads', 'workers', 'decisions', 'collisions', 'audit'}
    return response({field: value for field, value in context.items() if field not in omit})


def panel_notice(status, message, **extra):
    # A failed launch tool prevents the desktop from rendering even the recovery UI.
    return response({'paired': False, 'panel_state': status, 'message': message,
                     'threads': [], 'can_edit': False, **extra}, message)


def desktop_events(now):
    """Only the current local desktop's in-flight app operations are relevant."""
    if sys.platform != 'darwin':
        return
    root = Path.home() / 'Library/Logs/com.openai.codex'
    dates = {datetime.fromtimestamp(now, zone).strftime('%Y/%m/%d') for zone in (None, timezone.utc)}
    for date in dates:
        for path in (root / date).glob('codex-desktop-*-t0-*.log'):
            if path.is_symlink() or not path.is_file() or path.stat().st_mtime < now - 4:
                continue
            with path.open('rb') as log:
                log.seek(max(0, log.seek(0, os.SEEK_END) - 131072))
                for line in log:
                    if b'operation="App tool call"' not in line or not line.endswith(b'\n'):
                        continue
                    match = re.match(rb'^(\S+) info \[electron-message-handler\] '
                                     rb'(Calling app tool|Dispatching app tool call|App tool call finished) ', line)
                    if not match:
                        continue
                    stamp = datetime.strptime(match[1].decode(), '%Y-%m-%dT%H:%M:%S.%fZ')
                    if 0 <= now - stamp.replace(tzinfo=timezone.utc).timestamp() <= 4:
                        fields = dict(re.findall(r' (\w+)=([^ ]+)', line.decode(errors='replace').rstrip()))
                        yield match[2].decode(), fields


def forwarded_panel(thread, name):
    """Match a unique live widget request, never a last-used project or a client ID."""
    if name not in ('snapshot', 'open_thread'):
        return None
    for delay in (0, .05, .15, .3):
        if delay:
            time.sleep(delay)  # Desktop log writes can lag the stdio call.
        active = {}
        dispatched = set()
        for event, fields in desktop_events(time.time()):
            op = fields.get('operationId')
            if not op:
                continue
            if event == 'Calling app tool':
                if (fields.get('server') == 'director-panel' and fields.get('tool') == name
                        and fields.get('hostId') == 'local' and fields.get('threadId') == 'undefined'):
                    active[op] = fields
            elif event == 'Dispatching app tool call' and fields.get('threadId') == thread:
                dispatched.add(op)
            elif event == 'App tool call finished':
                active.pop(op, None)
        matches = active.keys() & dispatched
        if len(matches) == 1:
            op = matches.pop()
            if op in HANDLED_OPERATIONS:
                continue
            call = active[op]
            actor = panel_state.uuid_text(call.get('conversationId'))
            app = panel_state.uuid_text(call.get('mcpAppId'))
            HANDLED_OPERATIONS.append(panel_state.uuid_text(op))
            # Require the same host widget on a second call and on every refresh.
            binding = f'{thread}/{app}/{actor}'.encode()
            return actor, hmac.digest(SESSION_SECRET, binding, 'sha256').hex()
    return None


def panel_identity(meta, name, actor, args):
    missing = panel_notice('identity_missing', '未能核实原聊天。请在项目聊天中重试，或从右侧标签菜单打开「项目指挥台」。')
    if not actor:
        missing['structuredContent']['manual_access'] = True
        return None, None if args.get('view_key') else missing
    try:
        native = panel_state.local_thread(actor)
    except ValueError:
        relay = forwarded_panel(actor, name)
        if not relay:
            return None, missing
        actor, session = relay
        if meta.get('conversationId', actor) != actor:
            return None, missing
        native = panel_state.local_thread(actor)
        if native['archived']:
            return None, missing
        if name == 'snapshot' and not args.get('panel_session'):
            return None, panel_notice('verify', '正在核实原聊天…', panel_session=session)
        if not hmac.compare_digest(session, args.get('panel_session', '')):
            return None, missing
    if native['archived'] or meta.get('conversationId', actor) != actor:
        return None, missing
    return actor, None


def project_task(actor, action, **args):
    # No client-supplied actor, authorization round, receipt or delivery channel.
    routes = {
        'plan': (project_store.plan_step, {'task_id', 'step_id', 'target', 'topic', 'scope'},
                 {'version', 'depends_on', 'condition'}),
        'status': (project_store.task_status, {'task_id'}, set()),
        'reconcile': (project_store.reconcile_dispatch, set(), {'task_id', 'attempt_id'}),
        'deliveries': (project_store.delivery_page, set(), {'after', 'limit'}),
        'review': (project_store.review_delivery, {'event_id', 'version', 'accepted', 'evidence'}, {'needs_user'}),
        'cancel': (project_store.change_task, {'task_id', 'version'}, set()),
        'resume': (project_store.change_task, {'task_id', 'version'}, set()),
        'revise': (project_store.change_task, {'task_id', 'version'}, set()),
    }
    method, required, optional = routes[action]
    if not required <= args.keys() <= required | optional:
        raise ValueError(f'{action} 参数不匹配，需要 ' + '、'.join(sorted(required)))
    if action in ('cancel', 'resume', 'revise'):
        args['action'] = action
    if action == 'plan':
        args.setdefault('condition', '核实本轮已按委托范围交付，需用户决定、受阻或仅回复进度时不通过。')
    result = method(actor, **args)
    if action == 'deliveries':
        panel_receipts.offer_reports(actor, result['events'])
    if action == 'review':
        panel_receipts.offer_reports(actor, [result])
        fields = ('task_id', 'version', 'step_id', 'target', 'topic', 'scope')
        result['ready'] = [{k: s[k] for k in fields}
                           for s in project_store.task_status(actor, task_id=result['task_id'])['steps']
                           if s['status'] == 'ready' and not s['cancelled'] and s['actor'] == actor]
    return result


def call(params):
    name = params.get('name')
    args = params.get('arguments', {})
    if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
        raise ProtocolError(-32602, '无效的工具调用。')
    validate_schema(TOOLS[name]['inputSchema'], args)
    meta = params.get('_meta', {})
    model_call = 'model' in TOOLS[name]['_meta']['ui']['visibility']
    panel = not model_call and 'receipt_turn' not in args
    try:
        if not isinstance(meta, dict):
            raise ValueError('宿主提供的聊天身份无效。')
        actor = panel_state.uuid_text(meta['threadId']) if 'threadId' in meta else None
        if actor and meta.get('thread_id', actor) != actor:
            raise ValueError('宿主提供的聊天身份不一致。请重新打开项目聊天。')
        key = args.get('view_key')
        if meta.get('hostId', 'local') != 'local':
            raise ValueError('项目空间仅支持本机 Codex 聊天。')
        if panel:
            actor, notice = panel_identity(meta, name, actor, args)
            if notice:
                if name == 'open_thread':
                    raise ValueError('请重新打开原项目面板后再跳转。')
                return notice
        local_identity = bool(actor and meta.get('hostId') == 'local')
        if not panel and actor and 'hostId' not in meta:
            # Some desktop calls omit hostId. Verify the host's threadId in the local chat store.
            try:
                local_identity = not panel_state.local_thread(actor)['archived']
            except ValueError:
                pass
        if not panel and (actor or model_call) and not local_identity:
            raise ValueError('需要宿主提供的本机聊天身份。')
        if name == 'enqueue_task':
            return response(native_queue.enqueue(actor, args['threadId'], args['prompt']))
        if name == 'project_dispatch':
            return response(project_store.prepare_dispatch(actor, **args))
        if name == 'project_task':
            return response(project_task(actor, **args))
        if name == 'project_get_context':
            if key or args.get('include_details'):
                if 'decisions_after' in args:
                    raise ValueError('请单独查询决定变化。')
                if (project_store.resolve_hook_context(actor) or {}).get('excluded'):
                    raise ValueError('当前聊天已移出协作。')
                return project_response(project_store.get_context(actor, key), full=True)
            if 'decisions_after' in args:
                return response(project_store.decision_page(actor, after=args['decisions_after'], limit=args.get('limit', 10)))
            return project_response(project_store.project_summary(actor))
        if name == 'project_list_threads':
            options = {'include_archived': False, 'include_excluded': False, **args}
            return response(project_store.candidate_page(actor, **options))
        if name == 'project_read_thread':
            return response(project_store.read_thread_digest(actor, **args))
        if name == 'project_manage_threads':
            if 'updates' in args and len(args) != 1:
                raise ValueError('请使用单条更新或 updates 批量更新。')
            updates = args.get('updates', args)
            if updates == {'set_coordinator': True}:
                updates = {'thread_id': actor, **updates}
            if isinstance(updates, dict) and not updates:
                raise ValueError('请提供要修改的线程字段。')
            return project_response(project_store.manage_threads(
                actor, updates=updates, allow_switch=user_requested_self_switch(actor, updates)))
        if name == 'project_update_memory':
            return project_response(project_store.update_memory(actor, **args))
        if name == 'set_thread_status':
            project_store.manage_threads(actor, updates=args)
            label = '已标为完成。' if args['status'] == 'completed' else '已重新打开，未启动任务。'
            return response({'thread_id': args['thread_id'], 'status': args['status']}, label)
        if name == 'show_receipt' or 'receipt_turn' in args:
            receipt = panel_receipts.receipt(actor, key, args.get('receipt_turn'))
            receipt.pop('view_key', None)
            return response(receipt, '派工回执')
        data = project_store.snapshot(actor, key, include_usage=args.get('include_usage', False))
        data['can_edit'] = False
        for field in ('view_key', 'brief', 'decisions', 'audit', 'collisions'):
            data.pop(field, None)
        if actor and data.get('paired') and not any(
                row['thread_id'] == actor and not row['excluded'] for row in data['threads']):
            raise ValueError('当前聊天已移出协作或归属已变化，请在项目协调者聊天中打开。')
        if name == 'open_thread':
            data = open_registered(data, args['thread_id'])
            label = '已请求打开聊天。' if data['opened'] else '桌面端未能打开聊天。'
        elif not data.get('paired'):
            return panel_notice('unpaired', '当前聊天尚未关联本机项目。请从所属项目的聊天中打开，或在 Codex 中将聊天移入项目后重试。')
        else:
            label = f"{data['project_name']} · 项目指挥台"
    except (ValueError, OSError, KeyError, sqlite3.Error) as exc:
        if panel and name != 'open_thread' and isinstance(meta, dict) and meta.get('hostId', 'local') == 'local':
            if isinstance(exc, (KeyError, sqlite3.Error, OSError)):
                return panel_notice('load_error', '读取本机聊天索引或项目数据库失败，请稍后重试。')
            return panel_notice('identity_missing', str(exc))
        label = '无法读取本地项目空间。' if isinstance(exc, (KeyError, sqlite3.Error, OSError)) else str(exc)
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
