"""Durable task identities and one-shot callback grants. No network I/O in transactions."""

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4

LIFETIME = 24 * 60 * 60
STATES = {
    "TASK_STATE_COMPLETED": "completed",
    "TASK_STATE_FAILED": "failed",
    "TASK_STATE_INPUT_REQUIRED": "needs_input",
}


class Refusal(Exception):
    def __init__(self, status):
        self.status = status


def digest(value):
    return hashlib.sha256(value.encode()).digest()


def parse_report(event):
    """Project a terminal A2A Task onto the closed report schema used in chat."""
    if not isinstance(event, dict) or set(event) != {"task"}:
        raise ValueError()
    task = event["task"]
    key, task_id = task["contextId"], task["id"]
    status = task["status"]
    outcome = STATES[status["state"]]
    message = status["message"]
    parts = message["parts"]
    if (
        not isinstance(key, str)
        or not isinstance(task_id, str)
        or not task_id
        or message["role"] != "ROLE_AGENT"
        or not isinstance(message["messageId"], str)
        or not message["messageId"]
        or message.get("contextId", key) != key
        or message.get("taskId", task_id) != task_id
        or not isinstance(parts, list)
        or len(parts) != 1
        or set(parts[0]) != {"data"}
    ):
        raise ValueError()
    data = parts[0]["data"]
    fields = {"summary", "evidence"}
    if outcome == "needs_input":
        fields.add("question")
    if (
        not isinstance(data, dict)
        or set(data) != fields
        or any(
            not isinstance(data[k], str) or not data[k].strip()
            for k in fields - {"evidence"}
        )
        or not isinstance(data["evidence"], list)
        or any(not isinstance(x, str) for x in data["evidence"])
    ):
        raise ValueError()
    report = json.dumps(
        {"outcome": outcome, "context_id": key, **data},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    if len(report.encode()) > 8192:
        raise ValueError()
    return key, task_id, report


class Ledger:
    def __init__(self, directory):
        directory.mkdir(mode=0o700, exist_ok=True, parents=True)
        self.path = directory / "push.sqlite3"
        self.path.touch(mode=0o600, exist_ok=True)
        with self.open() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, agent TEXT NOT NULL, origin TEXT NOT NULL,
                session TEXT NOT NULL, callback TEXT NOT NULL, request TEXT,
                status TEXT NOT NULL, token TEXT, token_hash BLOB UNIQUE,
                expires INTEGER NOT NULL, task_id TEXT, report TEXT, report_hash BLOB
            )""")
        self.expire()

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def expire(self):
        with self.open() as db:
            db.execute(
                """UPDATE requests SET token=NULL, token_hash=NULL, request=NULL,
                status=CASE WHEN status IN ('accepted','uncertain') THEN 'expired' ELSE status END
                WHERE expires<=? AND token_hash IS NOT NULL""",
                (time.time(),),
            )

    def prepare(self, agent, origin, callback, session, task, follow_up_to, retry_id):
        with self.open() as db:
            if retry_id or follow_up_to:
                row = db.execute(
                    """SELECT * FROM requests WHERE id=? AND agent=? AND origin=? AND session=?""",
                    (retry_id or follow_up_to, agent, origin, session),
                ).fetchone()
                if retry_id:
                    if (
                        task
                        or follow_up_to
                        or not row
                        or row["status"] != "uncertain"
                        or row["callback"] != callback
                        or row["expires"] <= time.time()
                    ):
                        raise ValueError(
                            "Retry an unexpired uncertain request from this chat without changing it."
                        )
                    return retry_id, row["request"], row["token"]
                if not row or row["status"] != "delivered":
                    raise ValueError("Follow up on a delivered request from this chat.")
            if not task.strip() or len(task.encode()) > 8192:
                raise ValueError("Supply a nonempty task up to 8192 UTF-8 bytes.")
            body = {"task": task}
            if follow_up_to:
                body["follow_up_to"] = follow_up_to
            key = str(uuid4())
            token = secrets.token_urlsafe(32)
            message = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            db.execute(
                """INSERT INTO requests
                (id,agent,origin,session,callback,request,status,token,token_hash,expires)
                VALUES (?,?,?,?,?,?,'uncertain',?,?,?)""",
                (
                    key,
                    agent,
                    origin,
                    session,
                    callback,
                    message,
                    token,
                    digest(token),
                    int(time.time()) + LIFETIME,
                ),
            )
            return key, message, token

    def sent(self, key, status, task_id=None):
        with self.open() as db:
            if status != "uncertain":
                db.execute(
                    """UPDATE requests SET status=?, task_id=?, token=NULL, request=NULL,
                    token_hash=CASE WHEN ?='rejected' THEN NULL ELSE token_hash END
                    WHERE id=? AND status='uncertain'""",
                    (status, task_id, status, key),
                )
            # A callback may have committed before the acknowledgement reached us.
            current = db.execute(
                "SELECT status FROM requests WHERE id=?", (key,)
            ).fetchone()[0]
            return (
                "accepted"
                if current in ("pending", "delivered", "undeliverable")
                else current
            )

    def receive(self, token, body):
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM requests WHERE token_hash=? AND expires>?",
                (digest(token), time.time()),
            ).fetchone()
            if not row:
                raise Refusal(401)
            try:
                key, task_id, report = parse_report(json.loads(body.decode("utf-8")))
            except (KeyError, TypeError, ValueError, RecursionError):
                raise Refusal(400) from None
            if token in report:
                raise Refusal(400)
            if key != row["id"]:
                raise Refusal(403)
            # Until the acknowledgement arrives the only predictable task ID
            # is the request UUID. Other peers must retry after acknowledgement.
            if task_id != (row["task_id"] or key):
                raise Refusal(409 if row["task_id"] else 503)
            if row["report_hash"] is not None:
                if digest(report) != row["report_hash"]:
                    raise Refusal(409)
                return None
            if row["status"] not in ("accepted", "uncertain"):
                raise Refusal(409)
            db.execute(
                """UPDATE requests SET report=?, report_hash=?, status='pending',
                request=NULL, token=NULL, task_id=? WHERE id=?""",
                (report, digest(report), task_id, key),
            )
            return key

    def pending(self, request_id=None):
        with self.open() as db:
            return db.execute(
                """SELECT id,agent,session,report FROM requests WHERE status='pending'
                AND (? IS NULL OR id=?) ORDER BY rowid""",
                (request_id, request_id),
            ).fetchall()

    def finish(self, request_id, status):
        with self.open() as db:
            db.execute(
                """UPDATE requests SET status=?, report=CASE WHEN ?='delivered' THEN NULL ELSE report END
                          WHERE id=? AND status='pending'""",
                (status, status, request_id),
            )
