"""One durable state transition per operation. No network I/O inside transactions."""

import json
import sqlite3
from contextlib import contextmanager
from uuid import uuid4


def parse_report(text):
    if len(text) > 65536:
        raise ValueError("oversize report")
    report = json.loads(text)
    if not isinstance(report, dict):
        raise TypeError("expected a report object")
    question = report.get("outcome") == "needs_input"
    fields = {"context_id", "outcome", "summary", "evidence"}
    if question:
        fields.add("question")
    if (
        set(report) != fields
        or report["outcome"] not in ("completed", "failed", "needs_input")
        or any(
            not isinstance(report[k], str) or not report[k].strip() for k in fields - {"evidence"}
        )
        or not isinstance(report["evidence"], list)
        or any(not isinstance(x, str) for x in report["evidence"])
    ):
        raise ValueError("invalid report")
    canonical = json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(canonical.encode()) > 8192:
        raise ValueError("oversize report")
    return report["context_id"], canonical


class Ledger:
    def __init__(self, directory):
        directory.mkdir(mode=0o700, exist_ok=True, parents=True)
        self.path = directory / "requests.sqlite3"
        with self.open() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, agent TEXT NOT NULL, route TEXT NOT NULL,
                session TEXT NOT NULL, request TEXT, status TEXT NOT NULL, report TEXT
            )""")

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def prepare(self, agent, route, session, task, follow_up_to, retry_id):
        with self.open() as db:
            if retry_id or follow_up_to:
                row = db.execute(
                    """SELECT * FROM requests
                    WHERE id=? AND agent=? AND route=? AND session=?""",
                    (retry_id or follow_up_to, agent, route, session),
                ).fetchone()
                if retry_id:
                    if task or follow_up_to or not row or row["status"] != "uncertain":
                        raise ValueError(
                            "Retry requires only an uncertain request ID from this chat."
                        )
                    return retry_id, row["request"]
                if not row or row["status"] != "delivered":
                    raise ValueError("Follow up on a delivered request from this chat.")
            if not task.strip() or len(task.encode()) > 8192:
                raise ValueError("Supply a nonempty task up to 8192 UTF-8 bytes.")
            body = {"task": task}
            if follow_up_to:
                body["follow_up_to"] = follow_up_to
            request_id = str(uuid4())
            message = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            db.execute(
                "INSERT INTO requests VALUES (?,?,?,?,?,'uncertain',NULL)",
                (request_id, agent, route, session, message),
            )
            return request_id, message

    def sent(self, request_id, status):
        # A callback can win the race with the native tool response.
        with self.open() as db:
            db.execute(
                """UPDATE requests SET status=?, request=NULL
                          WHERE id=? AND status='uncertain'""",
                (status, request_id),
            )

    def receive(self, agent, route, text):
        request_id, report = parse_report(text)
        with self.open() as db:
            changed = db.execute(
                """UPDATE requests SET report=?, status='pending', request=NULL
                WHERE id=? AND agent=? AND route=? AND status IN ('uncertain','accepted')""",
                (report, request_id, agent, route),
            ).rowcount
        return request_id if changed else None

    def pending(self, request_id=None):
        with self.open() as db:
            return db.execute(
                """SELECT * FROM requests WHERE status='pending'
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
