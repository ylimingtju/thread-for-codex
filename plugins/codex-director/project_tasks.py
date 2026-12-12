"""SQLite records for one project. The caller holds the registry transaction and checks identity."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from uuid import uuid4
from xml.sax.saxutils import unescape

import panel_state as state


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS v3_candidates(
        project_id TEXT, thread_id TEXT, fingerprint TEXT, archived INTEGER, was_excluded INTEGER,
        title TEXT, role TEXT, summary TEXT, assessment TEXT, PRIMARY KEY(project_id,thread_id))""",
    """CREATE TABLE IF NOT EXISTS v3_tasks(
        project_id TEXT, task_id TEXT, version INTEGER, cancelled INTEGER, actor TEXT, auth_turn TEXT,
        PRIMARY KEY(project_id,task_id))""",
    """CREATE TABLE IF NOT EXISTS v3_steps(
        project_id TEXT, task_id TEXT, version INTEGER, step_id TEXT, target TEXT, topic TEXT,
        scope TEXT, scope_hash TEXT, requires TEXT, condition TEXT, actor TEXT, auth_turn TEXT,
        PRIMARY KEY(project_id,task_id,version,step_id))""",
    """CREATE TABLE IF NOT EXISTS v3_attempts(
        attempt_id TEXT PRIMARY KEY, project_id TEXT, task_id TEXT, version INTEGER, step_id TEXT,
        actor TEXT, auth_turn TEXT, target TEXT, kind TEXT, outcome TEXT, prompt_hash TEXT,
        client_id TEXT UNIQUE, queue_id TEXT, worker_turn TEXT, sync_items TEXT, created REAL,
        UNIQUE(project_id,target,worker_turn))""",
    """CREATE INDEX IF NOT EXISTS v3_submissions ON v3_attempts(project_id,task_id,version,step_id)""",
    """CREATE TABLE IF NOT EXISTS v3_events(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT, thread_id TEXT, turn_id TEXT,
        attempt_id TEXT, kind TEXT, summary TEXT, verdict TEXT, evidence TEXT, created REAL,
        UNIQUE(project_id,thread_id,turn_id,kind))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS v3_final_attempt ON v3_events(attempt_id)""",
    """CREATE TABLE IF NOT EXISTS v3_feedback(
        event_id INTEGER, channel TEXT, receipt TEXT, created REAL, PRIMARY KEY(event_id,channel))""",
    """CREATE TABLE IF NOT EXISTS v3_synced(
        project_id TEXT, thread_id TEXT, kind TEXT, item_key TEXT, rev INTEGER,
        PRIMARY KEY(project_id,thread_id,kind,item_key))""",
    """CREATE TABLE IF NOT EXISTS v3_changes(
        project_id TEXT, kind TEXT, item_key TEXT, rev INTEGER, summary TEXT,
        PRIMARY KEY(project_id,kind,item_key))""",
    """CREATE TABLE IF NOT EXISTS v3_reports(
        project_id TEXT, actor TEXT, turn_id TEXT, event_id INTEGER,
        PRIMARY KEY(project_id,actor,turn_id,event_id))""",
)


def digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def upgrade_steps(db):
    """Called under BEGIN IMMEDIATE, before any schema or data changes."""
    columns = {r["name"] for r in db.execute("PRAGMA table_info(v3_steps)")}
    if not columns or "scope_hash" in columns:
        return
    path = state.panel_db()
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="panel-v3.before-scope-hash-",
                                     suffix=".sqlite3", delete=False) as file:
        backup = Path(file.name)
    try:
        # A second reader can back up the committed image while the writer holds its reservation.
        with state.readonly(path) as source, closing(sqlite3.connect(backup)) as dest:
            source.backup(dest)
    except Exception:
        backup.unlink(missing_ok=True)
        raise
    db.execute("ALTER TABLE v3_steps ADD COLUMN scope_hash TEXT")
    # The old 800-character preview may be truncated. Require revision instead of
    # authorizing a dispatch on the strength of a potentially incomplete scope.
    rows = db.execute("SELECT rowid,scope FROM v3_steps WHERE typeof(scope)='text'")
    db.executemany("UPDATE v3_steps SET scope_hash=? WHERE rowid=?",
                   [(digest(scope), rowid) for rowid, scope in rows if scope.strip() and len(scope) != 800])


def token(value):
    if not isinstance(value, str) or not re.fullmatch(r'[\w.:-]{1,128}', value):
        raise ValueError("任务或步骤标识无效。")
    return value


def page_size(value):
    if type(value) is not int or not 1 <= value <= 50:
        raise ValueError("每页应取 1 至 50 条记录。")
    return value


def active_turn(actor, expected=None):
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            turn = state.latest_turn(history, actor)
            if turn and not history.execute("""SELECT 1 FROM thread_items i
                    WHERE thread_id=? AND turn_id=? AND item_type='userMessage'
                    AND EXISTS(SELECT 1 FROM json_each(i.item_json,'$.content') part
                               WHERE json_extract(part.value,'$.type')='text'
                               AND trim(json_extract(part.value,'$.text'))<>'') LIMIT 1""",
                    (actor,turn["turn_id"])).fetchone():
                turn = None
    except sqlite3.Error:
        turn = None
    if not turn or turn["status"] != "inProgress" or (expected is not None and expected != turn["turn_id"]):
        raise ValueError("无法核验协调者当前授权回合。")
    return state.uuid_text(turn["turn_id"])


def current(db, pid, task_id, version, *, allow_cancelled=False):
    task = db.execute("SELECT * FROM v3_tasks WHERE project_id=? AND task_id=?", (pid,token(task_id))).fetchone()
    if not task or type(version) is not int or task["version"] != version:
        raise ValueError("任务不存在或需求版本已改变。")
    if task["cancelled"] and not allow_cancelled:
        raise ValueError("任务已取消。")
    return task


def step_key(row):
    return tuple(row[k] for k in ("project_id", "task_id", "version", "step_id"))


STEP = "project_id=? AND task_id=? AND version=? AND step_id=?"


def register(db, pid, actor, auth, target, task_id, step_id, version, topic, scope, requires, condition):
    if type(version) is not int or version < 1 or not isinstance(requires, (list, tuple)) or len(requires)>32:
        raise ValueError("需求版本或前置步骤无效。")
    key = (pid, token(task_id), version, token(step_id))
    if version == 1:
        db.execute("INSERT OR IGNORE INTO v3_tasks VALUES(?,?,1,0,?,?)", (pid,task_id,actor,auth))
    current(db, pid, task_id, version)
    parents = sorted({token(dep) for dep in requires})
    for dep in parents:
        if dep == step_id or not db.execute("SELECT 1 FROM v3_steps WHERE " + STEP,
                                            (*key[:3],dep)).fetchone():
            raise ValueError("请先登记同一任务和版本的前置步骤。")
    scope = state.label(scope,50000)
    values = (target, state.normalize_text(topic,120), scope[:800], digest(scope),
              json.dumps(parents), state.normalize_text(condition,1000,allow_empty=True))
    db.execute("""INSERT OR IGNORE INTO v3_steps(
        project_id,task_id,version,step_id,target,topic,scope,scope_hash,requires,condition,actor,auth_turn)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (*key,*values,actor,auth))
    row = db.execute("SELECT * FROM v3_steps WHERE " + STEP,key).fetchone()
    fields = ("target", "topic", "scope", "scope_hash", "requires", "condition")
    if tuple(row[k] for k in fields) != values or row["actor"] != actor:
        raise ValueError("已登记步骤的目标、范围或条件不同，请更新需求版本。")
    return row


def latest_attempt(db, step):
    return db.execute("SELECT * FROM v3_attempts WHERE " + STEP + " ORDER BY rowid DESC LIMIT 1",
                      step_key(step)).fetchone()


def step_state(db, step):
    attempt = latest_attempt(db, step)
    if attempt:
        event = db.execute("SELECT verdict FROM v3_events WHERE attempt_id=? ORDER BY seq DESC LIMIT 1",
                           (attempt["attempt_id"],)).fetchone()
        return event["verdict"] if event else attempt["outcome"]
    for parent in json.loads(step["requires"]):
        previous = db.execute("SELECT attempt_id FROM v3_attempts WHERE " + STEP +
                              " ORDER BY rowid DESC LIMIT 1",(*step_key(step)[:3],parent)).fetchone()
        if not previous or not db.execute("SELECT 1 FROM v3_events WHERE attempt_id=? AND verdict='accepted'",
                                          (previous["attempt_id"],)).fetchone():
            return "pending"
    return "ready"


def steps(db, pid, task_id=None, *, ready_only=False):
    # Parent steps are always registered first. Read the last attempt and decision in one query.
    rows = db.execute("""SELECT s.*,t.cancelled,a.attempt_id,a.outcome,a.queue_id,a.worker_turn,a.client_id,
                        e.verdict,e.summary AS delivery_summary FROM v3_steps s JOIN v3_tasks t
                        USING(project_id,task_id,version)
                        LEFT JOIN v3_attempts a ON a.rowid=(SELECT max(r.rowid) FROM v3_attempts r
                            WHERE (r.project_id,r.task_id,r.version,r.step_id)=
                                  (s.project_id,s.task_id,s.version,s.step_id))
                        LEFT JOIN v3_events e ON e.attempt_id=a.attempt_id
                        WHERE s.project_id=? AND (? IS NULL OR s.task_id=?) ORDER BY s.rowid""",
                      (pid,task_id,task_id))
    accepted = set()
    for step in rows:
        parents = json.loads(step["requires"])
        status = step["verdict"] or step["outcome"]
        if status == "accepted":
            accepted.add((step["task_id"],step["step_id"]))
        if not status:
            status = "ready" if all((step["task_id"],p) in accepted for p in parents) else "pending"
        if ready_only and (step["cancelled"] or status != "ready"):
            continue
        data = {k:v for k,v in dict(step).items() if k not in ("scope_hash","requires") and v is not None}
        data["depends_on"] = parents
        data["status"] = status
        yield data


def reserve(db, step, actor, auth, kind, retry):
    """One writer wins. A lost reply never grants permission to resubmit."""
    status = step_state(db,step)
    previous = latest_attempt(db,step)
    if previous:
        if not (retry and status in ("failed", "rejected")):
            return None, previous
        if previous["auth_turn"] == auth:
            raise ValueError("重新提交需要新的授权回合。")
    elif status != "ready":
        return None, None
    attempt = str(uuid4())
    db.execute("""INSERT INTO v3_attempts(attempt_id,project_id,task_id,version,step_id,actor,
                  auth_turn,target,kind,outcome,created) VALUES(?,?,?,?,?,?,?,?,?,'prepared',?)""",
               (attempt,*step_key(step),actor,auth,step["target"],kind,time.time()))
    return attempt, None


def confirm_sync(db, pid, target, items):
    # Remember individual versions. A filtered or truncated page never acknowledges omitted items.
    db.executemany("""INSERT INTO v3_synced VALUES(?,?,?,?,?)
                   ON CONFLICT(project_id,thread_id,kind,item_key) DO UPDATE SET rev=max(rev,excluded.rev)""",
                   [(pid,target,kind,key,rev) for kind,key,rev in items])
    if items:
        db.execute("""INSERT INTO thread_sync_state VALUES(?,?,?,?) ON CONFLICT(project_id,thread_id)
                   DO UPDATE SET seen_rev=max(seen_rev,excluded.seen_rev),updated=excluded.updated""",
                   (pid,target,max(item[2] for item in items),time.time()))


def attempt_result(db, aid, outcome, *, queue_id=None, client_id=None, worker_turn=None):
    attempt = db.execute("SELECT * FROM v3_attempts WHERE attempt_id=?", (aid,)).fetchone()
    if not attempt or outcome not in ("queued","delivered","failed","unknown"):
        raise ValueError("派工尝试或回执无效。")
    if attempt["outcome"] in ("delivered","queued") and outcome != "delivered":
        return
    if attempt["outcome"] == "failed" and outcome in ("failed","unknown"):
        return
    if outcome == "queued" and (not queue_id or client_id != attempt["client_id"]):
        raise ValueError("队列凭据不匹配。")
    if worker_turn and attempt["worker_turn"] not in (None,worker_turn):
        raise ValueError("回合与原回执不一致。")
    db.execute("""UPDATE v3_attempts SET outcome=?,queue_id=coalesce(?,queue_id),
                  worker_turn=coalesce(?,worker_turn) WHERE attempt_id=?""",
               (outcome,queue_id,worker_turn,aid))
    if outcome == "delivered" and attempt["outcome"] != "delivered":
        confirm_sync(db,attempt["project_id"],attempt["target"],json.loads(attempt["sync_items"]))


def _inbound(history, a):
    if a["kind"] == "queue":
        row = state.queued_turn(history,a["target"],a["client_id"])
        return row["turn_id"] if row else None
    # A timestamp or a similar task title cannot establish that the worker received this attempt.
    for tid, body in history.execute("""SELECT turn_id,json_extract(item_json,'$.output') FROM thread_items
            WHERE thread_id=? AND item_type='functionCallOutput'
            AND json_extract(item_json,'$.namespace')='codex_app'
            AND json_extract(item_json,'$.name') IN ('send_message_to_thread','create_thread')
            AND instr(json_extract(item_json,'$.output'),?)>0""", (a["target"],a["attempt_id"])):
        if f'<source_thread_id>{a["actor"]}</source_thread_id>' not in body:
            continue
        text = body.partition("<input>")[2].rpartition("</input>")[0]
        if a["prompt_hash"] in (digest(text),digest(unescape(text))):
            return tid


def final_turn(history, target, tid):
    return history.execute("""SELECT t.status,t.completed_at,
               substr(json_extract(i.item_json,'$.text'),1,1024) AS answer
               FROM thread_turns t LEFT JOIN thread_items i ON i.thread_id=t.thread_id AND i.turn_id=t.turn_id
               AND i.item_id=t.final_agent_item_id AND i.item_type='agentMessage'
               AND json_extract(i.item_json,'$.phase')='final_answer'
               WHERE t.thread_id=? AND t.turn_id=?""", (target,tid)).fetchone()


def delivery(db, history, attempt, tid):
    turn = final_turn(history,attempt["target"],tid)
    if not turn or turn["completed_at"] is None or turn["status"] not in ("completed","interrupted","failed"):
        return None
    if turn["status"] != "completed":
        return "failed", "执行中断或失败，待核对"
    summary = state.reply_excerpt(turn["answer"]) if isinstance(turn["answer"],str) else ""
    if not summary:
        return None  # A final item can be committed after Stop.
    key = step_key(attempt)
    condition = db.execute("SELECT condition FROM v3_steps WHERE " + STEP,key).fetchone()[0]
    gated = db.execute("""SELECT 1 FROM v3_steps s, json_each(s.requires) requirement
               WHERE s.project_id=? AND s.task_id=? AND s.version=? AND requirement.value=? LIMIT 1""",
               key).fetchone()
    return ("check" if condition or gated else "accepted"), summary


def preview_delivery(db, step):
    """A view may converge after Stop without writing an event or advancing any consumer."""
    attempt = latest_attempt(db,step)
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            tid = attempt["worker_turn"] or _inbound(history,attempt)
            final = delivery(db,history,attempt,tid) if tid else None
            if final:
                step.update(status=final[0],delivery_summary=final[1],worker_turn=tid)
    except sqlite3.Error:
        return


def observe(db, history, a):
    """Reconcile by original coordinator turn and exact content, or by the host client ID."""
    aid, target = a["attempt_id"], a["target"]
    tid = a["worker_turn"] or _inbound(history,a)
    if not tid:
        if a["kind"] == "queue":
            for tool in ("project_dispatch", "enqueue_task"):
                for _, r, _ in state.dispatch_receipts(history,a["actor"],tool,a["auth_turn"]):
                    if r.get("clientUserMessageId") == a["client_id"] and r.get("threadId") == target:
                        attempt_result(db,aid,"queued",queue_id=r["queuedSubmissionId"],client_id=a["client_id"])
                        return
        else:
            for args, result, _ in state.dispatch_receipts(history,a["actor"],"send_message_to_thread",a["auth_turn"]):
                if result.get("threadId") == target and digest(args["prompt"]) == a["prompt_hash"]:
                    attempt_result(db,aid,"delivered")
                    return
        if a["outcome"] == "prepared":
            active = state.latest_turn(history,a["actor"])
            if not active or active["turn_id"] != a["auth_turn"] or active["status"] != "inProgress":
                attempt_result(db,aid,"unknown")
        return
    if not a["worker_turn"]:
        attempt_result(db,aid,"delivered",worker_turn=tid)
    final = delivery(db,history,a,tid)
    if not final:
        return
    status, summary = final
    db.execute("""INSERT OR IGNORE INTO v3_events(project_id,thread_id,turn_id,attempt_id,kind,summary,verdict,
                  evidence,created) VALUES(?,?,?,?,?,?,?,?,?)""",
               (a["project_id"],target,tid,aid,"final",summary,status,tid,time.time()))


def reconcile(db, pid, native_ids, *, task_id=None, attempt_id=None, target=None):
    attempts = db.execute("""SELECT a.* FROM v3_attempts a WHERE project_id=? AND outcome!='failed'
            AND (? IS NULL OR task_id=?) AND (? IS NULL OR attempt_id=?) AND (? IS NULL OR target=?)
            AND NOT EXISTS (SELECT 1 FROM v3_events e WHERE e.attempt_id=a.attempt_id)""",
            (pid,task_id,task_id,attempt_id,attempt_id,target,target)).fetchall()
    if not attempts:
        return True
    try:
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            history.execute("BEGIN")
            for a in attempts:
                if a["target"] in native_ids and a["actor"] in native_ids:
                    observe(db,history,a)
        return True
    except sqlite3.OperationalError:
        return False  # Missing or incompatible host evidence never proves non-delivery.
