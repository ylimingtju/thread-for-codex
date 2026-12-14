"""Project migration, isolation and collaboration using temporary Codex indexes."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins" / "codex-director"))
import panel_state as state
import project_store as store


class ProjectStoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, CODEX_HOME=str(self.home)).start()
        with self.connect("state_5") as db, db:
            db.execute("""CREATE TABLE threads (id PRIMARY KEY, name, project_id, thread_source,
                       source, archived, archived_at, updated_at, attached_thread_parent_id)""")
            db.execute("CREATE TABLE projects (id PRIMARY KEY, name)")
            db.execute("INSERT INTO projects VALUES('project', '论文项目')")
        with self.connect("thread_history_1") as db, db:
            db.execute("""CREATE TABLE thread_turns(thread_id, turn_id, status, started_at,
                        completed_at, rollout_ordinal, final_agent_item_id)""")
            db.execute("""CREATE TABLE thread_items(thread_id, turn_id, item_id, item_type, item_json,
                        rollout_ordinal, created_at_ms, started_at_ms, completed_at_ms)""")
        with self.connect("queue_1") as db, db:
            db.execute("CREATE TABLE queued_items (id, thread_id)")
        self.coordinator = self.thread("协调者")
        self.worker = self.thread("算法")
        self.sibling = self.thread("复核")
        self.foreign = self.thread("外部", project="different")

    def connect(self, db_name):
        return closing(sqlite3.connect(self.home / f"{db_name}.sqlite"))

    def thread(self, name, project="project", *, source="user", archived=False, parent=None):
        uid = str(uuid4())
        with self.connect("state_5") as db, db:
            db.execute("INSERT INTO threads VALUES(?,?,?,?,'vscode',?,NULL,0,?)",
                       (uid,name,project,source,int(archived),parent))
        return uid

    def item(self, uid, turn_id, item_type, body, index, *, stamp=1000, item_id=None):
        with self.connect("thread_history_1") as db, db:
            db.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?,?,NULL,NULL)",
                       (uid,turn_id,item_id or str(uuid4()),item_type,json.dumps(body),index,stamp))

    def turn(self, uid, request, answer, started=1, status="completed", client_id=None):
        turn_id, final_id = str(uuid4()), str(uuid4())
        with self.connect("thread_history_1") as db, db:
            db.execute("INSERT INTO thread_turns VALUES(?,?,?,?,?,?,?)",
                       (uid,turn_id,status,started,started+1 if status != "inProgress" else None,started,final_id))
        if request:
            self.item(uid,turn_id,"userMessage",{"content":[{"type":"text","text":request}],"clientId":client_id},
                      1,stamp=started*1000)
        if answer:
            self.item(uid,turn_id,"agentMessage",{"phase":"final_answer","text":answer},5,item_id=final_id)
        return turn_id

    def receipt(self, turn_id, tool, target, prompt, stamp, *, client_thread_id=None):
        result = {"threadId":target,"clientThreadId":client_thread_id,"hostId":"local"}
        args = {"threadId":target,"title":"新任务","prompt":prompt}
        body = {"server":"codex_app","tool":tool,"status":"completed","arguments":args,
                "result":{"content":[{"type":"text","text":json.dumps(result)}]}}
        self.item(self.coordinator,turn_id,"mcpToolCall",body,stamp,stamp=stamp)

    def set_coordinator(self):
        return store.manage_threads(self.coordinator,
                                    updates={"thread_id":self.coordinator,"set_coordinator":True})

    def authorize(self, stamp=10):
        return self.turn(self.coordinator,"按委托派工",None,started=stamp,status="inProgress")

    def inbound(self, direct, answer, *, started=11):
        tid = self.turn(direct["threadId"],None,answer,started=started)
        text = ("<codex_delegation>\n  <source_thread_id>"+self.coordinator+"</source_thread_id>\n  "
                "<input>"+direct["formatted_prompt"]+"</input>\n</codex_delegation>")
        self.item(direct["threadId"],tid,"functionCallOutput",{"namespace":"codex_app",
                  "name":"send_message_to_thread","output":text},1)
        return tid

    def finish(self, actor, tid, text):
        with self.connect("thread_history_1") as db, db:
            final_id = db.execute("SELECT final_agent_item_id FROM thread_turns WHERE turn_id=?",(tid,)).fetchone()[0]
            db.execute("UPDATE thread_turns SET status='completed',completed_at=started_at+1 WHERE turn_id=?",(tid,))
        self.item(actor,tid,"agentMessage",{"phase":"final_answer","text":text},5,item_id=final_id)

    def test_migrate_alongside_and_keep_old_tables(self):
        self.turn(self.coordinator, "旧总讨论", "已回复")
        self.turn(self.sibling, "更近期的总讨论", "已回复", started=5)
        archived = self.thread("旧归档总讨论", archived=True)
        unknown = self.thread("旧孤立总讨论", project=None)
        with state.write_registry() as db:
            db.executemany("INSERT INTO directors VALUES(?,?,?)",
                           [(self.coordinator,"项目旧名","one"),(self.sibling,"项目旧名","two"),
                            (archived,"归档","archived"),(unknown,"孤立","isolated")])
            db.executemany("INSERT INTO workers VALUES(?,?,NULL,?,?, 'review','旧任务',10,NULL)",
                           [(self.coordinator,self.worker,"worker-key","算法"),
                            (self.coordinator,self.foreign,"foreign-key","外部")])
            db.execute("INSERT INTO worker_roles VALUES(?,?,?,?)",(self.coordinator,self.worker,"设计算法",9))
            db.execute("INSERT INTO project_decisions VALUES(?,?,?,?,?,?,?)",
                       ("00000001",self.coordinator,"复用基线",self.worker,7,9,0))
            db.execute("INSERT INTO worker_usage_start VALUES(?,?,?)",(self.coordinator,self.worker,3.25))
        view = store.get_context(self.coordinator, "one")
        self.assertEqual(view["project_name"], "论文项目")
        self.assertEqual(view["coordinator_id"], self.sibling)
        self.assertEqual(view["rev"],1)
        self.assertEqual(view["decisions"][0]["content"],"复用基线")
        self.assertEqual({row["thread_id"] for row in view["threads"]},
                         {self.coordinator,self.worker,self.sibling})
        self.assertEqual(next(row for row in view["threads"] if row["thread_id"] == self.worker)["role_note"],"设计算法")
        isolated = store.get_context(unknown)
        self.assertEqual(isolated["project_id"],"legacy:" + unknown)
        self.assertFalse(store.get_context(archived)["paired"])
        self.assertFalse(store.get_context(view_key="one")["can_edit"])
        with self.assertRaises(ValueError):
            store.get_context(view_key="worker-key")
        with store.write_store() as db:
            store.ensure_migrated(db)
            self.assertEqual(db.execute("SELECT count(*) FROM directors").fetchone()[0],4)
            self.assertEqual(db.execute("SELECT count(*) FROM workers").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM project_decisions_v2").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT since FROM project_usage_start WHERE thread_id=?",(self.worker,))
                             .fetchone()[0],3.25)

    def test_sqlite_membership_and_bindings_do_not_mix_desktop_records(self):
        import panel_onboarding
        new = self.thread("新聊天",project=None)
        remote = self.thread("远程",project=None)
        local = {"projectId":"legacy-id","projectKind":"local"}
        key = "thread-client-id-v1:local%3A" + new
        with self.connect(".codex-global-state") as db, db:
            db.execute("CREATE TABLE settings(scope,key,value,PRIMARY KEY(scope,key)) WITHOUT ROWID")
            db.executemany("INSERT INTO settings VALUES(?,?,?)",[
                ("global","thread-project-assignments",json.dumps({t:local for t in (new,remote,self.foreign)})),
                ("global","app-server-project-id-by-legacy-project-id-by-host",json.dumps({"local":{"legacy-id":"project"}})),
                ("global","thread-project-membership-host-ids",json.dumps({new:"local",remote:"ssh"})),
                ("electron-owner-atoms:one","client-thread-bindings-v1",json.dumps({"pending":new})),
                ("electron-owner-atoms:two",key,json.dumps("pending"))])
        self.set_coordinator()
        self.assertEqual(panel_onboarding.project_ids([new,remote,self.foreign],{}),{new:"project"})
        self.assertIsNone(state.pending_binding(pending_id="pending"))
        self.assertEqual(store.resolve_hook_context(new)["coordinator_id"],self.coordinator)
        for uid in (remote,self.foreign):
            with self.assertRaises(ValueError):
                store.manage_threads(self.coordinator,updates={"thread_id":uid,"alias":"禁止"})
        with self.connect(".codex-global-state") as db, db:
            db.execute("UPDATE settings SET scope='electron-owner-atoms:one' WHERE key=?",(key,))
        self.assertEqual(state.pending_binding(pending_id="pending"),new)
        self.assertEqual(state.pending_binding(new),"pending")

    def test_discovery_and_mutation_enforce_project_scope(self):
        from_saved = self.thread("桌面项目分配", project=None, source="chatgpt_handoff")
        inactive = self.thread("归档", archived=True)
        child = self.thread("旁支", parent=self.coordinator)
        named_subagent = self.thread("子代理", source="subagent")
        remote = self.thread("远程", project=None)
        data = {"thread-project-assignments":{
            from_saved:{"projectId":"project","projectKind":"local"},
            remote:{"projectId":"project","projectKind":"local"}},
            "thread-project-membership-host-ids":{from_saved:"local",remote:"remote"}}
        (self.home/".codex-global-state.json").write_text(json.dumps(data),encoding="utf-8")
        view = store.get_context(self.worker)
        self.assertEqual(view["current_role"],"unassigned")
        self.assertEqual({row["thread_id"] for row in view["threads"]},
                         {self.coordinator,self.worker,self.sibling,from_saved})
        self.assertFalse(set((inactive,child,named_subagent,remote)) & {row["thread_id"] for row in view["threads"]})
        self.set_coordinator()
        with self.assertRaises(ValueError):
            store.get_context(self.foreign, view["view_key"])
        with self.assertRaises(ValueError):
            store.manage_threads(self.worker, updates={"thread_id":self.worker,"set_coordinator":True})
        with self.assertRaises(ValueError):
            store.manage_threads(self.worker, updates=[{"thread_id":self.worker,"set_coordinator":True},
                                                        {"thread_id":self.sibling,"alias":"越权"}],allow_switch=True)
        with self.assertRaises(ValueError):
            store.manage_threads(self.coordinator, updates=[{"thread_id":self.worker,"alias":"不可留下"},
                                                           {"thread_id":self.foreign,"alias":"越权"}])
        self.assertEqual(store.resolve_hook_context(self.worker)["rev"], 0)
        store.manage_threads(self.coordinator, updates=[{"thread_id":self.worker,"alias":"算法一组","role_note":"试验"},
                                                        {"thread_id":self.sibling,"excluded":True}])
        self.assertNotIn(self.sibling, {row["thread_id"] for row in store.list_threads(self.coordinator)})
        self.assertIn(self.sibling, {row["thread_id"] for row in store.list_threads(self.coordinator,include_excluded=True)})
        with self.assertRaises(ValueError):
            store.require_dispatch_target(self.coordinator, self.sibling)
        with self.assertRaises(ValueError):
            store.update_memory(self.sibling, brief="不可写", panel=True)
        store.manage_threads(self.worker, updates={"thread_id":self.sibling,"excluded":False},panel=True)
        store.manage_threads(self.worker,updates={"thread_id":self.worker,"set_coordinator":True},allow_switch=True)
        self.assertEqual(store.resolve_hook_context(self.coordinator)["coordinator_id"],self.worker)
        self.assertIn("首次整理", store.coordinator_roster_hint(self.worker))
        self.assertNotIn(self.sibling, store.coordinator_roster_hint(self.worker))
        self.assertEqual(store.resolve_hook_context(self.worker)["current_role"],"coordinator")

    def test_incremental_sync_deduplicates_and_honors_revision_limits(self):
        self.set_coordinator()
        store.manage_threads(self.coordinator,updates={"thread_id":self.worker,"role_note":"运行算例"})
        context = store.update_memory(self.coordinator, brief="用已确认的实例",
                                      decisions={"upsert":[{"content":"使用种子 4","source_thread_id":self.sibling}]})
        current = store.sync_context_for_worker(self.worker)
        for clause in ("首次同步","运行算例","用已确认的实例","使用种子 4"):
            self.assertIn(clause,current)
        self.assertEqual(store.sync_context_for_worker(self.worker),current)
        self.turn(self.worker,"旧任务","已完成")
        auth = self.authorize()
        direct = store.prepare_dispatch(self.coordinator,target=self.worker,topic="核对",prompt="核对")
        self.receipt(auth,"send_message_to_thread",self.worker,direct["formatted_prompt"],10000)
        store.reconcile_dispatch(self.coordinator)
        with patch.object(store,"write_store",side_effect=AssertionError("无变更不应写库")):
            self.assertEqual(store.sync_context_for_worker(self.worker),"")
        did = context["decisions"][0]["id"]
        with self.assertRaises(ValueError):
            store.update_memory(self.coordinator,brief="过期草稿",expected_rev=context["rev"]-1)
        unchanged = store.update_memory(self.coordinator,decisions={"replace_all":[
            {"id":did,"content":"使用种子 4","source_thread_id":self.sibling}]})
        self.assertEqual(unchanged["rev"],context["rev"])
        self.assertEqual(unchanged["decisions"][0]["updated_at"],context["decisions"][0]["updated_at"])
        store.manage_threads(self.coordinator,updates={"thread_id":self.sibling,"role_note":"待审核分工"})
        store.manage_threads(self.coordinator,updates={"thread_id":self.sibling,"role_note":"检查证明"})
        store.update_memory(self.coordinator,decisions={"upsert":[{"id":did,"content":"改用种子 5"}]})
        store.update_memory(self.coordinator,decisions={"delete_ids":[did]})
        delta = store.sync_context_for_worker(self.worker)
        self.assertNotIn("检查证明",delta)  # 未参与本任务的其他执行串不重复同步。
        self.assertIn("原决定「改用种子 5」已废止",delta)
        for i in range(31):
            store.manage_threads(self.coordinator,updates={"thread_id":self.sibling,"role_note":f"最新分工{i}"})
        store.update_memory(self.coordinator,decisions={"upsert":[{"content":str(i)+"安排"*110} for i in range(10)]})
        reset = store.sync_context_for_worker(self.worker)
        self.assertLessEqual(len(reset),1200)
        self.assertIn("以当前分工和决定为准",reset)
        with store.write_store() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_sync_log").fetchone()[0],30)

    def test_digest_includes_only_request_and_final_answer(self):
        self.set_coordinator()
        turn = self.turn(self.worker, None, f"完成。\n\n[← 返回协调者](codex://threads/{self.coordinator})")
        self.item(self.worker,turn,"functionCallOutput",{
            "namespace":"codex_app","name":"send_message_to_thread",
            "output":"<codex_delegation><input>【Director 派工】检查 &amp; 计算</input></codex_delegation>"},1)
        self.item(self.worker,turn,"mcpToolCall",{"tool":"unrelated","secret":"不要暴露"},2)
        self.item(self.worker,turn,"agentMessage",{"phase":"commentary","text":"内部过程"},3)
        self.item(self.worker,turn,"reasoning",{"text":"内部推理"},4)
        result = store.read_thread_digest(self.worker,thread_id=self.worker)["threads"][0]["turns"][0]
        self.assertEqual(result["request"],"检查 & 计算")
        self.assertEqual(result["reply"],"完成。")
        with self.assertRaises(ValueError):
            store.read_thread_digest(self.worker,thread_id=self.foreign)
        store.manage_threads(self.coordinator,updates={"thread_id":self.sibling,"excluded":True})
        with self.assertRaises(ValueError):
            store.read_thread_digest(self.worker,thread_id=self.sibling)
        self.assertNotIn(self.sibling,{row["thread_id"] for row in store.read_thread_digest(
            self.worker,all_threads=True)["threads"]})

    def test_dispatch_discovery_pending_binding_and_turn_bound_status(self):
        self.set_coordinator()
        dispatch = self.turn(self.coordinator,"派工",None,started=1,status="inProgress")
        self.receipt(dispatch,"create_thread",None,"【Director 派工】新任务",2000,client_thread_id="pending")
        self.receipt(dispatch,"send_message_to_thread",self.worker,"【Director 派工】核对算法",3000)
        self.receipt(dispatch,"send_message_to_thread",self.foreign,"【Director 派工】其他项目",4000)
        worker_turn = self.turn(self.worker,"核对算法","已确认结果",started=5)
        rows = store.list_threads(self.coordinator)
        self.assertIn("pending",{row["pending_id"] for row in rows if row["status"]=="preparing"})
        worker_row = next(row for row in rows if row["thread_id"] == self.worker)
        self.assertEqual(worker_row["status"],"review")
        self.assertEqual(worker_row["summary"],"已确认结果")
        self.assertEqual(worker_row["latest_assignment"],"核对算法")
        self.assertEqual(worker_row["status_turn_id"],worker_turn)
        new = self.thread("新任务",source="agent_created_thread")
        (self.home/".codex-global-state.json").write_text(json.dumps({"electron-owner-atoms:example":{
            "client-thread-bindings-v1":{"pending":new},f"thread-client-id-v1:local%3A{new}":"pending"}}),encoding="utf-8")
        self.assertEqual(next(row for row in store.list_threads(self.coordinator) if row["thread_id"]==new)
                         ["pending_id"],"pending")
        with store.write_store() as db:
            starts = dict(db.execute("SELECT thread_id,since FROM project_usage_start WHERE project_id='project'"))
        self.assertEqual(starts[new],0)
        self.assertEqual(starts[self.worker],3)
        self.assertNotIn(self.foreign,starts)
        store.manage_threads(self.coordinator,updates={"thread_id":self.worker,"status":"completed",
                                                       "expected_turn_id":worker_turn})
        self.turn(self.worker,"新问题","新回复",started=7)
        with self.assertRaises(ValueError):
            store.manage_threads(self.coordinator,updates={"thread_id":self.worker,"status":"review",
                                                           "expected_turn_id":worker_turn})
        with self.connect("queue_1") as db, db:
            db.execute("INSERT INTO queued_items VALUES('new',?)",(self.worker,))
        with self.assertRaises(ValueError):
            store.manage_threads(self.coordinator,updates={"thread_id":self.worker,"status":"completed"})

    def test_unified_dispatch_target_lookup_and_sync(self):
        self.set_coordinator()
        store.manage_threads(self.coordinator, updates=[
            {"thread_id": self.worker, "alias": "算法组", "role_note": "维护 WSBB"},
            {"thread_id": self.sibling, "alias": "核对组", "role_note": "复核证明"},
        ])
        store.update_memory(self.coordinator, brief="统一用 S/M/L 三档算例",
                            decisions={"upsert": [{"content": "WSBB 采用单侧继承", "source_thread_id": self.worker}]})
        roster = store.coordinator_roster_hint(self.coordinator)
        self.assertNotIn("统一用 S/M/L 三档算例", roster)
        self.assertEqual(store.candidate_page(self.coordinator,query="WSBB")["threads"][0]["thread_id"],
                         self.worker)

        # Read by alias and substring
        self.turn(self.worker, "核对算例", "已完成 S 档。")
        self.assertEqual(store.read_thread_digest(self.coordinator, target="算法组")["threads"][0]["turns"][0]["reply"],
                         "已完成 S 档。")
        self.assertEqual(store.read_thread_digest(self.coordinator, target="核对")["threads"][0]["thread_id"],
                         self.sibling)
        with self.assertRaises(ValueError):
            store.resolve_target(self.coordinator, "不存在的串")
        with self.assertRaises(ValueError):
            store.resolve_target(self.coordinator, "组")  # ambiguous

        # Preparation is not proof of delivery.
        first_dispatch = self.authorize(4)
        direct = store.prepare_dispatch(self.coordinator, target="算法组", topic="跑 M 档", prompt="请运行 M 档算例")
        self.assertEqual(direct["action"], "send_direct")
        self.assertEqual(direct["threadId"], self.worker)
        self.assertTrue(direct["synced_context"])
        self.assertIn("【Director 派工】跑 M 档", direct["formatted_prompt"])
        self.assertIn("WSBB 采用单侧继承", direct["formatted_prompt"])
        self.assertIn(f"[← 返回协调者](codex://threads/{self.coordinator})", direct["formatted_prompt"])

        self.assertIn("WSBB 采用单侧继承", store.sync_context_for_worker(self.worker))
        self.receipt(first_dispatch,"send_message_to_thread",self.worker,direct["formatted_prompt"],4000)
        self.inbound(direct,"第一批完成",started=5)
        self.finish(self.coordinator,first_dispatch,"已派工")
        self.authorize(7)
        store.reconcile_dispatch(self.coordinator)
        second = store.prepare_dispatch(self.coordinator, target="算法组", topic="补跑 L 档", prompt="再跑 L 档")
        self.assertFalse(second["synced_context"])
        self.assertNotIn("WSBB 采用单侧继承", second["formatted_prompt"])

        # Busy worker auto-queues through native_queue.enqueue
        self.turn(self.worker, "正在跑", None, started=9, status="inProgress")
        import native_queue
        dispatch_turn = self.turn(self.coordinator, "派工", None, started=10, status="inProgress")
        with patch.object(native_queue, "submit",
                          side_effect=lambda cli, target, key, text: {"clientUserMessageId": key, "id": "q-1"}) as submit, \
                patch.dict(os.environ, CODEX_APP_RUNTIME_CLI_PATH=sys.executable):
            queued = store.prepare_dispatch(self.coordinator, target="算法组", topic="排队任务", prompt="等上轮跑完再核对")
        submit.assert_called_once()
        self.assertEqual(queued["action"], "queued")
        self.assertEqual(queued["queuedSubmissionId"], "q-1")

    def test_collisions_audit_and_coordinator_delta_brief(self):
        import time
        self.set_coordinator()
        store.manage_threads(self.coordinator, updates=[
            {"thread_id": self.worker, "alias": "后端串", "role_note": "负责支付接口与订单状态流转"},
            {"thread_id": self.sibling, "alias": "接口串", "role_note": "负责支付接口与订单状态校验"},
        ])
        now_ms = int(time.time() * 1000)
        w_turn = self.turn(self.worker, "实现支付接口", "已完成支付接口开发。", started=5)
        s_turn = self.turn(self.sibling, "校验订单状态", "已完成状态校验。", started=6)
        self.item(self.worker, w_turn, "fileChange", {"changes": [{"path": "/repo/src/orders.py"}]}, 3, stamp=now_ms)
        self.item(self.sibling, s_turn, "fileChange", {"changes": [{"path": "/repo/src/orders.py"}]}, 3, stamp=now_ms)
        with store.write_store() as db:
            db.execute("UPDATE project_threads SET status='review', turn_id=? WHERE thread_id=?", (w_turn, self.worker))
            db.execute("UPDATE project_threads SET status='review', turn_id=? WHERE thread_id=?", (s_turn, self.sibling))

        ctx = store.get_context(self.coordinator)
        self.assertEqual(len(ctx["collisions"]), 1)
        self.assertIn("orders.py", ctx["collisions"][0]["path"])
        self.assertIn("【文件撞车预警】", store.worker_collision_hint(self.worker))
        self.assertIn("orders.py", store.worker_collision_hint(self.worker))
        self.assertGreaterEqual(ctx["audit"]["count"], 2)
        kinds = {item["kind"] for item in ctx["audit"]["items"]}
        self.assertIn("collision", kinds)
        self.assertIn("overlap", kinds)

        # Clean project audit when no collisions, no overlap, and all active have roles
        no_role_worker = self.thread("无分工串")
        store.manage_threads(self.coordinator, updates={"thread_id": self.sibling, "role_note": "负责前端页面渲染与样式调整"})
        clean_audit = store.project_health_audit(
            [row for row in ctx["threads"] if row["thread_id"] != self.sibling],
            [],
            now=time.time(),
        )
        self.assertEqual(clean_audit["count"], 0)
        stale_audit = store.project_health_audit(
            [{"thread_id": no_role_worker, "display_name": "无分工串", "excluded": False,
              "is_coordinator": False, "status": "running", "role_note": "", "alias": "",
              "updated_at": "2020-01-01T00:00:00+00:00"}],
            [],
            now=time.time(),
        )
        self.assertEqual({item["kind"] for item in stale_audit["items"]}, {"stale", "no_role"})

        # A read never consumes the page. Verify a host reply before acknowledging it.
        auth = self.authorize()
        delta = store.coordinator_delta_brief(self.coordinator)
        self.assertIn("【新交卷与状态变化（自上次发言后）】", delta)
        self.assertIn("已完成支付接口开发", delta)
        self.assertIn("orders.py", delta)
        self.assertEqual(store.coordinator_delta_brief(self.coordinator,consume=True),delta)
        self.finish(self.coordinator,auth,delta)
        self.assertEqual(store.coordinator_delta_brief(self.coordinator),"")

        next_turn = self.turn(self.worker, "补充测试", "已补充单测并全部通过。", started=7)
        self.item(self.worker, next_turn, "fileChange", {"changes": [{"path": "/repo/tests/test_orders.py"}]}, 3, stamp=now_ms + 1000)
        delta2 = store.coordinator_delta_brief(self.coordinator)
        self.assertIn("已补充单测并全部通过", delta2)
        self.assertIn("test_orders.py", delta2)

    def test_candidates_migrate_archive_exclusion_and_resume(self):
        self.set_coordinator()
        store.manage_threads(self.coordinator,updates={"thread_id":self.worker,"excluded":True,
                                                       "role_note":"原有职责"})
        archived = self.thread("已归档",archived=True)
        self.thread("其他项目归档",project="elsewhere",archived=True)
        self.thread("侧链",parent=archived)
        self.thread("无归属",project=None)
        with self.connect("state_5") as db, db:
            db.execute("UPDATE threads SET archived=1 WHERE id=?",(self.worker,))
        partial = store.migrate_candidates(self.coordinator,limit=1)
        self.assertEqual((partial["processed"],partial["remaining"]),(1,2))
        first = store.candidate_page(self.coordinator,limit=2)
        rest = store.candidate_page(self.coordinator,cursor=first["next_cursor"])
        rows = {r["thread_id"]:r for r in first["threads"]+rest["threads"]}
        self.assertEqual(set(rows),{self.worker,archived,self.sibling})
        self.assertTrue(rows[self.worker]["was_excluded"])
        self.assertEqual(rows[self.worker]["role_note"],"原有职责")
        self.assertTrue(rows[self.worker]["archived"])
        self.assertEqual(store.migrate_candidates(self.coordinator)["processed"],0)
        self.authorize()
        store.manage_threads(self.coordinator,updates={"thread_id":archived,"role_note":"归档候选职责"})
        edited = store.candidate_page(self.coordinator,query="归档候选")["threads"]
        self.assertEqual([r["thread_id"] for r in edited],[archived])
        self.assertTrue(edited[0]["archived"])
        with self.assertRaises(ValueError):
            store.manage_threads(self.coordinator,updates={"thread_id":archived,"set_coordinator":True})
        with self.assertRaises(ValueError):
            store.require_dispatch_target(self.coordinator,self.worker)
        with self.connect("state_5") as db, db:
            self.assertEqual(db.execute("SELECT archived FROM threads WHERE id=?",(self.worker,)).fetchone()[0],1)
            db.execute("UPDATE threads SET archived=0 WHERE id=?",(self.worker,))
        store.manage_threads(self.coordinator,updates={"thread_id":self.worker,"excluded":False})
        self.assertEqual(store.require_dispatch_target(self.coordinator,self.worker)["role_note"],"原有职责")
        with self.connect("state_5") as db, db:
            db.execute("UPDATE threads SET project_id=NULL WHERE id=?",(self.worker,))
        self.assertNotIn(self.worker,{r["thread_id"] for r in store.candidate_page(self.coordinator)["threads"]})
        with self.assertRaises(ValueError):
            store.require_dispatch_target(self.coordinator,self.worker)

    def test_v2_rollback_keeps_original_rows_and_sources(self):
        old = state.panel_db().with_name("panel.sqlite3")
        old.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(old)) as db, db:
            for sql in store.SCHEMA:
                db.execute(sql)
            db.execute("INSERT INTO projects VALUES('project','旧项目',?,'key','原简介',1,1,1)",(self.coordinator,))
            db.execute("INSERT INTO project_decisions_v2 VALUES('00000001','project','旧决定',?,0,1,1)",(self.worker,))
            db.execute("INSERT INTO project_threads(project_id,thread_id,role_note,updated) VALUES('project',?,'校验',0)",
                       (self.worker,))
        before = old.read_bytes()
        context = store.update_memory(self.coordinator,brief="新的简介")
        self.assertEqual(context["decisions"][0]["source_thread_id"],self.worker)
        self.assertEqual(store.candidate_page(self.coordinator,query="校验")["threads"][0]["thread_id"],self.worker)
        self.assertEqual(before,old.read_bytes())
        self.assertNotEqual(old,state.panel_db())

    def test_upgrade_steps_keeps_scope_and_dispatch(self):
        self.turn(self.worker, "上轮", "已完成")
        auth = self.authorize()
        with state.write_database() as db:
            db.execute("""CREATE TABLE v3_steps(
                project_id TEXT,task_id TEXT,version INTEGER,step_id TEXT,target TEXT,topic TEXT,
                scope TEXT,requires TEXT,condition TEXT,actor TEXT,auth_turn TEXT,
                PRIMARY KEY(project_id,task_id,version,step_id))""")
            for sql in store.tasks.SCHEMA:
                db.execute(sql)
            for tid, scope in (("existing", "只复核"), ("preview", "甲"*800)):
                db.execute("INSERT INTO v3_tasks VALUES('project',?,1,0,?,?)", (tid,self.coordinator,auth))
                db.execute("INSERT INTO v3_steps VALUES('project',?,1,'main',?,'核对',?,'[]','验收',?,?)",
                           (tid,self.worker,scope,self.coordinator,auth))
        self.set_coordinator()
        step = dict(target=self.worker,topic="核对",step_id="main",condition="验收")
        for task_id in ("existing", "new"):
            self.assertEqual(store.plan_step(self.coordinator,task_id=task_id,scope="只复核",**step)["status"],
                             "ready")
        with self.assertRaises(ValueError):
            store.prepare_dispatch(self.coordinator,task_id="existing",prompt="扩展委托",**step)
        with self.assertRaises(ValueError):
            store.prepare_dispatch(self.coordinator,task_id="preview",prompt="甲"*800,**step)
        args = dict(task_id="existing",prompt="只复核",**step)
        self.assertEqual(store.prepare_dispatch(self.coordinator,**args)["action"],"send_direct")
        self.assertEqual(store.prepare_dispatch(self.coordinator,**args)["action"],"duplicate")
        with store.write_store() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM v3_steps").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT scope_hash FROM v3_steps WHERE task_id='existing'").fetchone()[0],
                             store.tasks.digest("只复核"))
        backup, = state.panel_db().parent.glob("panel-v3.before-scope-hash-*.sqlite3")
        with state.readonly(backup) as db:
            self.assertEqual(len(db.execute("PRAGMA table_info(v3_steps)").fetchall()),11)
            self.assertEqual(db.execute("SELECT count(*) FROM v3_steps").fetchone()[0],2)

    def test_new_visible_worker_needs_matching_local_project_creation(self):
        self.set_coordinator()
        auth = self.authorize()
        stamp = int(time.time()*1000)+1
        def created(pid="project", host="local", inbound=True, **kwargs):
            uid = self.thread("新建串",project=None,source="agent_created_thread",**kwargs)
            target = {"type":"project","projectId":pid,"environment":{"type":host}}
            receipt = {"server":"codex_app","tool":"create_thread","status":"completed",
                       "arguments":{"prompt":"核对内容","target":target},
                       "result":{"content":[{"type":"text","text":json.dumps({"threadId":uid,"hostId":"local"})}]}}
            self.item(self.coordinator,auth,"mcpToolCall",receipt,stamp,stamp=stamp)
            if inbound:
                turn = self.turn(uid,None,"已完成")
                text = (f"<codex_delegation>\n  <source_thread_id>{self.coordinator}</source_thread_id>\n"
                        "  <input>核对内容</input>\n</codex_delegation>")
                self.item(uid,turn,"functionCallOutput",{"namespace":"codex_app","name":"create_thread",
                                                         "output":text},1,stamp=stamp+1)
            return uid
        worker = created()
        wrong = [created(pid="elsewhere"),created(host="remote"),created(inbound=False),
                 created(archived=True),created(parent=self.coordinator)]
        self.assertEqual(store.resolve_hook_context(worker)["current_role"],"worker")
        store.manage_threads(self.coordinator,updates={"thread_id":worker,"role_note":"核对内容"})
        self.assertEqual(store.require_dispatch_target(self.coordinator,worker)["role_note"],"核对内容")
        self.assertIn(worker,{r["thread_id"] for r in store.candidate_page(self.coordinator)["threads"]})
        for uid in wrong:
            with self.assertRaises(ValueError):
                store.manage_threads(self.coordinator,updates={"thread_id":uid,"alias":"禁止"})
        with self.assertRaises(ValueError):
            store.manage_threads(worker,updates={"thread_id":worker,"set_coordinator":True},allow_switch=True)
        store.manage_threads(self.coordinator,updates={"thread_id":worker,"excluded":True})
        with self.assertRaises(ValueError):
            store.require_dispatch_target(self.coordinator,worker)
        store.manage_threads(self.coordinator,updates={"thread_id":worker,"excluded":False})
        for data in ({"projectless-thread-ids":[worker]},
                     {"thread-project-membership-host-ids":{worker:"remote"}},
                     {"thread-project-assignments":{worker:{"projectKind":"local","projectId":"other"}}}):
            (self.home/".codex-global-state.json").write_text(json.dumps(data),encoding="utf-8")
            with self.assertRaises(ValueError):
                store.require_dispatch_target(self.coordinator,worker)

    def test_direct_concurrent_reservation_and_cancel(self):
        self.set_coordinator()
        self.turn(self.worker,"上一个任务","已完成")
        with self.assertRaises(ValueError):
            store.prepare_dispatch(self.coordinator,target=self.worker,topic="新任务",prompt="执行")
        self.authorize()
        def reserve(_):
            return store.prepare_dispatch(self.coordinator,target=self.worker,topic="新任务",
                                          prompt="执行",task_id="same")
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(reserve,range(3)))
        self.assertEqual(sorted(r["action"] for r in results),["duplicate","duplicate","send_direct"])
        self.assertEqual(len({r["attempt_id"] for r in results}),1)
        attempt = results[0]["attempt_id"]
        self.assertEqual(store.check_submission(self.coordinator,attempt)["kind"],"direct")
        cancelled = store.change_task(self.coordinator,task_id="same",version=1,action="cancel")
        self.assertTrue(cancelled["cancelled"])
        with self.assertRaises(ValueError):
            store.check_submission(self.coordinator,attempt)
        with self.assertRaises(ValueError):
            reserve(0)
        store.change_task(self.coordinator,task_id="same",version=1,action="resume")
        self.assertEqual(reserve(0)["action"],"duplicate")
        store.change_task(self.coordinator,task_id="same",version=1,action="revise")
        with self.assertRaises(ValueError):
            reserve(0)
        with self.assertRaises(ValueError):
            store.task_status(self.worker,task_id="same")

    def test_unknown_queue_and_timeout_reconcile_without_resend(self):
        self.set_coordinator()
        self.authorize()
        self.turn(self.worker,"旧任务","旧结果")
        store.update_memory(self.coordinator,brief="交付后同步")
        args = dict(target=self.worker,topic="去重",prompt="执行",task_id="timeout")
        with patch.object(state,"queue_depths",return_value=None), \
                patch("native_queue.enqueue",side_effect=TimeoutError()) as enqueue:
            sent = store.prepare_dispatch(self.coordinator,**args)
            self.assertEqual(sent["action"],"unknown")
            self.assertEqual(store.prepare_dispatch(self.coordinator,retry=True,**args)["action"],"duplicate")
            enqueue.assert_called_once()
            client = enqueue.call_args.kwargs["client_id"]
        self.assertIn("交付后同步",store.sync_context_for_worker(self.worker))
        self.turn(self.worker,"同名其他任务","无关答复",started=12)
        self.assertEqual(store.delivery_page(self.coordinator)["events"],[])
        self.turn(self.worker,"去重","实际交付",started=15,client_id=client)
        with patch("native_queue.submit",return_value=None):
            view = store.reconcile_dispatch(self.coordinator,attempt_id=sent["attempt_id"])
        self.assertEqual(view["attempts"][0]["outcome"],"delivered")
        self.assertEqual(store.delivery_page(self.coordinator)["events"][0]["summary"],"实际交付")
        self.assertEqual(store.sync_context_for_worker(self.worker),"")

    def test_gate_relay_and_reports_have_separate_receipts(self):
        self.set_coordinator()
        self.authorize()
        self.turn(self.worker,"修复","旧任务")
        self.turn(self.sibling,"写作","旧任务")
        args = dict(task_id="release",step_id="fix",target=self.worker,topic="修复",prompt="修复并测试",
                    condition="列出通过的测试")
        direct = store.prepare_dispatch(self.coordinator,**args)
        downstream = dict(task_id="release",step_id="docs",target=self.sibling,topic="更新说明")
        store.plan_step(self.coordinator,scope="只更新改动说明",depends_on=["fix"],**downstream)
        tid = self.inbound(direct,"已修改，尚未提供测试证据")
        self.assertTrue(store.record_worker_stop(self.worker,tid))
        self.assertTrue(store.record_worker_stop(self.worker,tid))
        page = store.delivery_page(self.coordinator)
        self.assertEqual(len(page["events"]),1)
        event = page["events"][0]
        self.assertEqual(event["verdict"],"check")
        self.assertEqual(page["ready"],[])
        self.assertEqual(store.prepare_dispatch(self.coordinator,prompt="只更新改动说明",**downstream)["action"],"pending")
        with self.assertRaises(ValueError):
            store.review_delivery(self.coordinator,event_id=event["event_id"],version=2,accepted=True,evidence="错版")
        store.review_delivery(self.coordinator,event_id=event["event_id"],version=1,accepted=False,
                              evidence="缺测试记录",needs_user=True)
        row = next(r for r in store.snapshot(self.coordinator)["threads"] if r["thread_id"]==self.worker)
        self.assertEqual(row["display_status"],"waiting")
        store.review_delivery(self.coordinator,event_id=event["event_id"],version=1,accepted=True,
                              evidence="核验原串补充的测试记录，3 项通过")
        page = store.delivery_page(self.coordinator)
        self.assertEqual([r["step_id"] for r in page["ready"]],["docs"])
        self.assertEqual(store.delivery_page(self.coordinator,channel="review")["events"],[])
        self.assertEqual(store.prepare_dispatch(self.coordinator,prompt="只更新改动说明",**downstream)["action"],
                         "send_direct")
        self.assertEqual(store.delivery_page(self.coordinator)["ready"],[])
        self.assertEqual(len(store.delivery_page(self.coordinator)["events"]),1)
        self.assertEqual(store.prepare_dispatch(self.coordinator,prompt="只更新改动说明",**downstream)["action"],
                         "duplicate")

    def test_paging_does_not_ack_missing_replies_or_swallow_sixth_event(self):
        self.set_coordinator()
        auth = self.authorize()
        for i in range(6):
            target = self.thread("旧工作"+str(i))
            tid = self.turn(target,"提问","结果"+str(i))
            with store.write_store() as db:
                db.execute("""INSERT INTO project_threads(project_id,thread_id,status,turn_id,updated)
                           VALUES('project',?,'review',?,0)""",(target,tid))
        page = store.delivery_page(self.coordinator)
        self.assertTrue(page["has_more"])
        self.assertEqual(len(store.delivery_page(self.coordinator,after=page["next_cursor"])["events"]),1)
        text = store.coordinator_delta_brief(self.coordinator,turn_id=auth)
        self.assertEqual(store.coordinator_delta_brief(self.coordinator,turn_id=auth),text)
        self.assertEqual(store.confirm_reports(self.coordinator,auth),0)
        self.finish(self.coordinator,auth,text)
        self.assertEqual(store.confirm_reports(self.coordinator,auth),5)
        self.assertEqual(store.confirm_reports(self.coordinator,auth),0)
        self.assertEqual(len(store.delivery_page(self.coordinator)["events"]),1)
        self.assertEqual(len(store.delivery_page(self.coordinator,channel="native",limit=10)["events"]),6)

    def test_decision_filter_coverage_and_rollback(self):
        self.set_coordinator()
        self.authorize()
        self.turn(self.worker,"之前","已答复")
        result = store.update_memory(self.coordinator,decisions={"upsert":[{"content":"排版"},{"content":"实验"}]})
        page = store.decision_page(self.coordinator,limit=1)
        self.assertTrue(page["has_more"])
        self.assertEqual(store.decision_page(self.coordinator,after=page["next_cursor"])["decisions"][0]["id"],
                         result["decisions"][1]["id"])
        did = result["decisions"][0]["id"]
        direct = store.prepare_dispatch(self.coordinator,target=self.worker,topic="排版",prompt="排版",
                                        decision_ids=[did])
        self.assertNotIn("实验",direct["formatted_prompt"])
        self.inbound(direct,"已排版")
        store.reconcile_dispatch(self.coordinator)
        preview = store.sync_context_for_worker(self.worker)
        self.assertIn("实验",preview)
        self.assertNotIn("排版",preview)
        store.update_memory(self.coordinator,decisions={"delete_ids":[did]})
        self.assertIn("已废止",store.sync_context_for_worker(self.worker,decision_ids=[]))

    def test_explicit_failure_retry_revalidates_scope_and_recovers_queue(self):
        import native_queue
        self.set_coordinator()
        first = self.authorize()
        scope = "任务" * 450
        args = dict(task_id="queue",target=self.worker,topic="排队",prompt=scope)
        with patch.object(native_queue,"enqueue",side_effect=native_queue.QueueUnavailable("未提交")) as sender:
            failed = store.prepare_dispatch(self.coordinator,**args)
            self.assertEqual(failed["action"],"pending")
            with self.assertRaises(ValueError):
                store.prepare_dispatch(self.coordinator,retry=True,**args)
            sender.assert_called_once()
        self.finish(self.coordinator,first,"未提交")
        self.authorize(12)
        with self.assertRaises(ValueError):
            store.prepare_dispatch(self.coordinator,retry=True,**(args | {"prompt":scope+"扩大范围"}))
        with patch.object(native_queue,"enqueue",side_effect=TimeoutError()) as sender:
            unknown = store.prepare_dispatch(self.coordinator,retry=True,**args)
            client = sender.call_args.kwargs["client_id"]
        self.assertEqual(unknown["action"],"unknown")
        self.assertNotEqual(unknown["attempt_id"],failed["attempt_id"])
        with patch.object(native_queue,"submit",return_value={"clientUserMessageId":client,"id":"q"}) as lookup:
            sent = store.reconcile_dispatch(self.coordinator,attempt_id=unknown["attempt_id"])
            lookup.assert_called_once_with(None,self.worker,client,None)
        self.assertEqual(sent["attempts"][0]["outcome"],"queued")
        self.assertEqual(store.prepare_dispatch(self.coordinator,**args)["action"],"duplicate")

    def test_cancelled_late_delivery_and_coordinator_switch(self):
        self.set_coordinator()
        self.authorize()
        self.turn(self.worker,"旧任务","结果")
        args = dict(task_id="v",target=self.worker,topic="测试",prompt="只读")
        direct = store.prepare_dispatch(self.coordinator,**args)
        store.change_task(self.coordinator,task_id="v",version=1,action="cancel")
        tid = self.inbound(direct,"过期结果")
        store.record_worker_stop(self.worker,tid)
        self.assertFalse(store.delivery_page(self.coordinator)["events"])
        with self.assertRaises(ValueError):
            store.prepare_dispatch(self.coordinator,**args)
        store.manage_threads(self.coordinator,updates={"thread_id":self.sibling,"set_coordinator":True})
        with self.assertRaises(ValueError):
            store.check_submission(self.coordinator,direct["attempt_id"])
        with self.assertRaises(ValueError):
            store.delivery_page(self.coordinator)

    def test_enrolled_history_is_visible_without_dispatch_or_delivery(self):
        self.set_coordinator()
        candidate = self.thread("仅候选")
        archived = self.thread("已归档")
        excluded = self.thread("已移出")
        for uid in (self.worker, candidate, archived, excluded, self.foreign):
            self.turn(uid,"历史请求","编译完成。")
        store.manage_threads(self.coordinator,updates=[
            {"thread_id":self.worker,"role_note":"编译"},
            {"thread_id":self.sibling,"excluded":False},
            {"thread_id":archived,"role_note":"旧稿"},
            {"thread_id":excluded,"role_note":"已移出","excluded":True}])
        with self.connect("state_5") as db, db:
            db.execute("UPDATE threads SET archived=1 WHERE id=?",(archived,))
        store.candidate_page(self.coordinator)
        def rows():
            return {r["thread_id"]:r for r in store.snapshot(self.coordinator)["threads"]}
        board = rows()
        self.assertNotIn(archived,board)
        self.assertNotIn(self.foreign,board)
        for uid in (candidate,excluded,self.coordinator):
            self.assertFalse(board[uid].get("enrolled"))
            self.assertIsNone(board[uid]["display_status"])
        self.assertEqual(board[self.worker]["status"],"ready")
        self.assertEqual(board[self.worker]["display_status"],"completed")
        self.assertIn("编译完成",board[self.worker]["summary"])
        self.assertTrue(board[self.sibling]["enrolled"])
        self.assertIsNone(board[self.sibling]["display_status"])
        self.assertIn("暂无可核实",board[self.sibling]["summary"])
        self.assertEqual(store.delivery_page(self.coordinator)["events"],[])
        with self.connect("queue_1") as db, db:
            db.execute("INSERT INTO queued_items VALUES('item',?)",(self.worker,))
        self.assertEqual(rows()[self.worker]["display_status"],"running")
        self.turn(self.sibling,"继续处理",None,started=3,status="inProgress")
        self.assertEqual(rows()[self.sibling]["display_status"],"running")
        self.turn(self.sibling,"继续处理",None,started=5,status="interrupted")
        stopped = rows()[self.sibling]
        self.assertIsNone(stopped["display_status"])
        self.assertIn("中断",stopped["summary"])
        self.turn(self.sibling,"没有交付",None,started=7)
        self.assertIsNone(rows()[self.sibling]["display_status"])
        with store._read_store() as db:
            for table in ("v3_steps","v3_attempts","v3_events"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)

    def test_read_only_snapshot_scopes_status_and_usage(self):
        self.set_coordinator()
        self.turn(self.worker,"第一轮","答复")
        self.authorize()
        store.manage_threads(self.coordinator,updates={"thread_id":self.sibling,"excluded":True})
        direct = store.prepare_dispatch(self.coordinator,target=self.worker,topic="校验",prompt="只核对")
        def statuses():
            return {row["thread_id"]:row["display_status"] for row in store.snapshot(self.coordinator)["threads"]}
        with patch.object(store,"usage_for_threads",side_effect=OSError("用量不可用")) as usage:
            self.assertEqual(statuses(),{self.coordinator:None,self.sibling:None,self.worker:"running"})
            usage.assert_not_called()
            self.assertIn("usage_error",store.snapshot(self.coordinator,include_usage=True))
        tid = self.inbound(direct,"完成核对")
        self.assertEqual(statuses()[self.worker],"completed")
        with store._read_store() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM v3_events").fetchone()[0],0)
        store.record_worker_stop(self.worker,tid)
        self.assertEqual(statuses()[self.worker],"completed")
        self.turn(self.worker,"新的任务",None,started=20,status="inProgress")
        self.assertEqual(statuses()[self.worker],"running")

    def test_host_turn_without_user_and_late_queue_change(self):
        self.set_coordinator()
        self.turn(self.worker,"上次","已交付")
        self.turn(self.coordinator,None,None,started=3,status="inProgress")
        args = dict(target=self.worker,topic="任务",prompt="执行")
        with self.assertRaises(ValueError):
            store.prepare_dispatch(self.coordinator,**args)
        auth = self.authorize()
        with self.assertRaises(ValueError):
            store.prepare_dispatch(self.coordinator,authorization_turn_id=str(uuid4()),**args)
        direct = store.prepare_dispatch(self.coordinator,authorization_turn_id=auth,**args)
        with self.connect("queue_1") as db, db:
            db.execute("INSERT INTO queued_items VALUES('late',?)",(self.worker,))
        with self.assertRaises(ValueError):
            store.check_submission(self.coordinator,direct["attempt_id"])

    def test_truncated_or_queued_context_is_not_consumed(self):
        self.set_coordinator()
        self.authorize()
        self.turn(self.worker,"上次","已交付")
        decisions = [{"content":f"第{i}条"+"甲"*225} for i in range(8)]
        store.update_memory(self.coordinator,decisions={"upsert":decisions})
        direct = store.prepare_dispatch(self.coordinator,target=self.worker,topic="第一批",prompt="处理")
        self.assertIn("第0条",direct["formatted_prompt"])
        self.assertNotIn("第7条",direct["formatted_prompt"])
        self.inbound(direct,"首批交付")
        store.reconcile_dispatch(self.coordinator)
        preview = store.sync_context_for_worker(self.worker)
        self.assertNotIn("第0条",preview)
        self.assertIn("第7条",preview)
        with patch("native_queue.submit",side_effect=lambda auth,target,key,text:{"clientUserMessageId":key,"id":"q"}):
            queued = store.prepare_dispatch(self.coordinator,target=self.worker,topic="第二批",prompt="处理",
                                            force_queue=True)
        self.assertEqual(queued["action"],"queued")
        self.assertEqual(preview,store.sync_context_for_worker(self.worker))
        self.turn(self.worker,"排队任务","已交付",started=25,client_id=queued["clientUserMessageId"])
        store.reconcile_dispatch(self.coordinator)
        self.assertEqual(store.sync_context_for_worker(self.worker),"")

    def test_incomplete_dependency_and_unrelated_final_never_release_handoff(self):
        self.set_coordinator()
        self.authorize()
        self.turn(self.worker,"旧任务","已交付")
        direct = store.prepare_dispatch(self.coordinator,target=self.worker,task_id="t",topic="测试",prompt="测试")
        store.plan_step(self.coordinator,task_id="t",step_id="follow",target=self.sibling,topic="起草",
                        scope="起草说明",depends_on=["main"])
        self.turn(self.worker,"不相关的原串追问","其他答复",started=12)
        self.assertEqual(store.delivery_page(self.coordinator)["events"],[])
        self.inbound(direct,"缺少数据，无法完成",started=13)
        page = store.delivery_page(self.coordinator)
        self.assertEqual(page["events"][0]["verdict"],"check")
        self.assertFalse(page["ready"])
        store.review_delivery(self.coordinator,event_id=page["events"][0]["event_id"],version=1,accepted=False,
                              evidence="无数据，待原串处理")
        self.assertFalse(store.delivery_page(self.coordinator)["ready"])
