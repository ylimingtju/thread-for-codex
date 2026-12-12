import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'plugins' / 'codex-director'))
import panel_state
import project_store
import worker_reply


class WorkerReply(unittest.TestCase):
    def test_minimal_roles_and_pending_delivery(self):
        from test_panel_state import create_indexes
        owner, worker = str(uuid4()), str(uuid4())
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, CODEX_HOME=directory):
            create_indexes(directory, [(owner,"user","总讨论"),(worker,"user","算法串")])
            with panel_state.write_registry() as db:
                db.execute("INSERT INTO directors VALUES(?,'总讨论','d')",(owner,))
                db.execute("INSERT INTO workers VALUES(?,?,NULL,'w','算法串','ready','',0,NULL)",(owner,worker))
            panel_state.set_worker_role(owner,thread_id=worker,role="核对算法")
            def context(actor, event, **extra):
                result=worker_reply.hook_result({"session_id":actor,"hook_event_name":event,**extra})
                return result["hookSpecificOutput"]["additionalContext"]
            director = context(owner, "UserPromptSubmit")
            self.assertIn("project_dispatch", director)
            self.assertIn("本轮用户明确指定亲办", director)
            self.assertIn("独立并行", director)
            self.assertIn("明确要求等才等", director)
            self.assertIn("project_list_threads", director)
            self.assertNotIn(worker, director)
            for source in ("resume", "compact"):
                resumed = context(owner, "SessionStart", source=source)
                self.assertIn("不沿用先前亲办授权", resumed)
                self.assertNotIn(worker, resumed)
                self.assertIn("执行串", context(worker, "SessionStart", source=source))
            self.assertIn("核对算法", context(worker, "UserPromptSubmit"))
            project_store.update_memory(owner, brief="按新方案核对")
            self.assertNotIn("按新方案核对", context(worker, "SessionStart", source="resume"))
            self.assertIn("按新方案核对", context(worker, "UserPromptSubmit"))
            self.assertNotIn("按新方案核对", context(worker, "UserPromptSubmit", prompt=f"【Director 派工】核对\n\n派工编号 {uuid4()}"))
            self.assertNotIn("【本地面板确认】", context(owner, "UserPromptSubmit",
                                                    prompt="An MCP app initiated this message"))
            # Coordinator delta brief & worker collision hint in UserPromptSubmit
            import json, sqlite3, time
            from contextlib import closing
            worker2 = str(uuid4())
            with closing(sqlite3.connect(Path(directory) / "state_5.sqlite")) as db, db:
                db.execute("INSERT INTO threads VALUES(?, 'user', 'vscode', 0, NULL, ?)", (worker2, "并发串"))
            t1, t2 = str(uuid4()), str(uuid4())
            with project_store.write_store() as db:
                db.execute("INSERT INTO project_threads(project_id,thread_id,alias,role_note,excluded,status,summary,turn_id,updated) VALUES(?,?,?,?,0,'review','',?,1)",
                           (project_store.resolve_project_for_thread(owner)[0], worker2, "并发串", "修改同一文件", t2))
                db.execute("UPDATE project_threads SET status='review', turn_id=? WHERE thread_id=?", (t1, worker))
            now_ms = int(time.time() * 1000)
            with closing(sqlite3.connect(Path(directory) / "thread_history_1.sqlite")) as db, db:
                for uid, tid, ans in ((worker, t1, "算法串已交卷"), (worker2, t2, "并发串已交卷")):
                    fid = str(uuid4())
                    db.execute("INSERT INTO thread_turns VALUES(?,?,'completed',10,20,1,?)", (uid, tid, fid))
                    db.execute("INSERT INTO thread_items VALUES(?,?,'u','userMessage',?,1,?,NULL,NULL)",
                               (uid, tid, json.dumps({"content": [{"type": "text", "text": "任务"}]}), now_ms))
                    db.execute("INSERT INTO thread_items VALUES(?,?,?,'agentMessage',?,2,?,NULL,NULL)",
                               (uid, tid, fid, json.dumps({"phase": "final_answer", "text": ans}), now_ms))
                    db.execute("INSERT INTO thread_items VALUES(?,?,'f','fileChange',?,3,?,NULL,NULL)",
                               (uid, tid, json.dumps({"changes": [{"path": "/repo/app.py"}]}), now_ms))
            coord_ctx = context(owner, "UserPromptSubmit")
            self.assertIn("【新交卷与状态变化（自上次发言后）】", coord_ctx)
            self.assertIn("算法串已交卷", coord_ctx)
            self.assertIn(f"codex://threads/{worker}", coord_ctx)
            self.assertIn("算法串已交卷", context(owner, "UserPromptSubmit"))
            self.assertNotIn("算法串已交卷", context(owner, "SessionStart", source="compact"))
            self.assertIn("【文件撞车预警】", context(worker, "UserPromptSubmit"))

    def test_stop_records_only_a_hint_and_keeps_navigation_on_error(self):
        actor, owner, turn = (str(uuid4()) for _ in range(3))
        event = dict(hook_event_name="Stop", session_id=actor, turn_id=turn,
                     stop_hook_active=False, last_assistant_message="测试尚未通过")
        with patch.object(worker_reply, "resolve_hook_context", return_value={"coordinator_id":owner}), \
                patch.object(worker_reply, "record_worker_stop", side_effect=OSError) as stop:
            self.assertEqual(worker_reply.hook_result(event)["decision"], "block")
            stop.assert_called_once_with(actor, turn)
            self.assertIsNone(worker_reply.hook_result(dict(event, stop_hook_active=True)))

    def test_selected_plugin_is_distinct_from_quoted_text(self):
        import json
        import sqlite3
        from contextlib import closing
        owner, turn = str(uuid4()), str(uuid4())
        mention = {"type": "mention", "path": "plugin://codex-director@director-local"}
        prompt = "[Thread for Codex](plugin://codex-director@director-local)"
        event = {"session_id": owner, "turn_id": turn, "hook_event_name": "UserPromptSubmit", "prompt": prompt}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, CODEX_HOME=directory):
            with closing(sqlite3.connect(Path(directory)/"thread_history_1.sqlite")) as db:
                db.execute("CREATE TABLE thread_items(thread_id,turn_id,item_type,rollout_ordinal,item_json)")
                for number, selected in enumerate(([], [mention])):
                    data = {"content": [{"type": "text", "text": prompt}, *selected]}
                    db.execute("INSERT INTO thread_items VALUES(?,?,'userMessage',?,?)",
                               (owner, turn, number, json.dumps(data)))
                    db.commit()
                    self.assertEqual(bool(worker_reply.hook_result(event)), bool(selected))
            self.assertIsNone(worker_reply.hook_result(dict(event, turn_id=str(uuid4()))))

    def test_resume_and_once_only_correction(self):
        from test_panel_state import create_indexes
        parent, worker, ordinary = [str(uuid4()) for _ in range(3)]
        footer = f'[← 返回协调者](codex://threads/{parent})'
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, CODEX_HOME=directory):
            create_indexes(directory, [(parent, 'user', '总讨论'), (worker, 'user', '旧执行串')])
            with panel_state.write_registry() as db:
                db.execute("INSERT INTO directors VALUES(?, '总讨论', 'p')", (parent,))
                db.execute("INSERT INTO workers(director,thread_id,view_key,title,status,summary,updated) "
                           "VALUES(?,?,'w','旧执行串','completed','',0)", (parent, worker))
            def emit(name, **fields):
                return worker_reply.hook_result({'session_id': worker, 'hook_event_name': name, **fields})
            self.assertIsNone(emit('SessionStart', source='fork'))
            for name, fields in [('UserPromptSubmit', {}), ('SessionStart', {'source': 'resume'})]:
                result = emit(name, **fields)['hookSpecificOutput']
                self.assertEqual(result['hookEventName'], name)
                self.assertEqual(result['additionalContext'].splitlines()[-1], footer)
            for body in ['交付完成。', '原文\n\n' + footer.replace(parent, ordinary),
                         '原文\n\n```md\n\n' + footer, '原文\n\n> ' + footer,
                         '原文\n\n> 引用\n' + footer, '原文\n\n    ' + footer]:
                with self.subTest(body=body):
                    correction = emit('Stop', stop_hook_active=False, last_assistant_message=body)
                    self.assertEqual(correction['decision'], 'block')
                    self.assertTrue(correction['reason'].endswith(footer))
                    self.assertIn('完整答复', correction['reason'])
                    self.assertIsNone(emit('Stop', stop_hook_active=True, last_assistant_message=body))
            for body in [None, '', ' \n', '```md\n示例\n```\n\n' + footer, '正文\n\n' + footer + '\n',
                         '正文\n' + footer, '正文\n\n' + footer.replace('← 返回协调者', '↩ 返回项目协调者')]:
                self.assertIsNone(emit('Stop', stop_hook_active=False, last_assistant_message=body))
            panel = '[打开项目空间](https://thread-for-codex.invalid/panel)'
            for name, fields in [('UserPromptSubmit', {}), ('SessionStart', {'source': 'resume'})]:
                self.assertEqual(emit(name, session_id=parent, **fields)['hookSpecificOutput']
                                 ['additionalContext'].splitlines()[-1], panel)
                self.assertIsNone(emit(name, session_id=ordinary, **fields))
            for body in ['正文', '正文\n\n' + footer]:
                corrected = emit('Stop', session_id=parent, stop_hook_active=False, last_assistant_message=body)
                self.assertEqual(corrected['decision'], 'block')
                self.assertTrue(corrected['reason'].endswith(panel))
                self.assertIn('完整答复', corrected['reason'])
                self.assertIsNone(emit('Stop', session_id=parent, stop_hook_active=True, last_assistant_message=body))
            self.assertIsNone(emit('Stop', session_id=parent, stop_hook_active=False, last_assistant_message='正文\n\n' + panel))
            self.assertIsNone(emit('Stop', session_id=ordinary, stop_hook_active=False, last_assistant_message='正文'))
            self.assertIsNone(emit('Stop', last_assistant_message='正文'))

            project_store.manage_threads(parent, updates={'thread_id': worker, 'set_coordinator': True})
            changed = emit('Stop', session_id=parent, stop_hook_active=False, last_assistant_message='结果')
            self.assertTrue(changed['reason'].endswith(f'[← 返回协调者](codex://threads/{worker})'))
            self.assertIsNone(emit('Stop', stop_hook_active=False, last_assistant_message='结果\n\n' + panel))
