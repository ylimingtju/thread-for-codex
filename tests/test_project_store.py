"""Project migration, isolation and collaboration using temporary Codex indexes."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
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

    def write_settings(self, rows):
        with self.connect(".codex-global-state") as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS settings(
                       scope TEXT, key TEXT, value TEXT, PRIMARY KEY(scope,key)) WITHOUT ROWID""")
            db.executemany("INSERT OR REPLACE INTO settings VALUES(?,?,?)",
                           [(scope, key, json.dumps(value)) for scope, key, value in rows])

    def test_desktop_sqlite_discovery_and_registration(self):
        import panel_onboarding
        owner = self.thread("主聊天", project=None)
        worker = self.thread("新任务", project=None, source="agent_created_thread")
        remote = self.thread("非本机", project=None)
        stale = self.thread("旧分配", project=None)
        local = {"projectKind": "local", "projectId": "legacy-id"}
        old = {"thread-project-assignments": {
            uid: dict(local, projectId="old") for uid in (owner, stale)}}
        (self.home / ".codex-global-state.json").write_text(json.dumps(old), encoding="utf-8")
        self.write_settings([
            ("global", "local-projects", {"desktop": {"name": "桌面项目"}}),
            ("global", "thread-project-assignments", {uid: local for uid in (owner, worker, remote)}),
            ("global", "thread-project-membership-host-ids", {owner: "local", worker: "local", remote: "ssh"}),
            ("global", "app-server-project-id-by-legacy-project-id-by-host", {"local": {"legacy-id": "desktop"}}),
            ("atom", "thread-project-assignments", old["thread-project-assignments"]),
        ])
        result = store.manage_threads(owner, updates={"thread_id": owner, "set_coordinator": True})
        self.assertEqual(result["project_name"], "桌面项目")
        self.assertEqual(result["coordinator_id"], owner)
        self.assertEqual({row["thread_id"] for row in result["threads"]}, {owner, worker})
        self.assertEqual(store.resolve_hook_context(worker)["coordinator_id"], owner)
        self.assertFalse(store.get_context(stale)["paired"])
        self.assertFalse(store.get_context(remote)["paired"])
        self.assertEqual(panel_onboarding.project_ids([owner, worker, remote], {}),
                         {owner: "desktop", worker: "desktop"})
        self.write_settings([("global", "thread-project-assignments", {}),
                             ("global", "projectless-thread-ids", [owner])])
        self.assertFalse(store.get_context(owner)["paired"])

    def test_invalid_sqlite_settings_do_not_reactivate_old_assignments(self):
        actor = self.thread("旧项目", project=None)
        old = {"thread-project-assignments": {actor: {"projectKind": "local", "projectId": "old"}}}
        (self.home / ".codex-global-state.json").write_text(json.dumps(old), encoding="utf-8")
        self.write_settings([("global", "thread-project-membership-host-ids", [])])
        with self.assertRaises(ValueError):
            store.get_context(actor)

    def test_sqlite_pending_binding_requires_reverse_mapping_in_same_scope(self):
        target = self.worker
        owner = "electron-owner-atoms:one"
        key = "thread-client-id-v1:local%3A" + target
        self.write_settings([(owner, "client-thread-bindings-v1", {"ticket": target}),
                             ("electron-owner-atoms:two", key, "ticket")])
        self.assertIsNone(state.pending_binding(pending_id="ticket"))
        self.write_settings([(owner, key, "ticket")])
        self.assertEqual(state.pending_binding(pending_id="ticket"), target)
        self.assertEqual(state.pending_binding(target), "ticket")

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
        self.assertIn("复核", store.coordinator_roster_hint(self.worker))
        self.assertEqual(store.resolve_hook_context(self.worker)["current_role"],"coordinator")

    def test_incremental_sync_deduplicates_and_honors_revision_limits(self):
        self.set_coordinator()
        store.manage_threads(self.coordinator,updates={"thread_id":self.worker,"role_note":"运行算例"})
        context = store.update_memory(self.coordinator, brief="用已确认的实例",
                                      decisions={"upsert":[{"content":"使用种子 4","source_thread_id":self.sibling}]})
        current = store.sync_context_for_worker(self.worker)
        for clause in ("首次同步","运行算例","用已确认的实例","使用种子 4"):
            self.assertIn(clause,current)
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
        self.assertIn("检查证明",delta)
        self.assertNotIn("待审核分工",delta)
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
        self.assertIn("统一用 S/M/L 三档算例", roster)
        self.assertIn("WSBB 采用单侧继承", roster)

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

        # Idle dispatch returns send_direct with synced context and advances seen_rev
        direct = store.prepare_dispatch(self.coordinator, target="算法组", topic="跑 M 档", prompt="请运行 M 档算例")
        self.assertEqual(direct["action"], "send_direct")
        self.assertEqual(direct["threadId"], self.worker)
        self.assertTrue(direct["synced_context"])
        self.assertIn("【Director 派工】跑 M 档", direct["formatted_prompt"])
        self.assertIn("WSBB 采用单侧继承", direct["formatted_prompt"])
        self.assertIn(f"[← 返回协调者](codex://threads/{self.coordinator})", direct["formatted_prompt"])

        # Second dispatch without memory change does not repeat sync block
        second = store.prepare_dispatch(self.coordinator, target="算法组", topic="补跑 L 档", prompt="再跑 L 档")
        self.assertFalse(second["synced_context"])
        self.assertNotIn("WSBB 采用单侧继承", second["formatted_prompt"])

        # Busy worker auto-queues through native_queue.enqueue
        first_dispatch = self.turn(self.coordinator, "先发一轮", None, started=8, status="completed")
        self.receipt(first_dispatch, "send_message_to_thread", self.worker, second["formatted_prompt"], 8000)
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

        # Coordinator delta brief reports newly finished turns once, then clears until next turn
        delta = store.coordinator_delta_brief(self.coordinator)
        self.assertIn("【新交卷与状态变化（自上次发言后）】", delta)
        self.assertIn("已完成支付接口开发", delta)
        self.assertIn("orders.py", delta)
        self.assertEqual(store.coordinator_delta_brief(self.coordinator), "")

        next_turn = self.turn(self.worker, "补充测试", "已补充单测并全部通过。", started=7)
        self.item(self.worker, next_turn, "fileChange", {"changes": [{"path": "/repo/tests/test_orders.py"}]}, 3, stamp=now_ms + 1000)
        delta2 = store.coordinator_delta_brief(self.coordinator)
        self.assertIn("已补充单测并全部通过", delta2)
        self.assertIn("test_orders.py", delta2)
