"""Inline dispatch receipts reconstructed from the native chats' durable turn history."""
from xml.sax.saxutils import escape

import native_queue
import panel_state as state
import project_store


def pending_hint(actor, turn_id, project_id):
    """Surface unresolved attempts, never re-submit from a hook."""
    if not turn_id or not project_store._valid_project(project_id):
        return ""
    with project_store._read_store() as db:
        rows = db.execute("""SELECT a.task_id,a.step_id,a.version,a.target,a.outcome,a.attempt_id
            FROM v3_attempts a JOIN v3_tasks t USING(project_id,task_id,version)
            WHERE a.project_id=? AND a.actor=? AND t.cancelled=0 AND a.auth_turn<>?
              AND a.outcome IN ('unknown','failed','prepared')
              AND NOT EXISTS(SELECT 1 FROM v3_attempts b WHERE b.project_id=a.project_id
                  AND b.task_id=a.task_id AND b.version=a.version AND b.step_id=a.step_id AND b.rowid>a.rowid)
            ORDER BY a.rowid""", (project_id, actor, turn_id))
        lines = []
        members = None
        for row in rows:
            if members is None:
                pid, members = project_store._verified_members(db, actor)
                if pid != project_id:
                    return ""
            if row["target"] not in members:
                continue
            if row["outcome"] == "failed":
                lines.append(f"未提交 {row['task_id']} v{row['version']} {row['step_id']}。"
                             "查 project_task(status)，目标空闲或队列可用后按原委托补派，沿用标识和范围，retry=true。")
            else:
                lines.append(f"结果不明，先 project_task(reconcile,attempt_id={row['attempt_id']})，勿重发。")
            if len(lines) == 5:
                break
    return "\n".join(lines)


def offer_reports(actor, events):
    """Bind extra pages and changed verdicts to the active reply, without acknowledging them."""
    if not events:
        return
    with project_store.write_store() as db:
        project, _, _, _ = project_store._require_writer(db, actor)
        turn = project_store.tasks.active_turn(actor)
        db.executemany("""INSERT OR IGNORE INTO v3_reports(project_id,actor,turn_id,event_id)
                       SELECT project_id,?,?,seq FROM v3_events WHERE project_id=? AND seq=?""",
                       [(actor, turn, project["project_id"], e["event_id"]) for e in events])


def reply_status(history, owner, worker, tool, prompt, sent_ms):
    # Compare the actual inbound delegation. A later direct question in this worker is unrelated.
    template = "<codex_delegation>\n  <source_thread_id>{}</source_thread_id>\n  <input>{}</input>\n</codex_delegation>"
    inbound = history.execute("""SELECT t.status,t.completed_at,
            (f.item_type='agentMessage' AND json_extract(f.item_json,'$.phase')='final_answer'
             AND length(trim(json_extract(f.item_json,'$.text')))>0) AS delivered
        FROM thread_items i JOIN thread_turns t ON t.thread_id=i.thread_id AND t.turn_id=i.turn_id
        LEFT JOIN thread_items f ON f.thread_id=t.thread_id AND f.turn_id=t.turn_id
             AND f.item_id=t.final_agent_item_id
        WHERE i.thread_id=? AND i.item_type='functionCallOutput' AND i.created_at_ms>=?
          AND json_extract(i.item_json,'$.namespace')='codex_app' AND json_extract(i.item_json,'$.name')=?
          AND json_extract(i.item_json,'$.output') IN (?,?)
        ORDER BY i.rollout_ordinal LIMIT 1""", (
        worker, sent_ms, tool, template.format(owner, prompt), template.format(owner, escape(prompt)),
    )).fetchone()
    return turn_status(inbound)


def turn_status(inbound):
    if not inbound or inbound["completed_at"] is None:
        return "running"
    if inbound["status"] == "completed" and inbound["delivered"]:
        return "review"
    if inbound["status"] in ("failed", "interrupted"):
        return "blocked"
    if inbound["status"] == "completed":
        return "missing"
    return "running"


def receipt(actor, key, turn_id=None):
    if not actor and not key:
        raise ValueError("请在协调者对话中打开派工回执。")
    context = project_store.snapshot(actor, key)
    owner = context.get("coordinator_id")
    if not owner or (actor and actor != owner) or (not actor and key != context["view_key"]):
        raise ValueError("当前聊天与派工回执不匹配。")
    workers = [row for row in context["threads"] if row["thread_id"] != owner]
    excluded = {row["thread_id"] for row in workers if row["excluded"] and row["thread_id"]}
    by_thread = {row["thread_id"]: row for row in workers if row["thread_id"] and not row["excluded"]}
    by_pending = {row["pending_id"]: row for row in workers if row.get("pending_id") and not row["excluded"]}
    rows = []
    with state.readonly(state.home() / "thread_history_1.sqlite") as history:
        history.execute("BEGIN")
        latest = state.latest_turn(history, owner)
        if not latest:
            raise ValueError("尚未读取到总讨论本轮记录。")
        turn_id = state.uuid_text(turn_id or latest["turn_id"])
        busy = latest["status"] not in ("completed", "interrupted", "failed")
        queue_ids = set()
        for tool in ("create_thread", "send_message_to_thread", "enqueue_task", "project_dispatch"):
            for args, result, sent_ms in state.dispatch_receipts(history, owner, tool, turn_id):
                prompt = args["prompt"]
                if not prompt.startswith(state.DISPATCH_PREFIX):
                    continue
                target, pending = result.get("threadId"), result.get("clientThreadId")
                if target in excluded or target == owner:
                    continue
                worker = by_thread.get(target) or by_pending.get(pending)
                if worker is None:
                    if tool == "create_thread" and busy:
                        # The native chat can appear in the registry after its receipt.
                        rows.append({"title": args.get("title") or "执行串", "status": "preparing"})
                    continue
                target = worker["thread_id"]
                status = "preparing" if not target else "running"
                if target and tool in ("enqueue_task", "project_dispatch"):
                    queue_id = result["queuedSubmissionId"]
                    if queue_id in queue_ids:
                        continue
                    queue_ids.add(queue_id)
                    turn = state.queued_turn(history, target, result["clientUserMessageId"])
                    if turn:
                        status = "running" if busy else turn_status(turn)
                    else:
                        status = "queued" if native_queue.pending(target, queue_id) else "unconfirmed"
                elif target and not busy:
                    status = reply_status(history, owner, target, tool, prompt, sent_ms)
                row = {
                    "thread_id": target,
                    "title": worker["display_name"],
                    "role_note": worker.get("role_note", ""),
                    "status": status,
                    "sent_ms": sent_ms,
                }
                row["task_title"] = state.task_excerpt(prompt)
                rows.append(row)
    rows.sort(key=lambda row: row.get("sent_ms", 0))
    return {"paired": True, "role": "director", "director_id": owner, "view_key": context["view_key"],
            "coordinator_id": owner, "project_id": context["project_id"],
            "receipt_turn": turn_id, "threads": rows, "busy": busy,
            "finished": bool(rows) and all(r["status"] in ("review", "blocked") for r in rows)}
