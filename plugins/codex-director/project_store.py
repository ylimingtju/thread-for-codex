"""Project-scoped collaboration state over the local Codex indexes."""
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from urllib.parse import quote
import json
import os
import re
import secrets
import sqlite3
import time

import panel_state as state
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
    """CREATE TABLE IF NOT EXISTS project_panel_links(
        project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
        token TEXT UNIQUE NOT NULL)""",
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


def _mapping(data, key):
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def _main_thread(row):
    return row and not row.get("attached_thread_parent_id") and (
        row.get("thread_source") in ("agent_created_thread", "user", "chatgpt_handoff")
        or (row.get("thread_source") is None and row.get("source") == "vscode")
    )


def _valid_project(value):
    return isinstance(value, str) and value.strip() and not value.startswith(("outside-", "legacy:"))


def canonical_project_id(assigned, saved):
    if not _valid_project(assigned):
        return None
    redirects = _mapping(_mapping(saved, "app-server-project-id-by-legacy-project-id-by-host"), "local")
    redirected = redirects.get(assigned)
    return redirected if _valid_project(redirected) else assigned


def _project_id(row, saved):
    """None means missing evidence. False rules out assignment to a local project."""
    uid = row["id"]
    local_id = row.get("project_id")
    assignment = _mapping(saved, "thread-project-assignments").get(uid)
    host = _mapping(saved, "thread-project-membership-host-ids").get(uid)
    if host not in (None, "local"):
        return False
    if _valid_project(local_id):
        return local_id
    if local_id or uid in saved.get("projectless-thread-ids", []):
        return False
    if isinstance(assignment, dict):
        assigned = assignment.get("projectId")
        if assignment.get("projectKind") != "local" or not _valid_project(assigned):
            return False
        return canonical_project_id(assigned, saved)
    return None


def _native(*, ids=(), project_id=None, saved=None):
    saved = state.desktop_settings() if saved is None else saved
    ids = set(ids)
    if project_id and not project_id.startswith("legacy:"):
        for uid in _mapping(saved, "thread-project-assignments"):
            if _project_id({"id": uid}, saved) == project_id:
                ids.add(uid)
    if not ids and not project_id:
        return {}
    try:
        with state.readonly(state.home() / "state_5.sqlite") as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(threads)")}
            fields = ["id", "archived", "archived_at", "created_at", "updated_at", "thread_source", "source",
                      "name", "title", "first_user_message", "project_id", "attached_thread_parent_id", "rollout_path"]
            selected = ",".join(field for field in fields if field in columns)
            query = f"SELECT {selected} FROM threads WHERE id IN (SELECT value FROM json_each(?))"
            args = [json.dumps(sorted(ids))]
            if project_id and "project_id" in columns:
                query += " OR project_id=?"
                args.append(project_id)
            return {row["id"]: dict(row) | {"archived": bool(row["archived"]),
                    "archived_at": row["archived_at"] if "archived_at" in columns else None}
                    for row in db.execute(query, args)}
    except sqlite3.Error:
        return {}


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
    saved = state.desktop_settings()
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
        for statement in SCHEMA:
            db.execute(statement)
        ensure_migrated(db)
        yield db


@contextmanager
def _read_store():
    if state.panel_db().is_file():
        with state.readonly(state.panel_db()) as db:
            if {"projects", "project_panel_links"} <= _tables(db):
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


def _project_membership(db, uid, native, saved):
    if not _main_thread(native) or native["archived"]:
        return None
    known = _project_id(native, saved)
    old = _registered(db, uid)
    if known is False or (old and known and known != old["project_id"]):
        return None
    return known or (old["project_id"] if old else None)


def resolve_project_for_thread(thread_id):
    uid = state.uuid_text(thread_id)
    saved = state.desktop_settings()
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
    saved = state.desktop_settings()
    rows = db.execute("SELECT * FROM project_threads WHERE project_id=? ORDER BY rowid", (project_id,)).fetchall()
    native = _native(ids=[r["thread_id"] for r in rows if r["thread_id"]], project_id=project_id, saved=saved)
    native = {uid: r for uid, r in native.items() if _project_membership(db, uid, r, saved) == project_id}
    return rows, native


def list_project_native_threads(project_id):
    with _read_store() as db:
        return list(_members(db, project_id)[1].values())


def _actor_project(db, actor):
    actor = state.uuid_text(actor)
    saved = state.desktop_settings()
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


def panel_link_token(project_id):
    """Issue a stable, local read-only link after verifying the project."""
    with _read_store() as db:
        row = db.execute("SELECT token FROM project_panel_links WHERE project_id=?", (project_id,)).fetchone()
        if row:
            return row["token"]
    with write_store() as db:
        db.execute("INSERT INTO project_panel_links VALUES(?,?) ON CONFLICT(project_id) DO NOTHING",
                   (project_id, secrets.token_urlsafe(24)))
        return db.execute("SELECT token FROM project_panel_links WHERE project_id=?", (project_id,)).fetchone()["token"]


def workspace_url(project_id):
    path = "/project/" + panel_link_token(project_id)
    return state.WORKSPACE_LINK + "?path=" + quote(path, safe="")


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
    return _render_board(loaded, actor)


def _render_board(loaded, actor):
    project, registered, native, owner, forwards, assignments, unstarted, _ = loaded
    project_id = project["project_id"]
    by_id = {r["thread_id"]: dict(r) for r in registered if r["thread_id"]}
    rows = [(by_id.get(uid) or _defaults(project_id,uid)) for uid in native]
    rows.extend(dict(r) for r in registered if not r["thread_id"])
    depths = state.queue_depths(list(native))
    threads = []
    for row, turn in state.observations(rows):
        uid = row["thread_id"]
        source = native.get(uid)
        forward = forwards.get(uid)
        if row["status"] == "archived":
            row["status"] = "ready"
        if forward and row["status"] != "ready" and row["updated"] < forward[0] and not row["excluded"]:
            row.update(status="running", summary=forward[1], updated=forward[0], turn_id=None)
        status, summary, stamp = state.observed(row, turn, source, forward)
        status, depth = state.queue_status(status,uid,turn,depths,unstarted)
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
        threads.append(shaped)
    return threads, native, owner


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


def _context(actor=None, view_key=None, *, include_usage=False, panel_link=None):
    if panel_link and view_key:
        raise ValueError("请使用项目链接或只读配对码连接。")
    if actor is not None:
        resolved = resolve_project_for_thread(actor)
        if not resolved:
            return {"paired": False, "current_role": "unassigned", "can_edit": False, "threads": []}
    elif not view_key and not panel_link:
        return {"paired": False, "current_role": "unassigned", "can_edit": False, "threads": []}
    with _read_store() as db:
        if panel_link:
            project = db.execute("""SELECT p.* FROM project_panel_links l JOIN projects p USING(project_id)
                                    WHERE l.token=?""", (panel_link,)).fetchone()
            if not project:
                raise ValueError("项目链接不可用。请从项目聊天重新打开。")
            if actor and _actor_project(db, actor)["project_id"] != project["project_id"]:
                raise ValueError("项目链接与当前聊天不匹配。")
            actor = None  # A link grants only read access, even when opened from a native chat.
        else:
            project = _actor_project(db, actor) if actor else _project_for_key(db, view_key)
        if not project:
            raise ValueError("未找到对应的项目空间。")
        project_id = project["project_id"]
        if actor and view_key:
            key_project = _project_for_key(db, view_key)
            if not key_project or key_project["project_id"] != project_id:
                raise ValueError("配对码与当前聊天不匹配。")
    rows, native, owner = _board(project_id, actor, refresh=bool(actor))
    titles = {row["thread_id"]: row["display_name"] for row in rows if row["thread_id"]}
    current = next((row for row in rows if actor and row["thread_id"] == actor), None)
    role = "coordinator" if actor and actor == owner else ("worker" if current and not current["excluded"] and owner
                                                        else "unassigned")
    can_edit = bool(current and not current["excluded"])
    with _read_store() as db:
        project = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
        decisions = [{**dict(row), "updated_at": _iso(row["updated"]),
                      "source_title": titles.get(row["source_thread_id"], "来源讨论")}
                     for row in _decisions(db, project_id)]
        if include_usage:
            starts = dict(db.execute("SELECT thread_id,since FROM project_usage_start WHERE project_id=?", (project_id,)))
    collisions = detect_file_collisions(rows)
    audit = project_health_audit(rows, collisions)
    result = {
        "paired": True, "project_id": project_id, "project_name": project["name"],
        "coordinator_id": owner, "coordinator_name": titles.get(owner), "current_role": role,
        "actor": actor, "actor_thread_id": actor, "can_edit": can_edit, "brief": project["brief"],
        "decisions": decisions, "rev": project["rev"], "view_key": project["view_key"], "threads": rows,
        "collisions": collisions, "audit": audit,
        "role": "director" if role == "coordinator" else role, "director_id": owner, "director_title": titles.get(owner),
    }
    if panel_link:
        result.pop("view_key")
    if include_usage:
        sources = [(native[row["thread_id"]].get("rollout_path"), starts.get(row["thread_id"]) or None)
                   for row in rows if row["thread_id"] in native and not row["excluded"]
                   and (row["thread_id"] == owner or row["thread_id"] in starts)]
        result["usage"] = result["token_usage"] = usage_for_threads(sources)
    return result


def get_context(actor=None, view_key=None):
    return _context(actor, view_key)


def snapshot(actor=None, view_key=None, *, include_usage=False, panel_link=None):
    result = _context(actor, view_key, include_usage=include_usage, panel_link=panel_link)
    result["workers"] = result["threads"]
    return result


def list_threads(actor, *, include_excluded=False):
    result = get_context(actor)
    if not result["paired"]:
        raise ValueError("当前聊天不属于可用的本地项目。")
    return [row for row in result["threads"] if include_excluded or not row["excluded"]]


def resolve_target(actor, target, *, allow_coordinator=False, include_excluded=False, context=None):
    context = context or get_context(actor)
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
    result = get_context(actor)
    if not result["paired"]:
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


def prepare_dispatch(actor, *, target, topic, prompt, force_queue=False):
    import native_queue

    context, row = resolve_target(actor, target)
    if context["current_role"] != "coordinator":
        raise ValueError("只有当前项目协调者可以派工。")
    target_id = row["thread_id"]
    if not target_id:
        raise ValueError("目标串尚未完成创建，请稍后再派工。")
    clean_topic = state.normalize_text(topic, 120)
    clean_prompt = state.label(prompt, 50000)
    sync_block = sync_context_for_worker(target_id)
    parts = [f"{state.DISPATCH_PREFIX}{clean_topic}"]
    if sync_block:
        parts.append(sync_block)
    parts.append(clean_prompt)
    parts.append("回复要求：开头先用 1–2 句写明核心结论或需用户决定的问题，再展开必要细节。")
    parts.append(f"[← 返回协调者](codex://threads/{actor})")
    formatted = "\n\n".join(parts)
    busy = row["status"] in ("running", "queued", "pending", "preparing", "unconfirmed") or (row.get("queued_count") or 0) > 0
    if busy or force_queue:
        queued = native_queue.enqueue(actor, target_id, formatted, synced=True)
        return {
            "action": "queued", "threadId": target_id, "thread_id": target_id, "hostId": "local",
            "display_name": row["display_name"], "topic": clean_topic, "formatted_prompt": formatted,
            "queuedSubmissionId": queued["queuedSubmissionId"],
            "clientUserMessageId": queued["clientUserMessageId"],
            "status": "queued", "synced_context": bool(sync_block),
        }
    return {
        "action": "send_direct", "threadId": target_id, "thread_id": target_id, "hostId": "local",
        "display_name": row["display_name"], "topic": clean_topic, "formatted_prompt": formatted,
        "synced_context": bool(sync_block),
    }


def _revise(db, project_id, kind, key, summary, now):
    db.execute("UPDATE projects SET rev=rev+1,updated=? WHERE project_id=?", (now,project_id))
    rev = db.execute("SELECT rev FROM projects WHERE project_id=?", (project_id,)).fetchone()["rev"]
    db.execute("INSERT INTO project_sync_log VALUES(?,?,?,?,?,?)", (project_id,rev,kind,key,summary,now))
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
                raise ValueError("只能治理当前项目内未归档的本地主聊天。")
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
    saved = state.desktop_settings()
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


def coordinator_roster_hint(actor):
    result = get_context(actor)
    if result["current_role"] != "coordinator":
        return ""
    lines = []
    if result["brief"]:
        brief = " ".join(result["brief"].split())
        lines.append(f"项目目标：{brief if len(brief) <= 180 else brief[:179] + '…'}")
    lines.append("当前项目协作线程：")
    workers = [row for row in result["threads"] if not row["excluded"] and not row["is_coordinator"]]
    for row in workers[:15]:
        name = " ".join(row["display_name"].split())
        uid = row["thread_id"] or "正式 ID 待定"
        line = f"- {name} [{STATUS_LABELS.get(row['status'], '状态待确认')}] ({uid})：分工={row['role_note'] or '未记分工'}"
        recent = row["latest_assignment"] or row["summary"]
        if recent:
            excerpt = " ".join(recent.split())
            line += f" | 最近={excerpt if len(excerpt) <= 40 else excerpt[:39] + '…'}"
        lines.append(line)
    if len(workers) > 15:
        lines.append(f"…另有 {len(workers) - 15} 个协作线程（完整列表见 project_list_threads）")
    decisions = result["decisions"]
    if decisions:
        lines.append(f"当前生效决定（{len(decisions)} 条）：")
        for item in decisions[:8]:
            text = " ".join(item["content"].split())
            lines.append(f"- [{item['id']}] {text if len(text) <= 80 else text[:79] + '…'}")
        if len(decisions) > 8:
            lines.append("…（完整决定列表见 project_get_context）")
    collisions = result.get("collisions") or []
    if collisions:
        lines.append("【文件撞车预警】以下文件近期被多个活跃执行串修改，派工时请错开修改边界或安排排队：")
        for col in collisions[:3]:
            involved = " / ".join(t["display_name"] for t in col["threads"])
            lines.append(f"- {col['path']}（{involved}）")
    audit_items = [item for item in (result.get("audit") or {}).get("items", []) if item["kind"] != "collision"]
    if audit_items:
        lines.append("项目自检提醒：")
        for item in audit_items[:3]:
            lines.append(f"- {item['text']}")
    return "\n".join(lines)


def _seen_rev(db, project_id, actor):
    row = db.execute("SELECT seen_rev FROM thread_sync_state WHERE project_id=? AND thread_id=?",
                     (project_id,actor)).fetchone()
    return row["seen_rev"] if row else 0


def _full_context(db, project_id, actor):
    project = db.execute("SELECT brief FROM projects WHERE project_id=?", (project_id,)).fetchone()
    rows, native = _members(db, project_id)
    own = next((row["role_note"] for row in rows if row["thread_id"] == actor and row["role_note"]), None)
    lines = [f"本串分工：{own}"] if own else []
    if project["brief"]:
        lines.append(f"项目背景：{project['brief']}")
    lines.extend(f"已确认决定 [{row['id']}]：{row['content']}" for row in _decisions(db,project_id))
    for row in rows:
        uid = row["thread_id"]
        if uid == actor or uid not in native or row["excluded"] or not row["role_note"]:
            continue
        title = row["alias"] or state.display_title(native[uid], "未命名讨论串")
        lines.append(f"{title}：{row['role_note']}")
    return lines


def _delta_context(db, project_id, seen):
    latest = {}
    excluded = {row[0] for row in db.execute("SELECT thread_id FROM project_threads WHERE project_id=? AND excluded=1",
                                            (project_id,))}
    for row in db.execute("SELECT * FROM project_sync_log WHERE project_id=? AND rev>? ORDER BY rev", (project_id,seen)):
        category = row["kind"].partition("_")[0]
        key = (category,row["item_key"])
        if category == "role" and row["item_key"] in excluded:
            continue
        latest.pop(key, None)
        latest[key] = (f"[{key[1]}] " if category == "decision" else "") + row["summary"]
    return list(latest.values())


def _sync_text(title, lines):
    if not lines:
        return ""
    header = f"[{title}]\n以下是本项目记录，操作权限以当前任务为准。"
    lines = [" ".join(line.split()) for line in lines]
    text = header + "".join("\n- " + line for line in lines)
    if len(text) <= MAX_FULL_SYNC_CHARS:
        return text
    tail = "\n…（摘要有省略，完整记录见项目协调者）"
    visible = lines[:40]
    width = (MAX_FULL_SYNC_CHARS - len(header) - len(tail)) // len(visible) - 3
    return header + "".join("\n- " + (line if len(line) <= width else line[:width-1]+"…")
                            for line in visible) + tail


def sync_context_for_worker(actor):
    actor = state.uuid_text(actor)
    context = resolve_hook_context(actor)
    if not context or context["current_role"] != "worker" or not context["rev"]:
        return ""
    project_id = context["project_id"]
    with _read_store() as db:
        if _seen_rev(db, project_id, actor) >= context["rev"]:
            return ""
    with write_store() as db:
        project = _actor_project(db, actor)
        current = _hook_context(db, actor, project["project_id"])
        if current["current_role"] != "worker" or project["project_id"] != project_id:
            return ""
        rev = current["rev"]
        seen = _seen_rev(db, project_id, actor)
        if seen >= rev:
            return ""
        if not seen or rev-seen > 10:
            title = "项目共享上下文（首次同步，无需确认）" if not seen else "项目共享上下文（以当前分工和决定为准）"
            lines = _full_context(db,project_id,actor)
        else:
            title = "项目共识更新（按最新约定执行）"
            lines = _delta_context(db,project_id,seen)
        db.execute("""INSERT INTO thread_sync_state VALUES(?,?,?,?) ON CONFLICT(project_id,thread_id)
                      DO UPDATE SET seen_rev=excluded.seen_rev,updated=excluded.updated""",
                   (project_id,actor,rev,time.time()))
    return _sync_text(title, lines)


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


def coordinator_delta_brief(actor, *, consume=True):
    """Return newly completed/blocked worker deliveries since the coordinator's last seen watermark."""
    ctx = get_context(actor)
    if not ctx.get("paired") or ctx.get("current_role") != "coordinator":
        return ""
    project_id = ctx["project_id"]
    key = f"coord_seen:{project_id}"
    with _read_store() as db:
        row = db.execute("SELECT value FROM migration_meta WHERE key=?", (key,)).fetchone()
    seen = {}
    if row:
        try:
            parsed = json.loads(row["value"] if hasattr(row, "keys") else row[0])
            if isinstance(parsed, dict):
                seen = parsed
        except (TypeError, ValueError):
            seen = {}
    candidates = [
        t for t in ctx.get("threads", [])
        if t.get("thread_id")
        and not t.get("excluded")
        and not t.get("is_coordinator")
        and t.get("status") in ("review", "waiting", "blocked")
    ]
    if not candidates:
        return ""
    candidates.sort(key=lambda t: str(t.get("updated_at") or ""), reverse=True)
    turns = {}
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            for t in candidates:
                uid = t["thread_id"]
                turns[uid] = state.latest_turn(history, uid)
    except sqlite3.Error:
        pass
    changed = []
    updated_seen = dict(seen)
    for t in candidates:
        uid = t["thread_id"]
        turn = turns.get(uid)
        turn_id = (turn["turn_id"] if turn else None) or t.get("status_turn_id") or t.get("turn_id") or ""
        if not turn_id:
            continue
        status = t["status"]
        prev = seen.get(uid) or {}
        if prev.get("turn_id") != turn_id or prev.get("status") != status:
            changed.append((t, turn, turn_id, status))
        updated_seen[uid] = {"turn_id": turn_id, "status": status}
    if consume and updated_seen != seen:
        with write_store() as db:
            db.execute("INSERT OR REPLACE INTO migration_meta VALUES(?,?)",
                       (key, json.dumps(updated_seen, ensure_ascii=False)))
    if not changed:
        return ""
    top_changed = changed[:5]
    turn_map = {t["thread_id"]: tid for t, _turn, tid, _status in top_changed}
    file_map = _recent_file_changes(list(turn_map.keys()), turn_ids=turn_map)
    all_paths = [p for files in file_map.values() for p in files]
    short_map = _short_display_paths(all_paths)
    lines = ["【新交卷与状态变化（自上次发言后）】"]
    for t, turn, _tid, status in top_changed:
        uid = t["thread_id"]
        raw_answer = turn["final_answer"] if turn and turn["final_answer"] else ""
        excerpt = state.reply_excerpt(raw_answer) or t.get("summary") or "已完成本轮回复"
        excerpt = " ".join(excerpt.split())
        if len(excerpt) > 120:
            excerpt = excerpt[:119] + "…"
        files = sorted(
            file_map.get(uid, {}).items(),
            key=lambda kv: kv[1]["latest_ms"],
            reverse=True,
        )[:5]
        file_text = ""
        if files:
            names = "、".join(short_map.get(p, p) for p, _ in files)
            file_text = f"（改动文件：{names}）"
        label = STATUS_LABELS.get(status, status)
        lines.append(f"- {t['display_name']} [{label}]：{excerpt}{file_text}")
    lines.append("提示：对已达标的交卷请直接核对结论、将新拍板静默写入共享记忆、标为已完成，并视跨串依赖顺手接力给下游线程。")
    return "\n".join(lines)
