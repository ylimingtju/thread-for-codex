"""Project-scoped collaboration state over read-only local Codex indexes.

3.0 integration (all actor IDs come from the host, never from tool arguments):
  project_summary(actor), candidate_page(actor, *, query='', cursor='', limit=12,
      include_archived=True, include_excluded=True), decision_page(actor, *, after=0, limit=10)
  plan_step(actor, *, task_id, step_id, target, topic, scope, version=1,
      depends_on=(), condition='', authorization_turn_id=None)
  prepare_dispatch(actor, *, target, topic, prompt, force_queue=False, task_id=None,
      step_id='main', version=1, depends_on=(), condition='', authorization_turn_id=None,
      decision_ids=None, retry=False) -> v2 fields + task_id/step_id/version/attempt_id.
      Only action=send_direct authorizes one direct call. queued, pending, unknown,
      delivered, cancelled and duplicate do not. Never synthesize a host receipt.
  reconcile_dispatch(actor, *, task_id=None, attempt_id=None); task_status(actor, *, task_id)
  change_task(actor, *, task_id, version, action, authorization_turn_id=None)
  delivery_page(actor, *, after=0, limit=5, channel='report') -> events/next_cursor/has_more
  review_delivery(actor, *, event_id, version, accepted, evidence, needs_user=False)
  acknowledge_delivery(actor, *, event_id, channel='report', turn_id=None)
  record_worker_stop(actor, turn_id); coordinator_delta_brief(actor, *, consume=False)
      Stop and page reads are hints only. Reconcile on the next coordinator prompt.
"""
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import json
import os
import re
import secrets
import sqlite3
import time
from uuid import uuid5, UUID
from xml.sax.saxutils import escape

import panel_state as state
import project_tasks as tasks
from panel_usage import usage_for_threads


MAX_BRIEF_LEN = 800
MAX_ALIAS_LEN = 40
MAX_ROLE_LEN = state.MAX_ROLE_LEN
MAX_DECISION_LEN = state.MAX_DECISION_LEN
MAX_DECISIONS = state.MAX_DECISIONS
MAX_SYNC_LOG = 30
MAX_FULL_SYNC_CHARS = 1200
DECISION_ID_RE = state.DECISION_ID_RE

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS migration_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS projects(
        project_id TEXT PRIMARY KEY, name TEXT NOT NULL, coordinator_id TEXT,
        view_key TEXT UNIQUE NOT NULL, brief TEXT NOT NULL DEFAULT '',
        rev INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS project_threads(
        project_id TEXT NOT NULL REFERENCES projects(project_id), thread_id TEXT UNIQUE,
        pending_id TEXT, alias TEXT NOT NULL DEFAULT '', role_note TEXT NOT NULL DEFAULT '',
        excluded INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'ready',
        summary TEXT NOT NULL DEFAULT '', turn_id TEXT, updated REAL NOT NULL,
        UNIQUE(project_id,pending_id), CHECK(thread_id IS NOT NULL OR pending_id IS NOT NULL))""",
    """CREATE TABLE IF NOT EXISTS project_decisions_v2(
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
        content TEXT NOT NULL, source_thread_id TEXT, position INTEGER NOT NULL DEFAULT 0,
        created REAL NOT NULL, updated REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS project_sync_log(
        project_id TEXT NOT NULL REFERENCES projects(project_id), rev INTEGER NOT NULL,
        kind TEXT NOT NULL, item_key TEXT NOT NULL, summary TEXT NOT NULL, created REAL NOT NULL,
        PRIMARY KEY(project_id,rev))""",
    """CREATE TABLE IF NOT EXISTS thread_sync_state(
        project_id TEXT NOT NULL REFERENCES projects(project_id), thread_id TEXT NOT NULL,
        seen_rev INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL, PRIMARY KEY(project_id,thread_id))""",
    """CREATE TABLE IF NOT EXISTS project_usage_start(
        project_id TEXT NOT NULL, thread_id TEXT NOT NULL, since REAL NOT NULL,
        PRIMARY KEY(project_id,thread_id))""",
)


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _global_state():
    return state.desktop_settings()


def _mapping(data, key):
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def _main_thread(row):
    return state.is_main_thread(row)


def _valid_project(value):
    return isinstance(value, str) and value.strip() and not value.startswith(("outside-", "legacy:"))


def _project_id(row, saved):
    """None means missing evidence. False rules out assignment to a local project."""
    uid = row["id"]
    local_id = row.get("project_id")
    assignment = _mapping(saved, "thread-project-assignments").get(uid)
    host = _mapping(saved, "thread-project-membership-host-ids").get(uid)
    projectless = saved.get("projectless-thread-ids", [])
    if host not in (None, "local") or (isinstance(projectless, list) and uid in projectless):
        return False
    if _valid_project(local_id):
        if uid in _mapping(saved,"thread-project-assignments") and _project_id({"id":uid},saved) != local_id:
            return False
        return local_id
    if local_id:
        return False
    if isinstance(assignment, dict):
        assigned = assignment.get("projectId")
        if assignment.get("projectKind") != "local" or not _valid_project(assigned):
            return False
        redirects = _mapping(_mapping(saved, "app-server-project-id-by-legacy-project-id-by-host"), "local")
        return redirects.get(assigned, assigned) if _valid_project(redirects.get(assigned, assigned)) else assigned
    return False if uid in _mapping(saved,"thread-project-assignments") else None


def _native(*, ids=(), project_id=None, saved=None):
    return state.native_threads(ids, project_id=None if (project_id or "").startswith("legacy:") else project_id,
                                saved=saved)


def _native_project_name(project_id, saved, fallback="Codex 项目"):
    try:
        with state.readonly(state.home() / "state_5.sqlite") as db:
            row = db.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
        if row and row["name"]:
            return row["name"]
    except sqlite3.Error:
        pass
    project = _mapping(saved, "local-projects").get(project_id)
    if isinstance(project, dict) and isinstance(project.get("name"), str) and project["name"].strip():
        return project["name"]
    return fallback


def _insert_project(db, project_id, name, *, coordinator=None, view_key=None):
    now = time.time()
    db.execute("""INSERT OR IGNORE INTO projects(project_id,name,coordinator_id,view_key,created,updated)
                  VALUES(?,?,?,?,?,?)""", (project_id,name,coordinator,view_key or secrets.token_urlsafe(24),now,now))


def _active_recency(uid, native, history):
    if history:
        try:
            turn = state.latest_turn(history, uid)
            if turn and turn["started_at"] is not None:
                return 1, turn["started_at"], uid
        except sqlite3.Error:
            pass
    return 0, native.get("updated_at") or native.get("created_at") or 0, uid


def ensure_migrated(db):
    tables = _tables(db)
    if "directors" not in tables:
        return
    old_dirs = db.execute("""SELECT d.* FROM directors d LEFT JOIN migration_meta m ON m.key='director:'||d.id
                            WHERE m.key IS NULL""").fetchall()
    if not old_dirs:
        return
    workers = defaultdict(list)
    if "workers" in tables:
        for row in db.execute("SELECT * FROM workers ORDER BY updated"):
            workers[row["director"]].append(row)
    saved = _global_state()
    native = _native(ids=[r["id"] for r in old_dirs] +
                     [r["thread_id"] for entries in workers.values() for r in entries if r["thread_id"]],
                     saved=saved)
    grouped = defaultdict(list)
    for director in old_dirs:
        uid = director["id"]
        row = native.get(uid)
        if row is None:
            continue  # A missing native row may become visible on a later startup.
        project_id = _project_id(row, saved)
        if not _main_thread(row) or row["archived"] or project_id is False:
            db.execute("INSERT INTO migration_meta VALUES(?,?)", ("director:" + uid, "skipped"))
        else:
            grouped[project_id or "legacy:" + uid].append(director)
    try:
        history = state.readonly(state.home() / "thread_history_1.sqlite")
    except sqlite3.Error:
        history = nullcontext()
    with history as connection:
        for project_id, directors in grouped.items():
            ordered = sorted(directors, key=lambda d: _active_recency(
                d["id"], native[d["id"]], connection), reverse=True)
            _migrate_project(db, project_id, ordered, workers, tables, native, saved)
    db.execute("INSERT OR REPLACE INTO migration_meta VALUES('v1_to_v2','done')")


def _migrate_project(db, project_id, directors, workers, tables, native, saved):
    chosen = directors[0]
    name = _native_project_name(project_id, saved, chosen["title"])
    _insert_project(db, project_id, name, coordinator=chosen["id"], view_key=chosen["view_key"])
    for director in directors:
        uid = director["id"]
        db.execute("""INSERT OR IGNORE INTO project_threads(project_id,thread_id,updated)
                      VALUES(?,?,?)""", (project_id,uid,0))
        db.execute("INSERT OR IGNORE INTO project_usage_start VALUES(?,?,0)", (project_id,uid))
        for old in workers[uid]:
            target, pending = old["thread_id"], old["pending_id"]
            row = native.get(target)
            if target and row is not None and (not _main_thread(row) or row["archived"]
                    or _project_id(row, saved) not in (None, project_id)):
                continue
            db.execute("""INSERT OR IGNORE INTO project_threads(project_id,thread_id,pending_id,status,
                          summary,turn_id,updated) VALUES(?,?,?,?,?,?,?)""",
                       (project_id,target,pending,old["status"],old["summary"],old["turn_id"],old["updated"]))
        if "worker_roles" in tables:
            db.execute("""UPDATE project_threads SET role_note=coalesce((SELECT role FROM worker_roles
                          WHERE director=? AND thread_id=project_threads.thread_id),role_note)
                          WHERE project_id=? AND role_note=''""", (uid,project_id))
        if "project_decisions" in tables:
            cols = {row["name"] for row in db.execute("PRAGMA table_info(project_decisions)")}
            position = "position" if "position" in cols else "0"
            db.execute(f"""INSERT OR IGNORE INTO project_decisions_v2
                           SELECT id,?,content,source_thread_id,{position},created,updated
                           FROM project_decisions WHERE director=?""", (project_id,uid))
        if "worker_usage_start" in tables:
            db.execute("""INSERT OR IGNORE INTO project_usage_start
                          SELECT ?,u.thread_id,u.since FROM worker_usage_start u
                          JOIN project_threads t ON t.thread_id=u.thread_id AND t.project_id=?
                          WHERE u.director=?""", (project_id,project_id,uid))
        db.execute("INSERT INTO migration_meta VALUES(?,?)", ("director:" + uid, project_id))
    project = db.execute("SELECT rev FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if project["rev"] == 0 and db.execute("""SELECT 1 FROM project_threads WHERE project_id=? AND role_note!=''
                 UNION ALL SELECT 1 FROM project_decisions_v2 WHERE project_id=? LIMIT 1""",
                 (project_id,project_id)).fetchone():
        db.execute("UPDATE projects SET rev=1 WHERE project_id=?", (project_id,))


@contextmanager
def write_store():
    with state.write_database() as db:
        tasks.upgrade_steps(db)
        for statement in SCHEMA + tasks.SCHEMA:
            db.execute(statement)
        ensure_migrated(db)
        yield db


@contextmanager
def _read_store():
    if state.panel_db().is_file() and not state.panel_db().is_symlink():
        with state.readonly(state.panel_db()) as db:
            if ("v3_candidates" in _tables(db)
                    and any(r["name"] == "scope_hash" for r in db.execute("PRAGMA table_info(v3_steps)"))):
                db.execute("BEGIN")
                yield db
                return
    with write_store():
        pass
    with state.readonly(state.panel_db()) as db:
        db.execute("BEGIN")
        yield db


def _registered(db, uid):
    return db.execute("SELECT * FROM project_threads WHERE thread_id=?", (uid,)).fetchone()


def _created_members(db, saved, *, project_id=None, actor=None):
    """Fill a missing assignment only from both ends of a native local creation."""
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            if actor:
                source = history.execute("""SELECT json_extract(item_json,'$.output') FROM thread_items
                    WHERE thread_id=? AND item_type='functionCallOutput'
                    AND json_extract(item_json,'$.namespace')='codex_app'
                    AND json_extract(item_json,'$.name')='create_thread'
                    ORDER BY rollout_ordinal LIMIT 1""", (actor,)).fetchone()
                match = re.match(r"<codex_delegation>\s*<source_thread_id>([0-9a-f-]{36})</source_thread_id>",
                                 source[0] if source and isinstance(source[0], str) else "")
                if not match:
                    return {}
                creator = _native(ids=[match[1]], saved=saved).get(match[1])
                project_id = _project_id(creator, saved) if creator else None
            if not _valid_project(project_id):
                return {}
            project = db.execute("SELECT coordinator_id,created FROM projects WHERE project_id=?",
                                 (project_id,)).fetchone()
            if not project or not project["coordinator_id"]:
                return {}
            owner = project["coordinator_id"]
            creator = _native(ids=[owner], saved=saved).get(owner)
            prior = _registered(db, owner)
            if (not creator or creator["archived"] or _project_id(creator, saved) != project_id
                    or prior and (prior["excluded"] or prior["project_id"] != project_id)):
                return {}
            redirects = _mapping(_mapping(saved, "app-server-project-id-by-legacy-project-id-by-host"), "local")
            receipts = {}
            for args, result, stamp in state.dispatch_receipts(history, owner, "create_thread"):
                uid, target = result.get("threadId"), _mapping(args, "target")
                pid = target.get("projectId")
                if (not isinstance(uid, str) or uid == owner or actor and uid != actor
                        or stamp < project["created"] * 1000 or result.get("hostId") != "local"
                        or target.get("type") != "project" or not _valid_project(pid)
                        or redirects.get(pid, pid) != project_id
                        or _mapping(target, "environment").get("type") != "local"):
                    continue
                receipts[uid] = (stamp, args["prompt"])
            if not receipts:
                return {}
            result = {}
            template = ("<codex_delegation>\n  <source_thread_id>" + owner +
                        "</source_thread_id>\n  <input>{}</input>\n</codex_delegation>")
            for uid, row in _native(ids=receipts, saved=saved).items():
                if (row.get("thread_source") != "agent_created_thread" or row["archived"]
                        or _project_id(row, saved) is not None):
                    continue
                stamp, prompt = receipts[uid]
                if history.execute("""SELECT 1 FROM thread_items WHERE thread_id=? AND created_at_ms>=?
                        AND item_type='functionCallOutput' AND json_extract(item_json,'$.namespace')='codex_app'
                        AND json_extract(item_json,'$.name')='create_thread'
                        AND json_extract(item_json,'$.output') IN (?,?) LIMIT 1""",
                        (uid, stamp, template.format(prompt), template.format(escape(prompt)))).fetchone():
                    result[uid] = dict(row, project_id=project_id, creation_only=True)
            return result
    except sqlite3.Error:
        return {}


def _project_membership(db, uid, native, saved):
    if not _main_thread(native) or native["archived"]:
        return None
    known = _project_id(native, saved)
    old = _registered(db, uid)
    if known is None and native.get("thread_source") == "agent_created_thread":
        known = _created_members(db, saved, actor=uid).get(uid, {}).get("project_id")
    if known is False or (old and known and known != old["project_id"]):
        return None
    # Missing native evidence must not resurrect a moved/unassigned v2 member.
    if known is None and old and old["project_id"].startswith("legacy:"):
        return old["project_id"]
    return known


def resolve_project_for_thread(thread_id):
    uid = state.uuid_text(thread_id)
    saved = _global_state()
    native = _native(ids=[uid], saved=saved).get(uid)
    if not _main_thread(native) or native["archived"]:
        return None
    with _read_store() as db:
        project_id = _project_membership(db, uid, native, saved)
        if not project_id:
            return None
        row = db.execute("SELECT name FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if row:
            return project_id, row["name"]
    name = _native_project_name(project_id, saved)
    with write_store() as db:
        _insert_project(db, project_id, name)
    return project_id, name


def _members(db, project_id):
    saved = _global_state()
    rows = db.execute("SELECT * FROM project_threads WHERE project_id=? ORDER BY rowid", (project_id,)).fetchall()
    native = _native(ids=[r["thread_id"] for r in rows if r["thread_id"]], project_id=project_id, saved=saved)
    native.update(_created_members(db, saved, project_id=project_id))
    native = {uid: r for uid, r in native.items() if _project_membership(db, uid, r, saved) == project_id}
    return rows, native


def list_project_native_threads(project_id):
    with _read_store() as db:
        return list(_members(db, project_id)[1].values())


def _actor_project(db, actor):
    actor = state.uuid_text(actor)
    saved = _global_state()
    native = _native(ids=[actor], saved=saved).get(actor)
    project_id = _project_membership(db, actor, native, saved)
    row = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not row:
        raise ValueError("当前聊天不属于可用的本地项目。")
    return row


def _project_for_key(db, key):
    if not isinstance(key, str) or not key:
        return None
    row = db.execute("SELECT * FROM projects WHERE view_key=?", (key,)).fetchone()
    if row:
        return row
    tables = _tables(db)
    if "directors" in tables:
        row = db.execute("""SELECT p.* FROM directors d JOIN migration_meta m ON m.key='director:'||d.id
                            JOIN projects p ON p.project_id=m.value WHERE d.view_key=?""", (key,)).fetchone()
        if row:
            return row
    return None


def _active_coordinator(project, rows, native):
    owner = project["coordinator_id"]
    return owner if owner in native and not any(r["thread_id"] == owner and r["excluded"] for r in rows) else None


def _defaults(project_id, thread_id):
    return {"project_id": project_id, "thread_id": thread_id, "pending_id": None, "alias": "", "role_note": "",
            "excluded": 0, "status": "ready", "summary": "", "turn_id": None, "updated": 0}


def _dispatch_history(owner, native, registered):
    """Collect verified dispatches without reading arbitrary tool results."""
    forwards, assignments, unstarted = {}, defaultdict(dict), {}
    created = {}
    if not owner:
        return forwards, assignments, unstarted, created
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            for tool in ("create_thread", "send_message_to_thread", "enqueue_task", "project_dispatch"):
                for args, result, sent_ms in state.dispatch_receipts(history, owner, tool):
                    target = result.get("threadId")
                    if target is not None and not isinstance(target, str):
                        continue
                    stamp = sent_ms / 1000
                    if target == owner or stamp <= 0:
                        continue
                    subject = state.task_excerpt(args["prompt"])
                    if tool == "create_thread":
                        pending = result.get("clientThreadId")
                        if not isinstance(pending, str) or not pending.strip() or len(pending) > 256:
                            pending = None
                        if target not in native:
                            bound = state.pending_binding(pending_id=pending) if pending else None
                            target = bound or target
                            if target and target not in native and target in _native(ids=[target]):
                                continue  # The now-visible native member is outside this project's scope.
                        if target not in native:
                            target = None
                        if not (target or pending) or (target and target == owner):
                            continue
                        if target in registered and registered[target]["excluded"]:
                            continue
                        if target and native[target].get("thread_source") != "agent_created_thread":
                            continue
                        key = target or pending
                        created.setdefault(key, (target, pending, stamp, subject or args.get("title") or ""))
                        if not target:
                            continue
                    elif target not in native or (target in registered and registered[target]["excluded"]):
                        continue
                    elif not args["prompt"].startswith(state.DISPATCH_PREFIX):
                        continue
                    if subject:
                        assignments[target][subject] = max(stamp, assignments[target].get(subject, 0))
                    started = stamp
                    if tool in ("enqueue_task", "project_dispatch"):
                        inbound = state.queued_turn(history, target, result["clientUserMessageId"])
                        if not inbound or not inbound["created_at_ms"]:
                            unstarted[target] = max(stamp, unstarted.get(target, 0))
                            continue
                        started = inbound["created_at_ms"] / 1000
                    previous = forwards.get(target)
                    if not previous or started > previous[0]:
                        forwards[target] = started, subject, stamp
    except sqlite3.Error:
        pass  # An older or temporarily unavailable host index has no verifiable dispatches.
    return forwards, assignments, unstarted, created


def _persist_dispatches(db, project_id, rows, forwards, created):
    registered = {r["thread_id"]: dict(r) for r in rows if r["thread_id"]}
    pending_rows = {r["pending_id"]: dict(r) for r in rows if r["pending_id"]}
    for uid, pending, stamp, subject in created.values():
        if uid and pending in pending_rows and pending_rows[pending]["thread_id"] is None:
            if uid in registered:
                db.execute("DELETE FROM project_threads WHERE project_id=? AND pending_id=?", (project_id,pending))
            else:
                db.execute("""UPDATE project_threads SET thread_id=?,status='running'
                              WHERE project_id=? AND pending_id=? AND thread_id IS NULL""", (uid,project_id,pending))
                registered[uid] = pending_rows[pending] | {"thread_id": uid, "status": "running"}
        if uid:
            db.execute("INSERT OR IGNORE INTO project_usage_start VALUES(?,?,0)", (project_id,uid))
        elif pending not in pending_rows:
            db.execute("""INSERT OR IGNORE INTO project_threads(project_id,pending_id,status,summary,updated)
                          VALUES(?,?,'preparing',?,?)""", (project_id,pending,subject,stamp))
    for uid, (started, subject, assigned) in forwards.items():
        old = registered.get(uid)
        if old and (old["excluded"] or old["status"] != "ready" and old["updated"] >= started):
            continue
        pending = created[uid][1] if uid in created else None
        db.execute("""INSERT INTO project_threads(project_id,thread_id,pending_id,status,summary,updated)
                   VALUES(?,?,?,'running',?,?) ON CONFLICT(thread_id) DO UPDATE SET
                   status='running',summary=excluded.summary,updated=excluded.updated,turn_id=NULL,
                   pending_id=coalesce(project_threads.pending_id,excluded.pending_id)
                   WHERE project_threads.project_id=excluded.project_id AND project_threads.excluded=0""",
                   (project_id,uid,pending,subject,started))
        start = 0 if uid in created else (min(assigned, old["updated"]) if old and old["status"] == "running"
                                        and old["updated"] else assigned)
        db.execute("INSERT OR IGNORE INTO project_usage_start VALUES(?,?,?)", (project_id,uid,start))


def _load_board(db, project_id):
    project = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not project:
        raise ValueError("未找到当前项目。")
    rows, native = _members(db, project_id)
    owner = _active_coordinator(project, rows, native)
    registered = {r["thread_id"]: r for r in rows if r["thread_id"]}
    forwards, assignments, unstarted, created = _dispatch_history(owner, native, registered)
    return project, rows, native, owner, forwards, assignments, unstarted, created


def _board(project_id, actor=None, *, refresh=True):
    with _read_store() as db:
        loaded = _load_board(db, project_id)
        _, rows, _, _, forwards, _, _, created = loaded
        by_id = {r["thread_id"]: r for r in rows if r["thread_id"]}
        by_pending = {r["pending_id"]: r for r in rows if r["pending_id"]}
    needs_update = any((not uid and pending not in by_pending)
                       or (uid and pending in by_pending and by_pending[pending]["thread_id"] is None)
                       for uid,pending,_,_ in created.values())
    needs_update |= any(uid not in by_id or by_id[uid]["status"] == "ready"
                        or by_id[uid]["updated"] < values[0] for uid,values in forwards.items())
    if refresh and needs_update:
        with write_store() as db:
            loaded = _load_board(db, project_id)
            _, rows, _, _, forwards, _, _, created = loaded
            _persist_dispatches(db, project_id, rows, forwards, created)
            loaded = _load_board(db, project_id)
    threads, native, owner, enrolled = _render_board(loaded, actor)
    with _read_store() as db:
        _display_steps(db, project_id, threads, owner)
    for row, turn in enrolled:
        if row["status"] == "ready":
            _display_enrolled(row, turn)
    return threads, native, owner


def _display_enrolled(row, turn):
    """Show an enrolled chat's own activity without creating a dispatch or a delivery event."""
    row["enrolled"] = True
    if row["queued_count"]:
        row.update(display_status="running", summary=f"原生队列 {row['queued_count']} 项")
    elif turn and turn["status"] == "inProgress":
        row.update(display_status="running", updated_at=_iso(turn["started_at"]),
                   summary=state.task_excerpt(turn["request"]) or "原串正在执行")
    elif turn and turn["delivered"]:
        answer = re.sub(r"\[([^\]]+)\]\((?:<[^>]+>|[^)]+)\)", r"\1", turn["final_answer"])
        row.update(display_status="completed", updated_at=_iso(turn["completed_at"]),
                   summary="原串交付 · " + state.reply_excerpt(answer))
    else:
        note = {"interrupted": "最近一轮已中断", "failed": "最近一轮执行失败",
                "completed": "最近一轮未见交付答复"}.get(turn["status"] if turn else None, "暂无可核实的任务")
        row["summary"] = "已纳入 · " + note


def _display_steps(db, pid, threads, owner):
    """A read-only overlay. Preserve v2 status and only claim completion with matching evidence."""
    active = {}
    current = {r["thread_id"]:r for r in threads if r["thread_id"] and not r["excluded"] and not r["is_coordinator"]}
    for step in tasks.steps(db,pid):
        if step["cancelled"] or step["actor"] != owner or step["target"] not in current:
            continue
        uid = step["target"]
        if (step["status"] in ("delivered","queued","prepared","unknown")
                and current[uid]["availability"] != "busy"):
            tasks.preview_delivery(db,step)
        if uid not in active or active[uid]["status"] == "accepted" or step["status"] == "waiting":
            active[uid] = step
    labels = {"check":"待核对交付条件","pending":"待前置步骤达标","ready":"待派工",
              "prepared":"待核实送达","unknown":"待核对回执","failed":"提交或执行失败，待处理",
              "rejected":"交付条件未满足","queued":"已入队","delivered":"已送达"}
    for row in threads:
        uid = row["thread_id"]
        if uid not in active or row["excluded"] or row["is_coordinator"]:
            continue
        step = active[uid]
        status = step["status"]
        row["native_status"] = row["status"]
        if status == "accepted":
            if row["status"] == "ready" and row["availability"] == "busy":
                row.update(status="running",display_status="running",summary="原串有新任务")
            elif row["status"] == "ready" and not row["queued_count"]:
                row.update(status="completed",display_status="completed",summary=step["delivery_summary"],
                           turn_id=step["worker_turn"])
            continue  # A newer native follow-up or queue takes priority.
        if row["status"] == "ready":
            row["status"] = "pending"
        if status == "waiting":
            row["status"] = "waiting"
        if row["status"] == "waiting" and status not in ("waiting","check"):
            row["status"] = "running"
        row["display_status"] = "waiting" if row["status"] == "waiting" else "running"
        row["display_reason"] = labels.get(status,"")
        if step.get("delivery_summary"):
            row["summary"] = step["delivery_summary"]
        elif not row["summary"] or status in ("prepared","ready","pending","unknown","queued"):
            row["summary"] = step["topic"]


def _render_board(loaded, actor):
    project, registered, native, owner, forwards, assignments, unstarted, _ = loaded
    project_id = project["project_id"]
    by_id = {r["thread_id"]: dict(r) for r in registered if r["thread_id"]}
    rows = [(by_id.get(uid) or _defaults(project_id,uid)) for uid in native]
    rows.extend(dict(r) for r in registered if not r["thread_id"])
    depths = state.queue_depths(list(native))
    threads = []
    enrolled = []
    for row, turn in state.observations(rows):
        uid = row["thread_id"]
        source = native.get(uid)
        forward = forwards.get(uid)
        if row["status"] == "archived":
            row["status"] = "ready"
        if forward and (row["status"] == "ready" or row["updated"] < forward[0]) and not row["excluded"]:
            row.update(status="running", summary=forward[1], updated=forward[0], turn_id=None)
        status, summary, stamp = state.observed(row, turn, source, forward)
        status, depth = state.queue_status(status,uid,turn,depths,unstarted)
        if row["status"] == "ready" and not forward and not assignments.get(uid):
            status = "ready"  # Personal activity in an unassigned chat is outside the three groups.
        if not uid:
            title = row["summary"] or "待创建讨论串"
        else:
            title = state.display_title(source, "未命名讨论串")
        entries = assignments.get(uid, {})
        recent = sorted(entries, key=entries.get, reverse=True)[:3]
        assignment = recent[0] if recent else ""
        if status == "queued" and assignment:
            summary = assignment
        if status in ("waiting", "review") and turn:
            summary = state.reply_excerpt(turn["final_answer"]) or summary
        shaped = {
            "availability":state.dispatch_availability(turn,depth),
            "display_status":state.display_status(status,turn,assigned=bool(row["status"] != "ready" or forward or assignment),
                                                  excluded=row["excluded"],is_coordinator=uid == owner),
            "thread_id": uid, "pending_id": row["pending_id"], "alias": row["alias"], "title": title,
            "display_name": row["alias"] or title, "role_note": row["role_note"], "role": row["role_note"],
            "is_coordinator": bool(uid and uid == owner), "excluded": bool(row["excluded"]),
            "status": status, "summary": summary, "queued_count": depth, "turn_id": row["turn_id"],
            "latest_assignment": assignment, "latest_assignment_at": _iso(entries[assignment]) if assignment else None,
            "updated_at": _iso(stamp or (source or {}).get("updated_at") or 0),
            "recent_dispatches": recent,
        }
        if uid and uid != owner and not row["excluded"]:
            shaped["status_turn_id"] = state.status_turn(status,turn,source,depth)
            # Project candidates only have defaults. A recorded membership survives without a dispatch.
            if owner and uid in by_id and status == "ready" and not assignment:
                enrolled.append((shaped, turn))
        threads.append(shaped)
    return threads, native, owner, enrolled


def _iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def build_board(project_id, actor):
    resolved = resolve_project_for_thread(actor)
    if not resolved or resolved[0] != project_id:
        raise ValueError("目标项目与当前聊天不匹配。")
    return _board(project_id, actor)[0]


def _decisions(db, project_id):
    return db.execute("""SELECT * FROM project_decisions_v2 WHERE project_id=?
                         ORDER BY position,created,id""", (project_id,)).fetchall()


def _context(actor=None, view_key=None, *, include_usage=False, details=True):
    if actor is not None:
        resolved = resolve_project_for_thread(actor)
        if not resolved:
            return {"paired": False, "current_role": "unassigned", "can_edit": False, "threads": []}
    elif not view_key:
        return {"paired": False, "current_role": "unassigned", "can_edit": False, "threads": []}
    with _read_store() as db:
        project = _actor_project(db, actor) if actor else _project_for_key(db, view_key)
        if not project:
            raise ValueError("未找到对应的项目空间。")
        project_id = project["project_id"]
        if actor and project_id != resolved[0]:
            raise ValueError("聊天的项目归属已变化，请重新打开项目空间。")
        if actor and view_key:
            key_project = _project_for_key(db, view_key)
            if not key_project or key_project["project_id"] != project_id:
                raise ValueError("配对码与当前聊天不匹配。")
    rows, native, owner = _board(project_id, actor, refresh=bool(actor) and details)
    if actor and actor not in native:
        raise ValueError("无法核实当前聊天仍属于该项目，请重试。")
    titles = {row["thread_id"]: row["display_name"] for row in rows if row["thread_id"]}
    current = next((row for row in rows if actor and row["thread_id"] == actor), None)
    role = "coordinator" if actor and actor == owner else ("worker" if current and not current["excluded"] and owner
                                                        else "unassigned")
    can_edit = bool(current and not current["excluded"])
    with _read_store() as db:
        project = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
        decisions = [{**dict(row), "updated_at": _iso(row["updated"]),
                      "source_title": titles.get(row["source_thread_id"], "来源讨论")}
                     for row in (_decisions(db,project_id) if details else ())]
        if include_usage:
            starts = dict(db.execute("SELECT thread_id,since FROM project_usage_start WHERE project_id=?", (project_id,)))
    collisions = detect_file_collisions(rows) if details else []
    audit = project_health_audit(rows, collisions) if details else {}
    result = {
        "paired": True, "project_id": project_id, "project_name": project["name"],
        "coordinator_id": owner, "coordinator_name": titles.get(owner), "current_role": role,
        "actor": actor, "actor_thread_id": actor, "can_edit": can_edit, "brief": project["brief"],
        "decisions": decisions, "rev": project["rev"], "view_key": project["view_key"], "threads": rows,
        "collisions": collisions, "audit": audit,
        "role": "director" if role == "coordinator" else role, "director_id": owner, "director_title": titles.get(owner),
    }
    if include_usage:
        sources = [(native[row["thread_id"]].get("rollout_path"), starts.get(row["thread_id"]) or None)
                   for row in rows if row["thread_id"] in native and not row["excluded"]
                   and (row["thread_id"] == owner or row["thread_id"] in starts)]
        try:
            result["usage"] = result["token_usage"] = usage_for_threads(sources)
        except (OSError, sqlite3.Error, ValueError):
            result["usage_error"] = "用量暂不可用，请稍后重试。"
    return result


def get_context(actor=None, view_key=None):
    return _context(actor, view_key)


def snapshot(actor=None, view_key=None, *, include_usage=False):
    result = _context(actor, view_key, include_usage=include_usage,details=False)
    result["workers"] = result["threads"]
    return result


def list_threads(actor, *, include_excluded=False):
    result = get_context(actor)
    if not result["paired"]:
        raise ValueError("当前聊天不属于可用的本地项目。")
    return [row for row in result["threads"] if include_excluded or not row["excluded"]]


def resolve_target(actor, target, *, allow_coordinator=False, include_excluded=False, context=None):
    context = context or _context(actor,details=False)
    if not context["paired"]:
        raise ValueError("当前聊天不属于可用的本地项目。")
    selector = state.normalize_text(target, 240)
    rows = context["threads"]
    try:
        uid = state.uuid_text(selector)
        matches = [row for row in rows if row["thread_id"] == uid]
    except ValueError:
        low = selector.lower()
        pool = [row for row in rows if row["thread_id"]]
        matches = [row for row in pool if row["alias"] and row["alias"].lower() == low]
        if not matches:
            matches = [row for row in pool if row["display_name"].lower() == low or row["title"].lower() == low]
        if not matches:
            matches = [row for row in pool if low in row["display_name"].lower() or low in row["title"].lower()]
    if not matches:
        raise ValueError(f"当前项目中未找到讨论串「{selector}」。")
    if len(matches) > 1:
        candidates = "、".join(f"{row['display_name']} ({row['thread_id']})" for row in matches[:5])
        raise ValueError(f"「{selector}」匹配到多个讨论串：{candidates}，请明确指定。")
    row = matches[0]
    if not include_excluded and row["excluded"]:
        raise ValueError("该讨论串已移出本项目协作。")
    if not allow_coordinator and row["thread_id"] == context["coordinator_id"]:
        raise ValueError("不能将协调者自身作为执行串目标。")
    return context, row


def read_thread_digest(actor, *, thread_id=None, target=None, all_threads=False, max_turns=None):
    result = _context(actor,details=False)
    if not result["paired"] or not result.get("can_edit"):
        raise ValueError("当前聊天不属于可用的本地项目。")
    selected_id = state.uuid_text(thread_id) if thread_id is not None else None
    if selected_id is None and target is not None:
        _, matched = resolve_target(actor, target, allow_coordinator=True, context=result)
        selected_id = matched["thread_id"]
    if max_turns is not None and (type(max_turns) is not int or not 1 <= max_turns <= 5):
        raise ValueError("回合数应在 1 至 5 之间。")
    rows = result["threads"]
    if selected_id:
        selected = next((row for row in rows if row["thread_id"] == selected_id), None)
        if not selected:
            raise ValueError("目标对话不属于当前活动项目，已拒绝读取。")
        if selected["excluded"]:
            raise ValueError("目标对话已移出协作，请恢复协作后读取。")
        rows = [selected]
        count = 3 if max_turns is None else max_turns
    else:
        rows = [row for row in rows if row["thread_id"] and not row["excluded"]
                and (all_threads or row["status"] in ("waiting", "blocked", "review", "running"))]
        count = 1 if max_turns is None else min(max_turns, 3)
    clean = [{k: row[k] for k in ("thread_id","alias","title","display_name","role_note","status","recent_dispatches")}
             | {"turns": []} for row in rows]
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as db:
            db.execute("BEGIN")
            for row in clean:
                row["turns"] = state._digest_turns(db,row["thread_id"],count,400 if selected_id else 240,800 if selected_id else 400)
    except sqlite3.Error:
        pass
    return {"project_id": result["project_id"], "coordinator_id": result["coordinator_id"], "threads": clean}


def _verified_members(db, actor):
    project, rows, native, _ = _require_writer(db, actor)
    pid = project["project_id"]
    if not _valid_project(pid):
        raise ValueError("旧记录缺少可核验的原生项目归属。")
    return pid, native.keys() - {r["thread_id"] for r in rows if r["excluded"]}


def project_summary(actor):
    ctx = resolve_hook_context(actor)
    if not ctx:
        return {"paired": False}
    return {k: v for k,v in ctx.items() if k != "view_key"} | {
        "paired": True, "direct_report": False, "immediate_handoff": False,
        "report_mode": "next_prompt", "handoff_mode": "next_prompt"}


def plan_step(actor, *, task_id, step_id, target, topic, scope, version=1, depends_on=(),
              condition="", authorization_turn_id=None):
    _, row = resolve_target(actor, target)
    with write_store() as db:
        pid, members = _verified_members(db,actor)
        uid = row["thread_id"]
        if not uid or uid == actor or uid not in members:
            raise ValueError("目标不属于当前项目。")
        auth = tasks.active_turn(actor,authorization_turn_id)
        step = tasks.register(db,pid,actor,auth,uid,task_id,step_id,version,topic,scope,depends_on,condition)
        return {"task_id":task_id, "version":version, "step_id":step_id, "thread_id":uid,
                "status":tasks.step_state(db,step)}


def change_task(actor, *, task_id, version, action, authorization_turn_id=None):
    """Existing native submissions are immutable here, including after cancellation."""
    with write_store() as db:
        pid, members = _verified_members(db,actor)
        auth = tasks.active_turn(actor,authorization_turn_id)
        task = tasks.current(db,pid,task_id,version,allow_cancelled=True)
        if action not in ("cancel","resume","revise") or (task["cancelled"] and action == "revise"):
            raise ValueError("需指定取消、恢复或修订。")
        if action == "resume" and not task["cancelled"]:
            raise ValueError("只能恢复已取消的任务。")
        tasks.reconcile(db,pid,members,task_id=task_id)
        if action == "revise":
            version += 1  # A revised plan has no inherited submissions or satisfied conditions.
        db.execute("""UPDATE v3_tasks SET version=?,cancelled=?,actor=?,auth_turn=?
                   WHERE project_id=? AND task_id=?""", (version,int(action == "cancel"),actor,auth,pid,task_id))
        sent = [dict(r) for r in db.execute("""SELECT version,step_id,attempt_id,outcome FROM v3_attempts
                     WHERE project_id=? AND task_id=? AND outcome!='failed'""",(pid,task_id))]
        return {"task_id":task_id, "version":version, "cancelled":action=="cancel",
                "native_submissions_unchanged":sent}


def task_status(actor, *, task_id):
    with _read_store() as db:
        pid, members = _verified_members(db,actor)
        row = db.execute("SELECT version,cancelled FROM v3_tasks WHERE project_id=? AND task_id=?",
                         (pid,tasks.token(task_id))).fetchone()
        if not row:
            raise ValueError("当前项目没有该任务。")
        return {"task_id":task_id, **dict(row),
                "steps":[s for s in tasks.steps(db,pid,task_id) if s["target"] in members]}


def reconcile_dispatch(actor, *, task_id=None, attempt_id=None):
    """After a timeout, re-read a native queue entry by client ID without submitting."""
    if attempt_id:
        import native_queue
        with _read_store() as db:
            pid, members = _verified_members(db,actor)
            attempt = db.execute("""SELECT * FROM v3_attempts WHERE attempt_id=? AND project_id=?
                    AND kind='queue' AND outcome IN ('unknown','prepared')""",(attempt_id,pid)).fetchone()
        if (attempt and attempt["target"] in members and attempt["actor"] == actor and
                (task_id is None or task_id == attempt["task_id"])):
            try:
                receipt = native_queue.submit(None,attempt["target"],attempt["client_id"],None)
            except (ValueError,KeyError,TypeError,OSError):
                receipt = None
            if (isinstance(receipt,dict) and receipt.get("clientUserMessageId") == attempt["client_id"]
                    and receipt.get("threadId",attempt["target"]) == attempt["target"] and receipt.get("id")):
                with write_store() as db:
                    project, current_members = _verified_members(db,actor)
                    if project == pid and attempt["target"] in current_members:
                        tasks.attempt_result(db,attempt_id,"queued",queue_id=receipt["id"],
                                             client_id=attempt["client_id"])
    with write_store() as db:
        pid, members = _verified_members(db,actor)
        ok = tasks.reconcile(db,pid,members,task_id=task_id,attempt_id=attempt_id)
        records = [dict(r) for r in db.execute("""SELECT task_id,step_id,version,target,attempt_id,outcome,
                   queue_id,client_id,worker_turn FROM v3_attempts WHERE project_id=? AND
                   (? IS NULL OR task_id=?) AND (? IS NULL OR attempt_id=?) ORDER BY rowid DESC LIMIT 50""",
                   (pid,task_id,task_id,attempt_id,attempt_id)) if r["target"] in members]
        return {"verified_history":ok, "attempts":records}


def _idle(target, row=None):
    # Pending plans in the plugin are not evidence of a busy *native* worker.
    if row and (row.get("queued_count") != 0 or
                row.get("native_status",row["status"]) in ("unconfirmed","preparing","queued","running","pending")):
        return False
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            turn = state.latest_turn(history,target)
        depths = state.queue_depths([target])
        depth = None if depths is None else depths.get(target,0)
        return state.dispatch_availability(turn,depth) == "idle"
    except sqlite3.Error:
        return False


def prepare_dispatch(actor, *, target, topic, prompt, force_queue=False, task_id=None,
                     step_id="main", version=1, depends_on=(), condition="", authorization_turn_id=None,
                     decision_ids=None, retry=False):
    import native_queue

    context, row = resolve_target(actor, target)
    uid = row["thread_id"]
    clean_topic, clean_prompt = state.normalize_text(topic,120), state.label(prompt,50000)
    with write_store() as db:
        pid, members = _verified_members(db,actor)
        if not uid or uid == actor or uid not in members or pid != context["project_id"]:
            raise ValueError("只可向本项目参与协作的执行串派工。")
        auth = tasks.active_turn(actor,authorization_turn_id)
        if task_id is None:
            task_id = str(uuid5(UUID(auth),json.dumps([pid,uid,clean_topic,clean_prompt],ensure_ascii=False)))
        old = db.execute("SELECT * FROM v3_steps WHERE " + tasks.STEP,(pid,task_id,version,step_id)).fetchone()
        if old and old["scope_hash"] is None:
            raise ValueError("旧步骤未保留可核实的完整委托范围，请修订任务版本后再派工。")
        if old and (old["target"] != uid or old["topic"] != clean_topic
                    or old["scope_hash"] != tasks.digest(clean_prompt)
                    or (condition and old["condition"] != condition)
                    or (depends_on and sorted(depends_on) != json.loads(old["requires"]))):
            raise ValueError("步骤与登记的委托范围不一致，请先修订。")
        if old and old["actor"] != actor:
            raise ValueError("协调者已经切换，需重新核对授权。")
        if old:
            tasks.current(db,pid,task_id,version)
        step = old or tasks.register(db,pid,actor,auth,uid,task_id,step_id,version,clean_topic,
                                     clean_prompt,depends_on,condition)
        tasks.reconcile(db,pid,members,task_id=task_id)
        tasks.reconcile(db,pid,members,target=uid)
        busy = force_queue or not _idle(uid,row) or db.execute("""SELECT 1 FROM v3_attempts a
            WHERE project_id=? AND target=? AND outcome IN ('prepared','unknown','queued','delivered')
            AND NOT EXISTS(SELECT 1 FROM v3_events e WHERE e.attempt_id=a.attempt_id) LIMIT 1""",
            (pid,uid)).fetchone()
        sync, items = _sync_payload(db,pid,uid,decision_ids=decision_ids)
        result = {"threadId":uid,"thread_id":uid,"hostId":"local","display_name":row["display_name"],
                  "topic":clean_topic,"task_id":task_id,"version":version,"step_id":step_id}
        attempt, previous = tasks.reserve(db,step,actor,auth,"queue" if busy else "direct",retry)
        if not attempt:
            if not previous:
                return result | {"action":"pending","status":"pending","reason":"等待前置步骤交付达标"}
            return result | {"action":"duplicate","attempt_id":previous["attempt_id"],
                             "status":previous["outcome"],"queuedSubmissionId":previous["queue_id"]}
        parts = [f"{state.DISPATCH_PREFIX}{clean_topic}", f"派工编号 {attempt}"]
        if sync:
            parts.append(sync)
        parts.extend((clean_prompt,"回复开头简报结论或需要用户决定的问题。",
                      f"[← 返回协调者](codex://threads/{actor})"))
        formatted = "\n\n".join(parts)
        client = str(uuid5(UUID(auth),uid+"\n"+formatted))
        db.execute("""UPDATE v3_attempts SET client_id=?,prompt_hash=?,sync_items=? WHERE attempt_id=?""",
                   (client,tasks.digest(formatted),json.dumps(items),attempt))
        result.update(attempt_id=attempt,synced_context=bool(sync))
    if not busy:
        return result | {"action":"send_direct","formatted_prompt":formatted}
    # Only a host-managed queue adapter may submit. The old CLI subprocess is not a 3.0 transport.
    try:
        with _read_store() as db:
            check_submission(actor,attempt,db=db)
        queued = native_queue.enqueue(actor,uid,formatted,synced=True,client_id=client)
        if (not isinstance(queued,dict) or queued.get("clientUserMessageId") != client
                or queued.get("threadId") != uid or not queued.get("queuedSubmissionId")):
            raise ValueError("缺少与当前派工匹配的队列凭据。")
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        failed = getattr(error,"not_submitted",False)
        with write_store() as db:
            tasks.attempt_result(db,attempt,"failed" if failed else "unknown")
        return result | {"action":"pending" if failed else "unknown","status":"failed" if failed else "unknown",
                         "reason":"未提交，待派工" if failed else "入队结果待核对，请勿重发"}
    with write_store() as db:
        tasks.attempt_result(db,attempt,"queued",queue_id=queued["queuedSubmissionId"],client_id=client)
    return result | {"action":"queued","clientUserMessageId":client,
                     "queuedSubmissionId":queued["queuedSubmissionId"],"status":"queued",
                     "formatted_prompt":parts[0]}


def check_submission(actor, attempt_id, *, db=None):
    if db is None:
        with _read_store() as reader:
            return check_submission(actor,attempt_id,db=reader)
    pid, members = _verified_members(db,actor)
    attempt = db.execute("SELECT * FROM v3_attempts WHERE project_id=? AND attempt_id=?",
                         (pid,attempt_id)).fetchone()
    if not attempt or attempt["actor"] != actor or attempt["outcome"] != "prepared" or attempt["target"] not in members:
        raise ValueError("提交资格已失效。")
    tasks.current(db,pid,attempt["task_id"],attempt["version"])
    tasks.active_turn(actor,attempt["auth_turn"])
    if attempt["kind"] == "direct" and not _idle(attempt["target"]):
        raise ValueError("目标忙闲或排队状态已变化，不能直发。")
    return {"thread_id":attempt["target"],"client_id":attempt["client_id"],"kind":attempt["kind"]}


def _revise(db, project_id, kind, key, summary, now):
    db.execute("UPDATE projects SET rev=rev+1,updated=? WHERE project_id=?", (now,project_id))
    rev = db.execute("SELECT rev FROM projects WHERE project_id=?", (project_id,)).fetchone()["rev"]
    db.execute("INSERT INTO project_sync_log VALUES(?,?,?,?,?,?)", (project_id,rev,kind,key,summary,now))
    db.execute("""INSERT OR REPLACE INTO v3_changes VALUES(?,?,?,?,?)""",
               (project_id,kind.partition("_")[0],key,rev,summary))
    db.execute("DELETE FROM project_sync_log WHERE project_id=? AND rev<=?", (project_id,rev-MAX_SYNC_LOG))


def _require_writer(db, actor, *, panel=False):
    project = _actor_project(db, actor)
    rows, native = _members(db, project["project_id"])
    own = _registered(db, actor)
    if own and own["excluded"]:
        raise ValueError("当前聊天已移出协作。")
    owner = _active_coordinator(project, rows, native)
    if not panel and owner != actor:
        raise ValueError("只有当前项目协调者可以操作。")
    return project, rows, native, owner


MANAGEMENT_KEYS = {"thread_id", "alias", "role_note", "excluded", "set_coordinator", "status", "expected_turn_id"}


def manage_threads(actor, *, updates, panel=False, allow_switch=False):
    actor = state.uuid_text(actor)
    updates = [updates] if isinstance(updates, dict) else updates
    if (not isinstance(updates, list) or not updates or any(
            not isinstance(item, dict) or not {"thread_id"} < item.keys()
            or item.keys() - MANAGEMENT_KEYS for item in updates)):
        raise ValueError("需提供有效的线程治理操作。")
    if sum(item.get("set_coordinator") is True for item in updates) > 1:
        raise ValueError("每次只能指定一个协调者。")
    resolved = resolve_project_for_thread(actor)
    if not resolved:
        raise ValueError("当前聊天不属于可用的本地项目。")
    with write_store() as db:
        project, rows, native, owner = _require_writer(db, actor, panel=True)
        project_id = project["project_id"]
        if project_id != resolved[0] or actor not in native:
            raise ValueError("聊天的项目归属已变化，请重新核实后再登记。")
        if not panel and owner != actor:
            explicit_self = len(updates) == 1 and updates[0] == {"thread_id": actor, "set_coordinator": True}
            if not explicit_self or (owner and not allow_switch):
                raise ValueError("只有当前项目协调者可以操作。")
        registered = {row["thread_id"]: row for row in rows if row["thread_id"]}
        forwards, _, unstarted, created = _dispatch_history(owner, native, registered)
        if forwards or created:
            _persist_dispatches(db, project_id, rows, forwards, created)
        for item in updates:
            target = state.uuid_text(item["thread_id"])
            if target not in native:
                # Store candidate metadata only. Native unarchive still requires a host action.
                candidate = _native(ids=[target]).get(target)
                prior = _registered(db,target)
                if (panel or owner != actor or not candidate or not candidate["archived"]
                        or item.keys()-{"thread_id","alias","role_note","excluded"}
                        or _project_id(candidate,_global_state()) != project_id
                        or prior and prior["project_id"] != project_id):
                    raise ValueError("只能治理当前项目内的本地主聊天。")
                tasks.active_turn(actor)
                old = prior or _defaults(project_id,target)
                _manage_one(db,project_id,owner,{target:candidate},old,item,unstarted)
                continue
            old = _registered(db, target) or _defaults(project_id, target)
            _manage_one(db, project_id, owner, native, old, item, unstarted)
            if item.get("set_coordinator") is True:
                owner = target
    return get_context(actor)


def _manage_one(db, project_id, owner, native, old, item, unstarted):
    uid = old["thread_id"]
    now = time.time()
    alias = state.normalize_text(item["alias"], MAX_ALIAS_LEN, allow_empty=True) if "alias" in item else old["alias"]
    role = state.normalize_text(item["role_note"], MAX_ROLE_LEN, allow_empty=True) if "role_note" in item else old["role_note"]
    excluded = item.get("excluded", bool(old["excluded"]))
    switch = item.get("set_coordinator", False)
    if switch and native[uid].get("creation_only"):
        raise ValueError("当前仅能核实执行串的创建归属，需原生项目登记后才能切换协调者。")
    if type(excluded) is not bool or type(switch) is not bool:
        raise ValueError("协作与协调者选项必须为布尔值。")
    if excluded and (switch or owner == uid):
        raise ValueError("请先切换协调者，再将原协调者移出协作。")
    if old["excluded"] and switch:
        raise ValueError("请先恢复该聊天的协作资格，再设为协调者。")
    if "status" in item and excluded:
        raise ValueError("请先恢复该聊天的协作资格，再修改任务状态。")
    if "expected_turn_id" in item and "status" not in item:
        raise ValueError("只有修改任务状态时可指定回合。")
    db.execute("""INSERT INTO project_threads(project_id,thread_id,alias,role_note,excluded,updated)
                  VALUES(?,?,?,?,?,0) ON CONFLICT(thread_id) DO UPDATE SET
                  alias=excluded.alias,role_note=excluded.role_note,excluded=excluded.excluded""",
               (project_id,uid,alias,role,int(excluded)))
    title = alias or state.display_title(native[uid], "未命名讨论串")
    if alias != old["alias"] or role != old["role_note"]:
        previous = old["alias"] or state.display_title(native[uid], "未命名讨论串")
        name = title if previous == title else f"{previous}（现称 {title}）"
        _revise(db,project_id,"role",uid,f"{name}：{role or '未设分工'}",now)
    if excluded != bool(old["excluded"]):
        verb = "已移出协作" if excluded else f"已恢复协作（{role or '未设分工'}）"
        _revise(db,project_id,"membership",uid,f"{title}{verb}",now)
    if switch and owner != uid:
        db.execute("UPDATE projects SET coordinator_id=?,updated=? WHERE project_id=?", (uid,now,project_id))
        db.execute("INSERT OR IGNORE INTO project_usage_start VALUES(?,?,0)", (project_id,uid))
    if "status" in item:
        if owner == uid or switch:
            raise ValueError("不能标记协调者的任务状态。")
        _mark_status(db, project_id, uid, old, native[uid], item["status"], item.get("expected_turn_id"), unstarted)


def _mark_status(db, project_id, target, row, native, status, expected_turn_id, unstarted):
    if status not in ("completed", "review"):
        raise ValueError("只能标记已完成或重新打开。")
    if expected_turn_id is not None:
        state.uuid_text(expected_turn_id)
    depth = state.queue_depths([target])
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            turn = state.latest_turn(history, target)
    except sqlite3.Error:
        turn = None
    if not turn or (expected_turn_id and expected_turn_id != turn["turn_id"]):
        raise ValueError("原串回合已变化或暂不可用，请刷新后再操作。")
    actual, summary, _ = state.observed(row,turn,native)
    actual, depth = state.queue_status(actual,target,turn,depth,unstarted)
    status_turn = state.status_turn(actual,turn,native,depth)
    if not status_turn:
        raise ValueError("只可在原串答复且没有排队任务时标记状态。")
    if status != actual:
        db.execute("""UPDATE project_threads SET status=?,summary=?,turn_id=?,updated=?
                      WHERE project_id=? AND thread_id=?""",
                   (status,summary,status_turn,time.time(),project_id,target))


def _decision_values(item, old, native):
    if not isinstance(item, dict) or item.keys() - {"id", "content", "source_thread_id"}:
        raise ValueError("已确认决定的字段无效。")
    content = state.normalize_text(item.get("content"), MAX_DECISION_LEN)
    source = item.get("source_thread_id", old["source_thread_id"] if old else None)
    if source is not None:
        state.uuid_text(source)
        if source not in native and (not old or source != old["source_thread_id"]):
            raise ValueError("决定来源必须来自当前项目的本地聊天。")
    return content, source


def _write_decisions(db, project_id, operations, native, now):
    if not isinstance(operations, dict) or operations.keys() - {"delete_ids", "upsert", "replace_all"}:
        raise ValueError("已确认决定的操作无效。")
    replace = "replace_all" in operations
    if replace and operations.keys() != {"replace_all"}:
        raise ValueError("整表保存不能与单条增删操作混用。")
    existing_rows = _decisions(db, project_id)
    existing = {row["id"]: row for row in existing_rows}
    entries = operations.get("replace_all" if replace else "upsert", [])
    deletions = operations.get("delete_ids", [])
    if not isinstance(entries, list) or not isinstance(deletions, list):
        raise ValueError("决定列表格式无效。")
    delete_ids = {state.decision_id_text(did) for did in deletions}
    if delete_ids - existing.keys():
        raise ValueError("未找到要删除的决定。")
    changes = {}
    next_position = max((row["position"] for row in existing_rows), default=-1) + 1
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError("决定内容格式无效。")
        did = entry.get("id")
        if did is not None:
            state.decision_id_text(did)
            if did not in existing or did in changes or did in delete_ids:
                raise ValueError("决定标识无效、重复或已删除。")
        else:
            did = secrets.token_hex(4)
            while did in changes or db.execute("SELECT 1 FROM project_decisions_v2 WHERE id=?", (did,)).fetchone():
                did = secrets.token_hex(4)
        old = existing.get(did)
        content, source = _decision_values(entry, old, native)
        position = index if replace else (old["position"] if old else next_position + index)
        changes[did] = (content,source,position)
    if replace:
        delete_ids = existing.keys() - changes.keys()
    resulting = (existing.keys() | changes.keys()) - delete_ids
    if len(resulting) > MAX_DECISIONS and (replace or len(resulting) >= len(existing)):
        raise ValueError(f"最多保留 {MAX_DECISIONS} 条已确认决定。")
    for did, old in existing.items():
        if did not in delete_ids:
            continue
        db.execute("DELETE FROM project_decisions_v2 WHERE project_id=? AND id=?", (project_id,did))
        _revise(db,project_id,"decision_delete",did,f"原决定「{old['content'][:80]}」已废止",now)
    for did, (content,source,position) in changes.items():
        old = existing.get(did)
        if old and (content,source,position) == (old["content"],old["source_thread_id"],old["position"]):
            continue
        if old:
            db.execute("""UPDATE project_decisions_v2 SET content=?,source_thread_id=?,position=?,updated=?
                          WHERE project_id=? AND id=?""", (content,source,position,now,project_id,did))
        else:
            db.execute("INSERT INTO project_decisions_v2 VALUES(?,?,?,?,?,?,?)",
                       (did,project_id,content,source,position,now,now))
        _revise(db,project_id,"decision",did,f"已确认决定：{content}",now)


def update_memory(actor, *, brief=None, decisions=None, panel=False, expected_rev=None):
    actor = state.uuid_text(actor)
    if not resolve_project_for_thread(actor):
        raise ValueError("当前聊天不属于可用的本地项目。")
    with write_store() as db:
        project, _, native, _ = _require_writer(db, actor, panel=panel)
        project_id = project["project_id"]
        if expected_rev is not None and (type(expected_rev) is not int or expected_rev != project["rev"]):
            raise ValueError("项目资料已更新，请刷新后合并本次编辑。")
        now = time.time()
        if brief is not None:
            brief = state.normalize_text(brief, MAX_BRIEF_LEN, allow_empty=True)
            if brief != project["brief"]:
                db.execute("UPDATE projects SET brief=? WHERE project_id=?", (brief,project_id))
                _revise(db,project_id,"brief","brief",f"项目背景：{brief}" if brief else "原项目背景已清空",now)
        if decisions is not None:
            _write_decisions(db, project_id, decisions, native, now)
    return get_context(actor)


def require_dispatch_target(actor, thread_id, *, db=None):
    actor, target = state.uuid_text(actor), state.uuid_text(thread_id)
    if db is None:
        with _read_store() as reader:
            return require_dispatch_target(actor, target, db=reader)
    project, _, native, _ = _require_writer(db, actor)
    row = _registered(db, target)
    if target == actor or target not in native or (row and row["excluded"]):
        raise ValueError("只能向本项目内未归档且参与协作的执行串派工。")
    return dict(row) if row else _defaults(project["project_id"], target)


def record_queued(actor, thread_id, prompt, queued_at, *, db=None):
    if db is None:
        with write_store() as writer:
            return record_queued(actor, thread_id, prompt, queued_at, db=writer)
    row = require_dispatch_target(actor, thread_id, db=db)
    project_id = row["project_id"]
    subject = state.task_excerpt(prompt)
    db.execute("INSERT OR IGNORE INTO project_usage_start VALUES(?,?,?)", (project_id,thread_id,queued_at))
    db.execute("""INSERT INTO project_threads(project_id,thread_id,status,summary,updated)
                  VALUES(?,?,'running',?,?) ON CONFLICT(thread_id) DO UPDATE SET status='running',
                  summary=excluded.summary,updated=excluded.updated,turn_id=NULL
                  WHERE project_threads.status='ready'""", (project_id,thread_id,subject,queued_at))


def _hook_context(db, actor, project_id):
    project = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    saved = _global_state()
    owner = project["coordinator_id"]
    native = _native(ids=[owner] if owner and owner != actor else [], saved=saved)
    owner_row = _registered(db, owner) if owner else None
    current = _registered(db, actor)
    if owner and owner != actor and (_project_membership(db, owner, native.get(owner), saved) != project_id
                                     or (owner_row and owner_row["excluded"])):
        owner = None
    excluded = bool(current and current["excluded"])
    role = "coordinator" if owner == actor and not excluded else ("worker" if owner and not excluded else "unassigned")
    return {"project_id": project_id, "project_name": project["name"], "coordinator_id": owner,
            "thread_id": actor, "current_role": role, "role": role, "excluded": excluded,
            "rev": project["rev"], "view_key": project["view_key"]}


def resolve_hook_context(actor):
    actor = state.uuid_text(actor)
    resolved = resolve_project_for_thread(actor)
    if not resolved:
        return None
    with _read_store() as db:
        return _hook_context(db, actor, resolved[0])


STATUS_LABELS = {"waiting": "等你回复", "blocked": "受阻", "running": "进行中", "queued": "排队中",
                 "preparing": "准备中", "pending": "待开始", "unconfirmed": "状态待确认",
                 "review": "已回复", "completed": "已完成", "ready": "未派工"}


def _candidate_sources(db, pid):
    saved = _global_state()
    old = {row["thread_id"]:row for row in db.execute(
        "SELECT * FROM project_threads WHERE project_id=? AND thread_id IS NOT NULL",(pid,))}
    native = _native(ids=old,project_id=pid,saved=saved)
    native.update(_created_members(db, saved, project_id=pid))
    rows = {}
    legacy_roles = "worker_roles" in _tables(db)
    unknown = 0
    for uid, item in native.items():
        if not _main_thread(item):
            continue
        registered = old.get(uid) or _registered(db,uid)
        if (_project_id(item,saved) != pid or
                registered and registered["project_id"] != pid):
            unknown += 1
            continue
        prior = registered or _defaults(pid,uid)
        title = prior["alias"] or state.display_title(item,"")
        role, summary = prior["role_note"], prior["summary"]
        if not registered and legacy_roles:
            legacy = db.execute("""SELECT role FROM worker_roles r JOIN migration_meta m
                                ON m.key='director:'||r.director WHERE r.thread_id=? AND m.value=?
                                ORDER BY r.updated DESC LIMIT 1""",(uid,pid)).fetchone()
            role = legacy[0] if legacy else ""
        fingerprint = tasks.digest(json.dumps([title,role,summary,prior["excluded"],item["archived"],
                                                item.get("updated_at")],ensure_ascii=False))
        rows[uid] = (fingerprint,int(item["archived"]),prior["excluded"],title,role,summary[:180])
    return rows, unknown + len(old.keys()-native.keys())


def migrate_candidates(actor, *, limit=50):
    """One committed batch. Recompute missing IDs on resume so concurrent additions cannot be skipped."""
    with write_store() as db:
        pid, _ = _verified_members(db,actor)
        sources, unknown = _candidate_sources(db,pid)
        if actor not in sources:
            raise ValueError("无法核验当前项目。")
        sources.pop(actor)
        before = dict(db.execute("SELECT thread_id,fingerprint FROM v3_candidates WHERE project_id=?",(pid,)))
        changed = sorted(uid for uid,row in sources.items() if before.get(uid) != row[0])
        batch = changed[:tasks.page_size(limit)]
        for uid in batch:
            fp,archived,excluded,title,role,summary = sources[uid]
            if not summary and not role:
                try:
                    with state.readonly(state.home() / "thread_history_1.sqlite") as history:
                        turn = state.latest_turn(history,uid)
                    if turn:
                        summary = state.reply_excerpt(turn["final_answer"]) or state.task_excerpt(turn["request"] or "")
                except sqlite3.Error:
                    pass
            assessment = "role" if role else "review" if title or summary else "insufficient"
            db.execute("""INSERT INTO v3_candidates VALUES(?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(project_id,thread_id) DO UPDATE SET fingerprint=excluded.fingerprint,
                       archived=excluded.archived,title=excluded.title,role=excluded.role,
                       summary=excluded.summary,assessment=excluded.assessment""",
                       (pid,uid,fp,archived,excluded,title,role,summary[:180],assessment))
        remaining = len(changed)-len(batch)
        if not remaining:
            db.execute("INSERT OR IGNORE INTO migration_meta VALUES(?,?)",("v3:"+pid,"ready"))
        return {"processed":len(batch),"remaining":remaining,"unknown":unknown,"total":len(sources)}


def _initialize_candidates(actor):
    result = migrate_candidates(actor)
    # Live chats may continue changing during a large import. Do not stall this prompt.
    batches = (result["remaining"]+49)//50
    for _ in range(batches):
        if not result["remaining"]:
            break
        result = migrate_candidates(actor)
    return result


def candidate_page(actor, *, query="", cursor="", limit=12, include_archived=True, include_excluded=True):
    limit = tasks.page_size(limit)
    migration = _initialize_candidates(actor)
    with _read_store() as db:
        pid, _ = _verified_members(db,actor)
        sources, _ = _candidate_sources(db,pid)
        query = state.normalize_text(query,240,allow_empty=True).casefold()
        rows = []
        for item in db.execute("SELECT * FROM v3_candidates WHERE project_id=? ORDER BY thread_id",(pid,)):
            uid = item["thread_id"]
            if uid == actor or uid not in sources or sources[uid][0] != item["fingerprint"]:
                continue
            excluded = bool(sources[uid][2])
            if (item["archived"] and not include_archived) or (excluded and not include_excluded):
                continue
            searchable = [uid,item["title"].casefold(),item["role"].casefold(),item["summary"].casefold()]
            if query and not any(query in part for part in searchable):
                continue
            rows.append({"thread_id":uid,"display_name":item["title"] or "未命名讨论串",
                         "role_note":item["role"], "summary":item["summary"],
                         "archived":bool(item["archived"]), "excluded":excluded,
                         "was_excluded":bool(item["was_excluded"]), "assessment":item["assessment"]})
    if query:
        rows.sort(key=lambda r: (query not in (r["thread_id"],r["display_name"].casefold()),
                                 query not in r["role_note"].casefold(),r["archived"] or r["excluded"]))
    if cursor:
        start = next((i+1 for i,r in enumerate(rows) if r["thread_id"] == cursor),None)
        if start is None:
            raise ValueError("候选名单已变化，请从头查询。")
        rows = rows[start:]
    return {"threads":rows[:limit], "has_more":len(rows)>limit,
            "next_cursor":rows[limit-1]["thread_id"] if len(rows)>limit else None,
            "unknown":migration["unknown"]}


def coordinator_roster_hint(actor):
    context = resolve_hook_context(actor)
    if not context or context["current_role"] != "coordinator":
        return ""
    pid = context["project_id"]
    with _read_store() as db:
        first = not db.execute("SELECT 1 FROM migration_meta WHERE key=?",("v3:"+pid,)).fetchone()
    if first and _valid_project(pid):
        summary = _initialize_candidates(actor)
        return (f"首次整理：本项目 {summary['total']} 个旧串，另有 {summary['unknown']} 条归属待核对。"
                "用 project_list_threads(include_archived=true,include_excluded=true) 分页评估，"
                "保留已有分工，补缺后再按价值恢复协作。归档候选待实际派工才按授权恢复。")
    return f"项目资料版本 {context['rev']}。按点名或职责用 project_list_threads(query=关键词) 选串。"


def decision_page(actor, *, after=0, limit=10):
    limit = tasks.page_size(limit)
    with _read_store() as db:
        project = _actor_project(db,actor)
        pid, rev = project["project_id"], project["rev"]
        if type(after) is not int or after < 0 or after > rev:
            raise ValueError("项目版本无效。")
        own = _registered(db,actor)
        if own and own["excluded"]:
            raise ValueError("当前聊天已移出协作。")
        start = db.execute("SELECT min(rev) FROM project_sync_log WHERE project_id=?",(pid,)).fetchone()[0]
        if after < rev and (not start or after+1 < start):
            return {"reset":True,"rev":rev,"decisions":[dict(r) for r in _decisions(db,pid)],
                    "next_cursor":rev,"has_more":False}
        rows = db.execute("""SELECT rev,kind,item_key AS id,summary FROM project_sync_log
                           WHERE project_id=? AND rev>? AND kind IN ('decision','decision_delete')
                           ORDER BY rev LIMIT ?""",(pid,after,limit+1)).fetchall()
        return {"reset":False,"rev":rev,"decisions":[dict(r) for r in rows[:limit]],
                "next_cursor":rows[limit-1]["rev"] if len(rows)>limit else rev,"has_more":len(rows)>limit}


def _seen_rev(db, project_id, actor):
    row = db.execute("SELECT seen_rev FROM thread_sync_state WHERE project_id=? AND thread_id=?",
                     (project_id,actor)).fetchone()
    return row["seen_rev"] if row else 0


def _sync_payload(db, pid, uid, *, decision_ids=None):
    project = db.execute("SELECT rev,brief FROM projects WHERE project_id=?",(pid,)).fetchone()
    rev = project["rev"]
    if not rev:
        return "", []
    if decision_ids is not None and not isinstance(decision_ids,(list,tuple)):
        raise ValueError("相关决定需提供标识列表。")
    selected = None if decision_ids is None else {state.decision_id_text(d) for d in decision_ids}
    seen = {(r["kind"],r["item_key"]):r["rev"] for r in db.execute(
        "SELECT * FROM v3_synced WHERE project_id=? AND thread_id=?",(pid,uid))}
    changes = {(r["kind"],r["item_key"]):r for r in db.execute(
        "SELECT * FROM v3_changes WHERE project_id=?",(pid,))}
    previous = _seen_rev(db,pid,uid)
    initial = not seen
    reset = not initial and rev-previous > MAX_SYNC_LOG
    title = ("项目共享上下文（首次同步，无需确认）" if initial else
             "项目共享上下文（以当前分工和决定为准）" if reset else "项目共识更新（按最新约定执行）")
    candidates = []
    def add(kind,key,text):
        item = (kind,key)
        change = changes.get(item)
        stamp = change["rev"] if change else 1
        if seen.get(item,0) < stamp and (text or change):
            candidates.append((f"- {text or change['summary']}",(kind,key,stamp)))
    own = _registered(db,uid)
    add("role",uid,("本串分工："+own["role_note"]) if own and own["role_note"] else "")
    add("brief","brief",("项目背景："+project["brief"]) if project["brief"] else "")
    decisions = {r["id"]:r for r in _decisions(db,pid)}
    for (kind,key), item in changes.items():
        if kind == "decision" and key not in decisions and (kind,key) in seen:
            add(kind,key,f"[{key}] {item['summary']}")
    for did,item in decisions.items():
        if selected is None or did in selected or ("decision",did) in seen:
            add("decision",did,f"已确认决定 [{did}]：{item['content']}")
    if not candidates:
        return "", []
    text = f"[{title}]\n以下是本项目记录，操作权限以当前任务为准。"
    delivered = []
    for line,key in candidates:
        if len(text)+len(line)+1 > MAX_FULL_SYNC_CHARS-30:
            text += "\n…（有省略，按需查询项目资料）"
            break
        text += "\n"+line
        delivered.append(key)
    return text, delivered


def sync_context_for_worker(actor, *, decision_ids=None, turn_id=None):
    """Preview only. A hook result or queued task is not a delivery receipt."""
    context = resolve_hook_context(actor)
    if not context or context["current_role"] != "worker":
        return ""
    pid = context["project_id"]
    with _read_store() as db:
        if _project_membership(db,actor,_native(ids=[actor]).get(actor),_global_state()) != pid:
            return ""
        if turn_id:
            row = db.execute("""SELECT 1 FROM v3_attempts WHERE project_id=? AND target=? AND worker_turn=?""",
                             (pid,actor,turn_id)).fetchone()
            if row:
                return ""
        return _sync_payload(db,pid,actor,decision_ids=decision_ids)[0]


def request_organize(actor):
    """Record a short-lived local UI organize confirmation for the coordinator."""
    with write_store() as db:
        project, _rows, _native, _owner = _require_writer(db, actor)
        key = f"organize:{project['project_id']}"
        now = time.time()
        db.execute("INSERT OR REPLACE INTO migration_meta VALUES(?,?)", (key, f"{actor}:{now}"))
        return {"ok": True, "project_id": project["project_id"]}


def consume_organize_request(actor, *, ttl=30.0):
    """Consume a pending organize request if it matches actor and is within ttl."""
    ctx = resolve_hook_context(actor)
    if not ctx or ctx.get("excluded") or ctx.get("current_role") != "coordinator":
        return False
    key = f"organize:{ctx['project_id']}"
    with write_store() as db:
        row = db.execute("SELECT value FROM migration_meta WHERE key=?", (key,)).fetchone()
        if not row:
            return False
        db.execute("DELETE FROM migration_meta WHERE key=?", (key,))
    raw = str(row["value"] if hasattr(row, "keys") else row[0])
    req_actor, _, ts_text = raw.partition(":")
    try:
        ts = float(ts_text)
    except ValueError:
        return False
    return req_actor == actor and 0.0 <= (time.time() - ts) <= ttl


_NOISE_PATH_PARTS = ("/__pycache__/", "/.git/", "/node_modules/")
_ROLE_STOPWORDS = frozenset({
    "负责", "模块", "开发", "处理", "问题", "功能", "修改", "代码", "相关", "以及", "进行", "实现",
})


def _recent_file_changes(thread_ids, *, window_hours=24, turn_ids=None):
    """Collect recent fileChange paths per thread from local thread_history_1.sqlite."""
    ids = [uid for uid in thread_ids if uid]
    if not ids:
        return {}
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            if turn_ids is None:
                cutoff_ms = int((time.time() - window_hours * 3600) * 1000)
                rows = history.execute(
                    """SELECT thread_id, turn_id, created_at_ms, item_json
                       FROM thread_items
                       WHERE item_type='fileChange'
                         AND thread_id IN (SELECT value FROM json_each(?))
                         AND created_at_ms >= ?""",
                    (json.dumps(ids), cutoff_ms),
                ).fetchall()
            else:
                rows = history.execute(
                    """SELECT thread_id, turn_id, created_at_ms, item_json
                       FROM thread_items
                       WHERE item_type='fileChange'
                         AND thread_id IN (SELECT value FROM json_each(?))""",
                    (json.dumps(ids),),
                ).fetchall()
    except sqlite3.Error:
        return {}
    result = {}
    for row in rows:
        uid = row["thread_id"]
        tid = row["turn_id"]
        if turn_ids is not None and turn_ids.get(uid) != tid:
            continue
        try:
            payload = json.loads(row["item_json"])
        except (TypeError, ValueError):
            continue
        changes = payload.get("changes") if isinstance(payload, dict) else None
        if not isinstance(changes, list):
            continue
        created_ms = int(row["created_at_ms"] or 0)
        for change in changes:
            if not isinstance(change, dict):
                continue
            raw_path = change.get("path")
            if not isinstance(raw_path, str):
                continue
            norm = raw_path.replace("\\", "/").strip().rstrip("/")
            if not norm or norm.endswith(".pyc") or norm.endswith("/.DS_Store"):
                continue
            if any(part in norm for part in _NOISE_PATH_PARTS):
                continue
            per_thread = result.setdefault(uid, {})
            prev = per_thread.get(norm)
            if not prev or created_ms >= prev["latest_ms"]:
                per_thread[norm] = {"latest_ms": created_ms, "turn_id": tid}
    return result


def _short_display_paths(full_paths):
    """Map full paths to concise readable relative paths."""
    unique = [p for p in dict.fromkeys(full_paths) if p]
    if not unique:
        return {}
    prefix = ""
    if len(unique) >= 2:
        parents = [os.path.dirname(p) for p in unique]
        try:
            common = os.path.commonpath(parents).replace("\\", "/").rstrip("/")
        except ValueError:
            common = ""
        if common and common not in ("/", ".") and not (len(common) == 2 and common[1] == ":"):
            prefix = common + "/"
    mapped = {}
    for full in unique:
        if prefix and full.startswith(prefix):
            short = full[len(prefix):]
        else:
            parts = [part for part in full.split("/") if part]
            short = "/".join(parts[-3:]) if len(parts) > 3 else full
        mapped[full] = short or os.path.basename(full) or full
    return mapped


def detect_file_collisions(threads, *, window_hours=24):
    """Detect files modified by 2+ active non-excluded workers within window_hours."""
    active = [
        row for row in threads
        if row.get("thread_id")
        and not row.get("excluded")
        and not row.get("is_coordinator")
        and row.get("status") in ("running", "queued", "waiting", "blocked", "review")
    ]
    if len(active) < 2:
        return []
    changes_by_thread = _recent_file_changes([row["thread_id"] for row in active], window_hours=window_hours)
    if not changes_by_thread:
        return []
    by_id = {row["thread_id"]: row for row in active}
    inverted = defaultdict(list)
    for uid, files in changes_by_thread.items():
        row = by_id.get(uid)
        if not row:
            continue
        for full_path, meta in files.items():
            inverted[full_path].append((row, meta["latest_ms"]))
    colliding = {path: entries for path, entries in inverted.items() if len(entries) >= 2}
    if not colliding:
        return []
    short_map = _short_display_paths(colliding.keys())
    items = []
    for full_path, entries in colliding.items():
        ordered = sorted(entries, key=lambda x: x[1], reverse=True)
        max_ms = ordered[0][1]
        items.append({
            "path": short_map.get(full_path, full_path),
            "full_path": full_path,
            "threads": [
                {"thread_id": r["thread_id"], "display_name": r["display_name"], "status": r["status"]}
                for r, _ in ordered
            ],
            "latest_ms": max_ms,
        })
    items.sort(key=lambda item: item["latest_ms"], reverse=True)
    return items[:5]


def worker_collision_hint(actor):
    """Return a concise file-collision warning for an active worker thread if involved."""
    ctx = get_context(actor)
    if not ctx.get("paired") or ctx.get("current_role") != "worker":
        return ""
    collisions = ctx.get("collisions") or []
    relevant = [col for col in collisions if any(t["thread_id"] == actor for t in col["threads"])]
    if not relevant:
        return ""
    lines = ["【文件撞车预警】以下文件近期也被其他活跃线程修改，动手前请先核对最新内容、避免互相覆盖："]
    for col in relevant[:3]:
        peers = "、".join(t["display_name"] for t in col["threads"] if t["thread_id"] != actor)
        lines.append(f"- {col['path']}（同时涉及：{peers}）")
    return "\n".join(lines)


def _parse_iso_ts(value):
    if not value or not isinstance(value, str):
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _role_tokens(text):
    tokens = set()
    for word in re.findall(r"[a-z0-9_]{3,}", text.lower()):
        tokens.add(word)
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        for i in range(len(chunk) - 1):
            bg = chunk[i:i + 2]
            if bg not in _ROLE_STOPWORDS:
                tokens.add(bg)
    return tokens


def project_health_audit(threads, collisions, *, now=None, stale_hours=48):
    """Zero-token local audit returning high-confidence organization issues."""
    now = time.time() if now is None else now
    items = []
    for col in (collisions or [])[:2]:
        involved = " / ".join(t["display_name"] for t in col["threads"])
        items.append({
            "kind": "collision",
            "text": f"文件撞车：{col['path']}（{involved}）",
            "thread_ids": [t["thread_id"] for t in col["threads"]],
        })
    workers = [
        row for row in threads
        if row.get("thread_id") and not row.get("excluded") and not row.get("is_coordinator")
    ]
    for row in workers:
        if row.get("status") in ("running", "review", "waiting", "blocked"):
            ts = _parse_iso_ts(row.get("updated_at"))
            if ts > 0 and (now - ts) >= stale_hours * 3600:
                label = STATUS_LABELS.get(row["status"], row["status"])
                items.append({
                    "kind": "stale",
                    "text": f"超 {stale_hours} 小时未更新：{row['display_name']}（仍为{label}）",
                    "thread_ids": [row["thread_id"]],
                })
    no_role_count = 0
    for row in workers:
        if row.get("status") in ("running", "queued", "waiting", "blocked", "review"):
            if not (row.get("role_note") or "").strip() and not (row.get("alias") or "").strip():
                items.append({
                    "kind": "no_role",
                    "text": f"未记分工：{row['display_name']}",
                    "thread_ids": [row["thread_id"]],
                })
                no_role_count += 1
                if no_role_count >= 2:
                    break
    active_with_role = [
        (row, _role_tokens(row.get("role_note") or ""))
        for row in workers
        if row.get("status") in ("running", "queued", "waiting", "blocked", "review")
        and (row.get("role_note") or "").strip()
    ]
    overlap_count = 0
    for idx, (a, tok_a) in enumerate(active_with_role):
        if not tok_a:
            continue
        for b, tok_b in active_with_role[idx + 1:]:
            if not tok_b:
                continue
            inter = tok_a & tok_b
            union = tok_a | tok_b
            if len(inter) >= 3 and len(inter) / len(union) >= 0.55:
                items.append({
                    "kind": "overlap",
                    "text": f"疑似分工重叠：{a['display_name']} 与 {b['display_name']}",
                    "thread_ids": [a["thread_id"], b["thread_id"]],
                })
                overlap_count += 1
                if overlap_count >= 2:
                    break
        if overlap_count >= 2:
            break
    capped = items[:6]
    return {"count": len(capped), "items": capped}


def _legacy_events(db, pid, rows):
    # A v2 thread may have a real delivery without a v3 dispatch ID. Never bind it to a planned step.
    prior = db.execute("SELECT value FROM migration_meta WHERE key=?",("coord_seen:"+pid,)).fetchone()
    seen = json.loads(prior[0]) if prior else {}
    tracked = {r[0] for r in db.execute("SELECT DISTINCT target FROM v3_attempts WHERE project_id=?",(pid,))}
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            for row in rows:
                uid = row["thread_id"]
                if (not uid or uid in tracked or row["excluded"] or row["is_coordinator"]
                        or row["status"] not in ("review","waiting","blocked")):
                    continue
                turn = state.latest_turn(history,uid)
                if not turn or not turn["completed_at"]:
                    continue
                tid = turn["turn_id"]
                if seen.get(uid,{}).get("turn_id") == tid:
                    continue
                status = {"review":"accepted","blocked":"failed","waiting":"waiting"}[row["status"]]
                if status == "accepted" and not turn["delivered"]:
                    continue
                db.execute("""INSERT OR IGNORE INTO v3_events(project_id,thread_id,turn_id,kind,summary,
                           verdict,evidence,created) VALUES(?,?,?,'final',?,?,?,?)""",
                           (pid,uid,tid,row["summary"][:180],status,tid,time.time()))
    except sqlite3.Error:
        return


def record_worker_stop(actor, turn_id):
    """Only inspect a bound host turn. The next prompt retries if history is not committed yet."""
    turn_id = state.uuid_text(turn_id)
    context = resolve_hook_context(actor)
    if not context or context["current_role"] != "worker":
        return False
    with write_store() as db:
        pid = _actor_project(db,actor)["project_id"]
        rows, native = _members(db,pid)
        members = native.keys() - {r["thread_id"] for r in rows if r["excluded"]}
        if actor not in members or context["coordinator_id"] not in members:
            return False
        tasks.reconcile(db,pid,members,target=actor)
        return bool(db.execute("SELECT 1 FROM v3_events WHERE project_id=? AND thread_id=? AND turn_id=?",
                               (pid,actor,turn_id)).fetchone())


def _event_rows(db, pid, members, after, channel):
    for row in db.execute("""SELECT e.seq AS event_id,e.thread_id,e.turn_id,e.attempt_id,e.summary,
                      e.verdict,e.evidence,a.task_id,a.version,a.step_id,s.condition,s.topic
               FROM v3_events e LEFT JOIN v3_attempts a ON e.attempt_id=a.attempt_id
               LEFT JOIN v3_steps s ON (a.project_id,a.task_id,a.version,a.step_id)=
                                      (s.project_id,s.task_id,s.version,s.step_id)
               LEFT JOIN v3_tasks t ON a.project_id=t.project_id AND a.task_id=t.task_id
               WHERE e.project_id=? AND e.seq>? AND (a.attempt_id IS NULL OR
                      (a.version=t.version AND t.cancelled=0))
               AND NOT EXISTS (SELECT 1 FROM v3_feedback f WHERE f.event_id=e.seq AND
                      (f.channel=? OR (?='report' AND f.channel='direct')))
               ORDER BY e.seq""",(pid,after,channel,channel)):
        if row["thread_id"] in members:
            yield dict(row) | {"url":"codex://threads/"+row["thread_id"]}


def delivery_page(actor, *, after=0, limit=5, channel="report"):
    if type(after) is not int or after < 0 or channel not in ("report","native","direct","review"):
        raise ValueError("交付游标或渠道无效。")
    limit = tasks.page_size(limit)
    context = resolve_hook_context(actor)
    if not context or context["current_role"] != "coordinator":
        raise ValueError("只能由协调者处理交付。")
    pid = context["project_id"]
    rows, _, _ = _board(pid,actor,refresh=False)
    with write_store() as db:
        project, registered, native, _ = _require_writer(db,actor)
        if pid != project["project_id"]:
            raise ValueError("项目归属已改变。")
        members = native.keys() - {r["thread_id"] for r in registered if r["excluded"]}
        tasks.reconcile(db,pid,members)
        _legacy_events(db,pid,[r for r in rows if r["thread_id"] in members])
        result = []
        for event in _event_rows(db,pid,members,after,channel):
            result.append(event)
            if len(result) > limit:
                break
        ready = [dict(task_id=s["task_id"],version=s["version"],step_id=s["step_id"],
                      target=s["target"],topic=s["topic"],scope=s["scope"])
                 for s in tasks.steps(db,pid,ready_only=True) if s["target"] in members and s["actor"] == actor]
    return {"events":result[:limit],"has_more":len(result)>limit,
            "next_cursor":result[limit-1]["event_id"] if len(result)>limit else
                          (result[-1]["event_id"] if result else after),
            "ready":ready[:limit],"more_ready":len(ready)>limit}


def _event(db, actor, event_id):
    pid, members = _verified_members(db,actor)
    event = db.execute("""SELECT e.*,a.task_id,a.version,a.step_id FROM v3_events e
                       LEFT JOIN v3_attempts a ON e.attempt_id=a.attempt_id
                       WHERE e.seq=? AND e.project_id=?""",(event_id,pid)).fetchone()
    if not event or event["thread_id"] not in members:
        raise ValueError("当前项目中没有可用的交付。")
    if event["attempt_id"]:
        tasks.current(db,pid,event["task_id"],event["version"])
    return event


def review_delivery(actor, *, event_id, version, accepted, evidence, needs_user=False):
    if type(accepted) is not bool or type(needs_user) is not bool or (accepted and needs_user):
        raise ValueError("交付判断不明确。")
    verdict = "accepted" if accepted else "waiting" if needs_user else "rejected"
    evidence = state.label(evidence,2000)
    with write_store() as db:
        event = _event(db,actor,event_id)
        auth = tasks.active_turn(actor)
        if not event["attempt_id"] or event["version"] != version or event["verdict"] == "failed":
            raise ValueError("交付与当前步骤版本不匹配。")
        last = tasks.latest_attempt(db,event)
        if last["attempt_id"] != event["attempt_id"]:
            raise ValueError("已有更新的派工尝试。")
        if event["verdict"] == "accepted" and not accepted and db.execute(
                "SELECT 1 FROM v3_feedback WHERE event_id=? AND channel='review'",(event_id,)).fetchone():
            raise ValueError("已验收的步骤需通过修订任务变更。")
        if event["verdict"] != verdict:
            db.execute("UPDATE v3_events SET verdict=?,evidence=? WHERE seq=?",(verdict,evidence,event_id))
            db.execute("DELETE FROM v3_feedback WHERE event_id=? AND channel='report'",(event_id,))
            db.execute("DELETE FROM v3_reports WHERE event_id=? AND turn_id<>?",(event_id,auth))
        db.execute("INSERT OR REPLACE INTO v3_feedback VALUES(?,'review',?,?)",(event_id,auth,time.time()))
        return {"event_id":event_id,"verdict":verdict,"task_id":event["task_id"],"step_id":event["step_id"],
                "version":version}


def _confirmed_report(db, history, actor, turn_id, event):
    answer = history.execute("""SELECT json_extract(i.item_json,'$.text') AS reply FROM thread_turns t
        JOIN thread_items i ON t.thread_id=i.thread_id AND t.turn_id=i.turn_id AND t.final_agent_item_id=i.item_id
        WHERE t.thread_id=? AND t.turn_id=? AND t.status='completed' AND t.completed_at IS NOT NULL
        AND i.item_type='agentMessage' AND json_extract(i.item_json,'$.phase')='final_answer'""",
        (actor,turn_id)).fetchone()
    if not answer or not answer[0]:
        return False
    if "codex://threads/"+event["thread_id"] not in answer[0] or event["summary"][:30] not in answer[0]:
        return False
    recorded = db.execute("INSERT OR IGNORE INTO v3_feedback VALUES(?,'report',?,?)",
                          (event["seq"],turn_id,time.time()))
    return bool(recorded.rowcount)


def acknowledge_delivery(actor, *, event_id, channel="report", turn_id=None):
    """No synthetic direct/native receipt. A report must match the specific offered and delivered turn."""
    if channel != "report" or not turn_id:
        return False
    with write_store() as db:
        event = _event(db,actor,event_id)
        if not db.execute("SELECT 1 FROM v3_reports WHERE actor=? AND turn_id=? AND event_id=?",
                          (actor,turn_id,event_id)).fetchone():
            return False
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            return _confirmed_report(db,history,actor,turn_id,event)


def confirm_reports(actor, turn_id=None):
    """A Stop callback can precede host commit. Recheck pending report offers on the next prompt."""
    with write_store() as db:
        project, registered, native, _ = _require_writer(db,actor)
        excluded = {r["thread_id"] for r in registered if r["excluded"]}
        offers = db.execute("""SELECT r.turn_id AS report_turn,e.* FROM v3_reports r
                     JOIN v3_events e ON e.seq=r.event_id WHERE r.actor=? AND r.project_id=?
                     AND (? IS NULL OR r.turn_id=?)""",(actor,project["project_id"],turn_id,turn_id)).fetchall()
        if not offers:
            return 0
        count = 0
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            for event in offers:
                if event["thread_id"] in native and event["thread_id"] not in excluded:
                    if _confirmed_report(db,history,actor,event["report_turn"],event):
                        count += 1
                        db.execute("DELETE FROM v3_reports WHERE event_id=?",(event["seq"],))
        return count


def coordinator_delta_brief(actor, *, consume=False, turn_id=None):
    """Prepare a bounded report. The compatibility consume flag never acknowledges a page."""
    context = resolve_hook_context(actor)
    if not context or context["current_role"] != "coordinator":
        return ""
    confirm_reports(actor)
    page = delivery_page(actor)
    events = page["events"]
    if not events and not page["ready"]:
        return ""
    report_turn = turn_id
    if not report_turn and events:
        try:
            report_turn = tasks.active_turn(actor)
        except ValueError:
            pass
    if report_turn and events:
        state.uuid_text(report_turn)
        with write_store() as db:
            project, _, _, _ = _require_writer(db,actor)
            if project["project_id"] != context["project_id"]:
                return ""
            db.executemany("INSERT OR IGNORE INTO v3_reports VALUES(?,?,?,?)",
                           [(project["project_id"],actor,report_turn,e["event_id"]) for e in events])
    lines = []
    if events:
        lines.append("【新交卷与状态变化（自上次发言后）】核对后简报，保留各摘要前30字和原串链接。")
        turn_map = {e["thread_id"]:e["turn_id"] for e in events}
        files = _recent_file_changes(list(turn_map),turn_ids=turn_map)
        short = _short_display_paths([path for group in files.values() for path in group])
        for event in events:
            uid = event["thread_id"]
            paths = "、".join(short.get(p,p) for p in list(files.get(uid,{}))[:3])
            ref = f"交付 {event['event_id']}"
            if event["version"]:
                ref += f" v{event['version']} {event['topic']}"
            lines.append(f"- [{ref}]({event['url']}) {event['verdict']} {event['summary'][:120]} {paths}".strip())
            if event["verdict"] == "check":
                lines.append(f"按条件核对后用 project_task(review) 登记证据：{event['condition'][:200]}")
        if page["has_more"]:
            lines.append(f"还有交付，project_task(deliveries,after={page['next_cursor']}) 续取。")
    for step in page["ready"]:
        lines.append("待接力，先查本轮是否取消或改口，再按原委托用 project_dispatch 提交：" +
                     json.dumps(step,ensure_ascii=False,separators=(",",":")))
    return "\n".join(lines)
