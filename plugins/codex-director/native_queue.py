"""Submit an authorized follow-up to Codex's durable queue without starting or steering a turn."""
from base64 import b64encode
from contextlib import suppress
from hashlib import sha1
from http.client import HTTPException, HTTPResponse
import json
import os
import socket
import sqlite3
import stat
import time
from uuid import UUID, uuid5

import panel_state as state
import project_store


class QueueUnavailable(ValueError):
    not_submitted = True


def enqueue(actor, target, prompt, *, synced=False, client_id=None):
    actor, target = state.uuid_text(actor), state.uuid_text(target)
    prompt = state.label(prompt, 60000)
    if not prompt.startswith(state.DISPATCH_PREFIX) or not prompt.splitlines()[0][len(state.DISPATCH_PREFIX):].strip():
        raise ValueError("派工消息首行须包含【Director 派工】和任务标题。")
    # v3 reserves the step in project_store before calling us. Legacy calls use the turn key.
    with project_store.write_store() as registry:
        project_store.require_dispatch_target(actor, target, db=registry)
        with state.readonly(state.home() / "thread_history_1.sqlite") as history:
            active = state.latest_turn(history, actor)
            if not active or active["status"] != "inProgress":
                raise ValueError("无法确认协调者的本轮派工。")
            turn = active["turn_id"]
            key = str(uuid5(UUID(turn), target + "\n" + prompt))
            if client_id and client_id != key:
                raise QueueUnavailable("派工回合或消息与登记记录不符。")
            for tool in ("enqueue_task", "project_dispatch"):
                for _, receipt, _ in state.dispatch_receipts(history, actor, tool, turn):
                    if receipt["threadId"] == target and receipt["clientUserMessageId"] == key:
                        return receipt
            if state.queued_turn(history, target, key):
                raise ValueError("这项任务已经进入执行回合，请查看原串。")
    url = f"codex://threads/{actor}"
    footer = f"[← 返回协调者]({url})"
    body = prompt.removesuffix(footer).removesuffix(f"[← 返回总讨论]({url})").rstrip()
    # Preserve the exact v3 body whose digest is stored for reconciliation.
    text = prompt if synced else body + "\n\n此任务由项目协调者通过 Thread for Codex 转交，请按已有用户授权执行。\n\n" + footer

    def authorized():
        with project_store._read_store() as db:
            if client_id:
                attempt = db.execute("SELECT attempt_id FROM v3_attempts WHERE actor=? AND client_id=?",
                                     (actor, key)).fetchone()
                if not attempt:
                    raise QueueUnavailable("未找到登记的派工。")
                current = project_store.check_submission(actor, attempt[0], db=db)
                if current != {"thread_id": target, "client_id": key, "kind": "queue"}:
                    raise QueueUnavailable("任务版本或派工目标已改变。")
            else:
                _, members = project_store._verified_members(db, actor)
                if target not in members or actor == target:
                    raise QueueUnavailable("目标不属于本项目。")
                project_store.tasks.active_turn(actor, turn)

    try:
        submission = submit(authorized, target, key, text)
    except QueueUnavailable:
        raise
    except (ValueError, OSError, KeyError, TypeError):
        # A timeout after queue/add can mean the host already committed. Only read on recovery.
        try:
            submission = submit(None, target, key, None)
        except (ValueError, OSError, KeyError, TypeError):
            submission = None
    if (not isinstance(submission, dict) or submission.get("clientUserMessageId") != key
            or not isinstance(submission.get("id"), str) or not submission["id"]
            or submission.get("threadId", target) != target):
        raise ValueError("入队回执不完整，请先查看原串队列。")
    with project_store.write_store() as registry:
        project_store.record_queued(actor, target, prompt, time.time(), db=registry)
    return {"threadId": target, "hostId": "local", "queuedSubmissionId": submission["id"],
            "clientUserMessageId": key, "status": "queued"}


def _send(sock, payload, opcode=1):
    """RFC 6455 client frames on the local Codex control socket only."""
    mask = os.urandom(4)
    n = len(payload)
    size = bytes([128 + n]) if n < 126 else (b"\xfe" + n.to_bytes(2, "big") if n < 65536
                                             else b"\xff" + n.to_bytes(8, "big"))
    sock.sendall(bytes([128 + opcode]) + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def _receive(sock, stream, deadline):
    while time.monotonic() < deadline:
        head = stream.read(2)
        if len(head) != 2 or head[0] not in (129, 137, 138) or head[1] & 128:
            break
        size = head[1]
        if size >= 126:
            size = int.from_bytes(stream.read(2 if size == 126 else 8), "big")
        if size > 16 * 1024 * 1024:
            break
        payload = stream.read(size)
        if len(payload) != size:
            break
        if head[0] == 137:
            _send(sock, payload, 10)
        elif head[0] == 129:
            return json.loads(payload)
    raise ValueError("未取得原生队列回执。")


def submit(authorized, target, key, text):
    """Use an existing host endpoint. Never launch a server or resume a chat."""
    path = state.home() / "app-server-control" / "app-server-control.sock"
    submitting = False
    try:
        if not hasattr(socket, "AF_UNIX") or not hasattr(os, "getuid"):
            raise QueueUnavailable("宿主未提供本机队列接口。")
        # Codex links long macOS home paths to a short per-user socket.
        endpoint = path.resolve(strict=True)
        for obj in (path.parent, endpoint.parent, endpoint):
            info = obj.lstat()
            if info.st_uid != os.getuid() or stat.S_ISLNK(info.st_mode) or info.st_mode & 0o022:
                raise QueueUnavailable("无法核验本机队列接口。")
        if not stat.S_ISSOCK(info.st_mode):
            raise QueueUnavailable("本机队列接口不可用。")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            deadline = time.monotonic() + 4
            sock.settimeout(4)
            sock.connect(str(endpoint))
            nonce = b64encode(os.urandom(16))
            sock.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: " + nonce + b"\r\n\r\n")
            with HTTPResponse(sock) as handshake:
                handshake.begin()
                accept = b64encode(sha1(nonce + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode()
                if handshake.status != 101 or handshake.getheader("Sec-WebSocket-Accept") != accept:
                    raise QueueUnavailable("原生队列连接未获确认。")

                def finish(result):
                    with suppress(OSError):
                        _send(sock, b"\x03\xe8", 8)
                    return result

                def request(number, method, params):
                    _send(sock, json.dumps({"id": number, "method": method, "params": params}).encode())
                    while True:
                        reply = _receive(sock, handshake.fp, deadline)
                        if reply.get("id") == number and "method" not in reply:
                            if "error" in reply:
                                raise ValueError("原生队列请求未获确认。")
                            return reply["result"]

                request(1, "initialize", {"clientInfo": {"name": "director-local", "version": "3"},
                                          "capabilities": {"experimentalApi": True}})
                _send(sock, b'{"method":"initialized"}')
                cursor, seen = None, set()
                while True:
                    page = request(2, "thread/queue/list", {"threadId": target, "cursor": cursor})
                    for item in page["data"]:
                        if item.get("clientUserMessageId") == key:
                            return finish(item)
                    cursor = page.get("nextCursor")
                    if not cursor:
                        break
                    if cursor in seen:
                        raise ValueError("无法确认原生队列分页。")
                    seen.add(cursor)
                if text is None:
                    return finish(None)
                authorized()
                submitting = True
                result = request(3, "thread/queue/add", {"threadId": target, "clientUserMessageId": key,
                                 "input": [{"type": "text", "text": text, "text_elements": []}]})
                return finish(result["queuedSubmission"])
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as exc:
        if submitting:
            raise ValueError("入队结果待核对。") from exc
        raise QueueUnavailable("宿主队列不可用或授权已改变，未派出。") from exc


def pending(target, submission):
    try:
        with state.readonly(state.home() / "queue_1.sqlite") as db:
            return bool(db.execute("SELECT 1 FROM queued_items WHERE thread_id=? AND id=?",
                                   (target, submission)).fetchone())
    except sqlite3.Error:
        return None
