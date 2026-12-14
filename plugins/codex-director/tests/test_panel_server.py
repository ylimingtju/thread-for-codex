"""Run with Python from the plugin directory: python -B tests/test_panel_server.py."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import panel_server as server
import worker_reply


HOST_OMITTED = object()


def invoke(name, actor=None, host='local', **args):
    meta = {} if host is HOST_OMITTED else {'hostId': host}
    if actor is not None:
        meta['threadId'] = actor
    return server.handle('tools/call', {'name': name, 'arguments': args, '_meta': meta})


def check_tools():
    model = {'project_get_context', 'project_list_threads', 'project_read_thread',
             'project_dispatch', 'project_task', 'set_thread_status', 'project_manage_threads', 'project_update_memory', 'enqueue_task', 'show_receipt'}
    app = {'show_entry', 'show_panel', 'open_panel_link', 'snapshot', 'open_thread'}
    assert set(server.TOOLS) == model | app
    for tool in server.TOOLS.values():
        visibility = tool['_meta']['ui']['visibility']
        assert ('model' in visibility) == (tool['name'] in model)
        assert ('app' in visibility) == (tool['name'] in app | {'show_receipt'})
        assert tool['inputSchema']['additionalProperties'] is False

    panel = server.resource_content(server.PANEL)
    assert panel['mimeType'] == server.MIME and '__DIRECTOR_' not in panel['text']
    for label in ('receipt-card', '等你回复', '进行中', '已完成', 'Token 用量',
                  'include_usage', 'display_status', 'usage-retry', 'open_thread'):
        assert label in panel['text'], label
    for removed in ('request_organize', 'panel_update_memory', 'panel_manage_thread',
                    'set_thread_status', 'copy_organize_prompt', 'ui/message'):
        assert removed not in panel['text']
    assert server.TOOLS['open_panel_link']['_meta']['ui']['resourceUri'] == server.PANEL
    assert server.TOOLS['show_panel']['_meta']['openai/ui']['entrypoints'] == [{'type': 'thread'}]
    link = server.panel_state.PANEL_LINK
    meta = server.TOOLS['open_panel_link']['_meta']
    assert meta['ui'] == {'resourceUri': server.PANEL, 'visibility': ['app']}
    assert meta['openai/ui']['entrypoints'] == [{'type': 'deepLink', 'patterns': [link]}]


def fixture(directory, actors):
    with closing(sqlite3.connect(Path(directory) / 'state_5.sqlite')) as db, db:
        db.execute('''CREATE TABLE threads(id PRIMARY KEY, thread_source, source, archived,
                      archived_at, name, project_id)''')
        db.executemany("INSERT INTO threads VALUES(?, 'user', 'vscode', 0, NULL, ?, ?)", actors)
    with closing(sqlite3.connect(Path(directory) / 'thread_history_1.sqlite')) as db, db:
        db.execute('''CREATE TABLE thread_turns(thread_id, turn_id, status, started_at,
                      completed_at, rollout_ordinal, final_agent_item_id)''')
        db.execute('''CREATE TABLE thread_items(thread_id, turn_id, item_id, item_type, item_json,
                      rollout_ordinal, created_at_ms, started_at_ms, completed_at_ms)''')


def check_permissions(directory):
    director, worker, other, turn = [str(uuid4()) for _ in range(4)]
    fixture(directory, [(director, '协调串', 'project-main'), (worker, '核对模型', 'project-main'),
                        (other, '其他项目', 'project-other')])
    assert invoke('project_get_context', director)['structuredContent']['coordinator_id'] is None
    assert invoke('project_manage_threads', director, thread_id=worker, set_coordinator=True)['isError']
    assert invoke('project_manage_threads', director, set_coordinator=True, alias='混入修改')['isError']
    assert invoke('project_manage_threads', director, set_coordinator=True)['structuredContent']['coordinator_id'] == director
    context = invoke('project_get_context', director)['structuredContent']
    assert 'view_key' not in context
    key = server.project_store.snapshot(director)['view_key']
    assert 'threads' not in context and 'decisions' not in context
    assert not context['direct_report'] and context['handoff_mode'] == 'next_prompt'
    assert invoke('show_panel', worker, host='remote')['isError']
    assert invoke('project_manage_threads', thread_id=worker, alias='缺身份')['isError']
    assert invoke('snapshot', host='remote', view_key=key)['isError']
    assert invoke('show_panel')['structuredContent']['paired'] is False
    with patch.object(server.project_store, 'usage_for_threads', side_effect=OSError) as usage:
        for name, fields in [('show_panel', {}), ('open_panel_link', {'url':server.panel_state.PANEL_LINK}),
                             ('snapshot', {'view_key':key})]:
            base = invoke(name, director, **fields)['structuredContent']
            assert base['paired'] and not base['can_edit']
            assert 'view_key' not in base
            assert 'usage' not in base and 'decisions' not in base and 'brief' not in base
        usage.assert_not_called()
        optional = invoke('snapshot', director, include_usage=True)['structuredContent']
        assert optional.get('usage_error') and optional['paired']
    assert 'usage' in invoke('snapshot', director, include_usage=True)['structuredContent']
    paired = invoke('snapshot', view_key=key)['structuredContent']
    assert paired['project_id'] == context['project_id'] and paired['can_edit'] is False
    assert invoke('open_panel_link', worker, url=server.panel_state.PANEL_LINK)['structuredContent']['coordinator_id'] == director
    unpaired = invoke('open_panel_link', url=server.panel_state.PANEL_LINK)['structuredContent']
    assert not unpaired['paired'] and not unpaired['threads'] and 'view_key' not in unpaired
    assert invoke('snapshot', worker)['structuredContent']['can_edit'] is False
    without_host = invoke('snapshot', worker, host=HOST_OMITTED)['structuredContent']
    assert without_host['project_id'] == context['project_id'] and without_host['can_edit'] is False
    assert invoke('project_manage_threads', director, host=HOST_OMITTED, thread_id=worker,
                  role_note='核对模型')['structuredContent']['coordinator_id'] == director
    assert invoke('project_update_memory', director, host=HOST_OMITTED,
                  brief='')['structuredContent']['coordinator_id'] == director
    assert invoke('project_manage_threads', other, host=HOST_OMITTED, thread_id=worker,
                  role_note='跨项目')['isError']
    assert invoke('project_update_memory', turn, host=HOST_OMITTED, brief='未知身份')['isError']
    assert invoke('project_read_thread', worker, thread_id=other)['isError']
    assert invoke('project_read_thread', director, target='核对模型')['structuredContent']['threads'][0]['thread_id'] == worker
    assert invoke('project_dispatch', worker, target='协调串', topic='越权', prompt='测试')['isError']
    assert invoke('project_dispatch', director, target='核对模型', topic='测试派工', prompt='请核对')['isError']
    assert invoke('project_task', worker, action='deliveries')['isError']
    assert invoke('project_task', director, action='cancel')['isError']
    assert invoke('project_task', director, action='status', task_id='a', version=1)['isError']
    assert invoke('project_list_threads', director, query='核对模型')['structuredContent']['threads'][0]['thread_id'] == worker
    assert invoke('project_manage_threads', director, thread_id=other, alias='跨项目')['isError']
    assert invoke('project_manage_threads', worker, thread_id=worker, role_note='擅自修改')['isError']
    assert invoke('project_manage_threads', worker, thread_id=worker, set_coordinator=True)['isError']
    assert invoke('project_update_memory', worker, brief='越权')['isError']
    assert invoke('project_manage_threads', worker, host='ssh-test', thread_id=worker, alias='非本机')['isError']
    assert invoke('project_manage_threads', worker, host=None, thread_id=worker, alias='身份不全')['isError']
    assert invoke('project_update_memory', other, brief='', decisions={'upsert':[
        {'content':'错误来源', 'source_thread_id':worker}]})['isError']
    edited = invoke('project_manage_threads', director, host=HOST_OMITTED, thread_id=worker,
                    alias='模型', role_note='核对约束')['structuredContent']
    assert edited['rev'] > context['rev']
    invoke('project_update_memory', director, brief='项目目标', decisions={'upsert':[
        {'content':'固定基准', 'source_thread_id':worker}]})
    changed = invoke('project_get_context', director, decisions_after=edited['rev'])['structuredContent']
    assert len(changed['decisions']) == 1
    memory = invoke('project_get_context', director, include_details=True)['structuredContent']
    assert memory['brief'] == '项目目标' and 'view_key' not in memory

    with closing(sqlite3.connect(Path(directory) / 'thread_history_1.sqlite')) as history, history:
        history.execute("INSERT INTO thread_turns VALUES(?,?,'inProgress',1,NULL,1,NULL)", (worker, turn))
        request = json.dumps({'content': [{'type': 'text', 'text': '将此线程作为本项目的总讨论。'}]})
        history.execute("INSERT INTO thread_items VALUES(?,?,'tool','functionCallOutput',?,1,1,1,1)",
                        (worker, turn, request))
    assert invoke('project_manage_threads', worker, set_coordinator=True)['isError']
    with closing(sqlite3.connect(Path(directory) / 'thread_history_1.sqlite')) as history, history:
        history.execute("INSERT INTO thread_items VALUES(?,?,'user','userMessage',?,2,2,2,2)", (worker, turn, request))
    assert invoke('project_manage_threads', worker, set_coordinator=True, role_note='混入修改')['isError']
    changed = invoke('project_manage_threads', worker, set_coordinator=True)['structuredContent']
    assert changed['coordinator_id'] == worker

    invoke('project_manage_threads', worker, thread_id=director, excluded=True)
    assert invoke('project_read_thread', worker, thread_id=director)['isError']
    assert invoke('open_thread', worker, thread_id=director)['isError']
    assert invoke('project_get_context', director, include_details=True)['isError']
    assert invoke('project_manage_threads', director, thread_id=director, excluded=False)['isError']
    assert not invoke('project_manage_threads', worker, thread_id=director, excluded=False).get('isError')
    with patch.object(server.sys, 'platform', 'darwin'), patch.object(subprocess, 'run') as launch:
        opened = invoke('open_thread', worker, thread_id=director)['structuredContent']
        assert opened['opened'] and opened['url'] == 'codex://threads/' + director
        assert invoke('open_thread', worker, thread_id=other)['isError']
        launch.assert_called_once()
        assert launch.call_args.args[0] == ['/usr/bin/open', '-b', 'com.openai.codex', opened['url']]
    with patch.object(server.sys, 'platform', 'win32'), patch.object(server.os, 'startfile', create=True) as launch:
        opened = invoke('open_thread', worker, thread_id=director)['structuredContent']
        launch.assert_called_once_with(opened['url'])
        launch.side_effect = OSError()
        assert not invoke('open_thread', worker, thread_id=director)['structuredContent']['opened']
    with closing(sqlite3.connect(Path(directory) / 'state_5.sqlite')) as db, db:
        db.execute("UPDATE threads SET archived=1 WHERE id=?", (director,))
    assert invoke('open_thread', worker, thread_id=director)['isError']


def check_forwarding(directory):
    owner, outside, relay, app, free = [str(uuid4()) for _ in range(5)]
    fixture(directory, [(owner,'协调者',None), (outside,'其他项目','project-b'), (free,'未关联',None)])
    local = {'projectId':'project-a','projectKind':'local'}
    root = Path(directory)
    (root / '.codex-global-state.json').write_text(json.dumps({'thread-project-assignments':{free:local}}))
    settings = root / '.codex-global-state.sqlite'
    with closing(sqlite3.connect(settings)) as db, db:
        db.execute('CREATE TABLE settings(scope,key,value,PRIMARY KEY(scope,key)) WITHOUT ROWID')
        db.execute("INSERT INTO settings VALUES('global','thread-project-membership-host-ids',?)",
                   (json.dumps({owner:'local'}),))
    assert invoke('show_panel', owner)['structuredContent']['panel_state']=='unpaired'
    assert invoke('project_manage_threads', owner, set_coordinator=True)['isError']
    with closing(sqlite3.connect(settings)) as db, db:
        db.execute("INSERT INTO settings VALUES('global','thread-project-assignments',?)",
                   (json.dumps({owner:local}),))
    registered = invoke('project_manage_threads', owner, set_coordinator=True)['structuredContent']
    assert registered['coordinator_id']==owner and registered['project_id']=='project-a'
    assert invoke('project_get_context',owner)['structuredContent']['current_role']=='coordinator'
    assert invoke('show_panel', free)['structuredContent']['panel_state'] == 'unpaired'
    with patch.object(server.project_store, 'snapshot', side_effect=sqlite3.OperationalError):
        assert invoke('show_panel', owner)['structuredContent']['panel_state'] == 'load_error'
    log = Path(directory) / 'Library/Logs/com.openai.codex' / datetime.now(timezone.utc).strftime('%Y/%m/%d')
    log.mkdir(parents=True)
    path = log / 'codex-desktop-fixture-t0-i1.log'

    def event(actor=owner, widget=app, finished=False, dest=relay):
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
        prefix = stamp + ' info [electron-message-handler] '
        operation = f'operation="App tool call" operationId={uuid4()}'
        return (f'{prefix}Calling app tool conversationId={actor} hostId=local mcpAppId={widget} '
                f'{operation} server=director-panel threadId=undefined tool=snapshot\n'
                f'{prefix}Dispatching app tool call attempt=0 {operation} threadId={dest}\n'
                + (f'{prefix}App tool call finished {operation}\n' if finished else ''))

    def refresh(text, **args):
        path.write_text(text, encoding='utf-8')
        return invoke('snapshot', relay, host=HOST_OMITTED, **args)['structuredContent']

    with patch.object(Path,'home',return_value=Path(directory)), patch.object(server.sys,'platform','darwin'), \
            patch.object(server.time,'sleep'):
        for name, fields in [('show_panel', {}), ('open_panel_link', {'url':server.panel_state.PANEL_LINK})]:
            direct = invoke(name, owner, host=HOST_OMITTED, **fields)['structuredContent']
            assert direct['coordinator_id']==owner and not direct['can_edit']
            assert {t['thread_id'] for t in direct['threads']}=={owner}
            seed = invoke(name, relay, host=HOST_OMITTED, **fields)
            assert not seed.get('isError') and seed['structuredContent']['panel_state']=='identity_missing'
            first = event()
            challenge = refresh(first)
            assert not challenge['threads'] and challenge['panel_state']=='verify'
            session = challenge['panel_session']
            assert not refresh(first, panel_session=session)['paired']
            board = refresh(event(outside,finished=True)+event(),panel_session=session)
            assert board['paired'] and board['coordinator_id']==owner and not board['can_edit']
            assert 'view_key' not in board and 'panel_session' not in board
            assert refresh(event(),panel_session=session,include_usage=True)['project_id']=='project-a'
            for text in (event(finished=True),event()+event(outside),event(outside),
                         event(widget=str(uuid4())),event(dest=str(uuid4()))):
                blocked = refresh(text,panel_session=session)
                assert not blocked['paired'] and not blocked['threads'] and 'view_key' not in blocked
        meta = {'threadId':relay,'conversationId':owner}
        assert server.call({'name':'project_update_memory','arguments':{'brief':'越权'},'_meta':meta})['isError']
        assert not server.call({'name':'snapshot','_meta':meta})['structuredContent']['paired']
        with closing(sqlite3.connect(settings)) as db, db:
            db.execute("INSERT INTO settings VALUES('global','projectless-thread-ids',?)",(json.dumps([owner]),))
        assert not refresh(event(),panel_session=session)['paired']
        assert invoke('project_update_memory',owner,brief='归属已撤销')['isError']
        with closing(sqlite3.connect(settings)) as db, db:
            db.execute("UPDATE settings SET value='broken' WHERE key='thread-project-assignments'")
        assert invoke('snapshot', free)['structuredContent']['panel_state']=='load_error'


def check_handoff(directory):
    owner, panel, docs, other = [str(uuid4()) for _ in range(4)]
    fixture(directory, [(owner, '协调者', 'main'), (panel, '面板', 'main'),
                        (docs, '文档', 'main'), (other, '统计', 'main')])
    history = Path(directory) / 'thread_history_1.sqlite'

    def turn(actor, number, answer='', request=None):
        tid = str(uuid4())
        with closing(sqlite3.connect(history)) as db, db:
            db.execute("INSERT INTO thread_turns VALUES(?,?,?,?,?,?,?)",
                       (actor, tid, 'completed' if answer else 'inProgress', number,
                        number+1 if answer else None, number, 'f' if answer else None))
            kind = 'functionCallOutput' if request else 'userMessage'
            msg = request or {'content':[{'type':'text','text':'按委托处理'}]}
            db.execute("INSERT INTO thread_items VALUES(?,?,'u',?,?,1,?,NULL,NULL)",
                       (actor, tid, kind, json.dumps(msg), number*1000))
            if answer:
                db.execute("INSERT INTO thread_items VALUES(?,?,'f','agentMessage',?,2,?,NULL,NULL)",
                           (actor, tid, json.dumps({'phase':'final_answer','text':answer}), number*1000+1))
        return tid

    def task(action, **args):
        return invoke('project_task', owner, action=action, **args)['structuredContent']

    def dispatch(**args):
        return invoke('project_dispatch', owner, **args)['structuredContent']

    turn(owner, 1)
    invoke('project_manage_threads', owner, set_coordinator=True)
    # No endpoint or queue-depth index. Neither a direct send nor a positive queue receipt is safe.
    failed = dispatch(target=docs, topic='核对', prompt='核对')
    assert failed['action'] == 'pending' and 'queuedSubmissionId' not in failed
    with closing(sqlite3.connect(Path(directory) / 'queue_1.sqlite')) as db, db:
        db.execute('CREATE TABLE queued_items(thread_id,id)')
    turn(panel, 2, '上一轮答复')
    turn(docs, 2)
    turn(other, 2, '已完成')
    fix = dict(task_id='release', version=1, step_id='fix', target=panel, topic='修复')
    write = dict(task_id='release', version=1, step_id='docs', target=docs, topic='更新说明')
    task('plan', **fix, scope='修复面板', condition='测试通过')
    task('plan', **write, scope='只更新说明', depends_on=['fix'])
    assert dispatch(**write, prompt='只更新说明')['action'] == 'pending'
    direct = dispatch(**fix, prompt='修复面板')
    assert direct['action'] == 'send_direct'
    assert dispatch(**fix, prompt='修复面板')['action'] == 'duplicate'
    assert task('reconcile', attempt_id=direct['attempt_id'])['attempts'][0]['outcome'] == 'prepared'
    independent = dispatch(target=other, topic='独立任务', prompt='仅统计')
    assert independent['action'] == 'send_direct'
    task('cancel', task_id=independent['task_id'], version=1)
    envelope = (f"<codex_delegation>\n  <source_thread_id>{owner}</source_thread_id>\n"
                f"  <input>{direct['formatted_prompt']}</input>\n</codex_delegation>")
    reply = '面板已修复，三项测试通过。'
    tid = turn(panel, 4, reply, {'namespace':'codex_app','name':'send_message_to_thread','output':envelope})
    stop = dict(session_id=panel, hook_event_name='Stop', turn_id=tid, stop_hook_active=False,
                last_assistant_message=reply+f'\n\n[← 返回协调者](codex://threads/{owner})')
    assert worker_reply.hook_result(stop) is None
    assert worker_reply.hook_result(stop) is None
    follow = turn(owner, 6)
    prompt = dict(session_id=owner, hook_event_name='UserPromptSubmit', turn_id=follow, prompt='另外一件事')
    hint = worker_reply.hook_result(prompt)['hookSpecificOutput']['additionalContext']
    assert reply in hint and '测试通过' in hint and '待接力，' not in hint
    assert failed['task_id'] in hint and 'retry=true' in hint
    assert independent['attempt_id'] not in hint
    task('cancel', task_id=failed['task_id'], version=1)
    page = task('deliveries')
    assert len(page['events']) == 1 and not page['ready']
    event = page['events'][0]
    assert event['verdict'] == 'check'
    reviewed = task('review', event_id=event['event_id'], version=1, accepted=True, evidence='面板串本轮三项通过')
    assert [step['step_id'] for step in reviewed['ready']] == ['docs']

    def timeout_then_lookup(authorized, target, key, text):
        if text is not None:
            authorized()
            raise TimeoutError()
        return {'id':'queue-item', 'clientUserMessageId':key}

    with patch.object(server.native_queue, 'submit', side_effect=timeout_then_lookup) as submit:
        queued = dispatch(**write, prompt='只更新说明')
        assert queued['action'] == 'queued' and queued['queuedSubmissionId'] == 'queue-item'
        assert dispatch(**write, prompt='只更新说明')['action'] == 'duplicate'
        assert submit.call_count == 2 and submit.call_args.args[-1] is None
    assert len(task('deliveries')['events']) == 1
    with closing(sqlite3.connect(history)) as db, db:
        db.execute("UPDATE thread_turns SET status='completed',completed_at=7,final_agent_item_id='f' WHERE turn_id=?",
                   (follow,))
        answer = {'phase':'final_answer','text':reply + f' [面板](codex://threads/{panel})'}
        db.execute("INSERT INTO thread_items VALUES(?,?,'f','agentMessage',?,2,7000,NULL,NULL)",
                   (owner,follow,json.dumps(answer)))
    next_turn = turn(owner, 8)
    hint = worker_reply.hook_result(dict(prompt, turn_id=next_turn))['hookSpecificOutput']['additionalContext']
    assert reply not in hint and failed['task_id'] not in hint and not task('deliveries')['events']
    changed = task('revise', task_id='release', version=1)
    assert changed['version'] == 2 and changed['native_submissions_unchanged']
    assert invoke('project_dispatch', owner, **write, prompt='只更新说明')['isError']
    task('cancel', task_id='release', version=2)
    assert task('status', task_id='release')['cancelled']


if __name__ == '__main__':
    check_tools()
    with TemporaryDirectory() as directory, patch.dict(os.environ, CODEX_HOME=directory):
        check_permissions(directory)
    with TemporaryDirectory() as directory, patch.dict(os.environ, CODEX_HOME=directory):
        check_forwarding(directory)
    with TemporaryDirectory() as directory, patch.dict(os.environ, CODEX_HOME=directory):
        check_handoff(directory)
