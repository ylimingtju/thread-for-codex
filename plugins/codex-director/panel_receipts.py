"""Inline dispatch receipts reconstructed from the native chats' durable turn history."""
from xml.sax.saxutils import escape

import native_queue
import panel_state as state
import project_store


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
    context = project_store.get_context(actor, key)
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
                if tool == "send_message_to_thread" and not prompt.startswith(state.DISPATCH_PREFIX):
                    continue
                target, pending = result.get("threadId"), result.get("clientThreadId")
                if target in excluded:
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
                if tool in ("enqueue_task", "project_dispatch"):
                    row["task_title"] = prompt.partition("\n")[0][len(state.DISPATCH_PREFIX):].strip()
                else:
                    row["task_title"] = state.task_excerpt(prompt)
                rows.append(row)
    rows.sort(key=lambda row: row.get("sent_ms", 0))
    return {"paired": True, "role": "director", "director_id": owner, "view_key": context["view_key"],
            "coordinator_id": owner, "project_id": context["project_id"],
            "receipt_turn": turn_id, "threads": rows, "busy": busy,
            "finished": bool(rows) and all(r["status"] in ("review", "blocked") for r in rows)}
