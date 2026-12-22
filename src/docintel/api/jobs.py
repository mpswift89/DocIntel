"""SQLite job store: asynchronous extraction, the human review queue and the audit log.

WAL mode, a process-local lock around writes. That is enough for one
service instance; see TUTORIAL.md ("Scaling out") for moving to Postgres + a queue.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from docintel.models import ExtractionResult

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          TEXT PRIMARY KEY,
    filename    TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    state       TEXT NOT NULL,          -- queued | processing | done | failed
    decision    TEXT,                   -- auto_approved | needs_review (when done)
    confidence  REAL,
    upload_path TEXT NOT NULL,
    result      TEXT,                   -- ExtractionResult JSON
    error       TEXT,                   -- {"code", "message", "hint"} JSON
    review      TEXT,                   -- reviewer decision JSON
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_decision ON jobs(decision, state);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state);
CREATE TABLE IF NOT EXISTS audit (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    actor     TEXT NOT NULL,
    action    TEXT NOT NULL,            -- document.submitted, job.reviewed, job.erased ...
    job_id    TEXT,
    detail    TEXT NOT NULL,            -- JSON; never document content
    prev_hash TEXT NOT NULL,
    hash      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_job ON audit(job_id);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
"""
_GENESIS = "0" * 64


def _entry_hash(prev: str, ts: str, actor: str, action: str, job_id: str | None, detail: str) -> str:
    return hashlib.sha256(json.dumps([prev, ts, actor, action, job_id, detail]).encode()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class JobStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=10000")  # `docintel purge` may run next to the service
        self._conn.execute("PRAGMA secure_delete=ON")  # overwrite erased data instead of leaving it in free pages
        self._conn.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def create(self, filename: str, sha256: str, upload_path: Path) -> str:
        job_id = uuid.uuid4().hex
        now = _now()
        self._exec(
            "INSERT INTO jobs (id, filename, sha256, state, upload_path, created_at, updated_at)"
            " VALUES (?, ?, ?, 'queued', ?, ?, ?)",
            (job_id, filename, sha256, str(upload_path), now, now),
        )
        return job_id

    def mark_processing(self, job_id: str) -> None:
        self._exec("UPDATE jobs SET state='processing', updated_at=? WHERE id=?", (_now(), job_id))

    def finish(self, job_id: str, result: ExtractionResult) -> None:
        self._exec(
            "UPDATE jobs SET state='done', decision=?, confidence=?, result=?, error=NULL, updated_at=? WHERE id=?",
            (result.decision.status, result.decision.confidence, result.model_dump_json(), _now(), job_id),
        )

    def fail(self, job_id: str, error: dict) -> None:
        self._exec(
            "UPDATE jobs SET state='failed', error=?, updated_at=? WHERE id=?", (json.dumps(error), _now(), job_id)
        )

    def set_review(self, job_id: str, review: dict) -> None:
        self._exec("UPDATE jobs SET review=?, updated_at=? WHERE id=?", (json.dumps(review), _now(), job_id))

    def get(self, job_id: str) -> dict | None:
        row = self._exec("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, *, decision: str | None = None, state: str | None = None, reviewed: bool | None = None,
             limit: int = 50) -> list[dict]:  # fmt: skip
        sql, params = "SELECT * FROM jobs WHERE 1=1", []
        if decision:
            sql += " AND decision=?"
            params.append(decision)
        if state:
            sql += " AND state=?"
            params.append(state)
        if reviewed is not None:
            sql += " AND review IS NOT NULL" if reviewed else " AND review IS NULL"
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        return [self._row(r) for r in self._exec(sql, tuple(params)).fetchall()]

    def unfinished(self) -> list[str]:
        """Jobs interrupted by a restart (queued or mid-processing)."""
        rows = self._exec("SELECT id FROM jobs WHERE state IN ('queued', 'processing') ORDER BY created_at").fetchall()
        return [r["id"] for r in rows]

    # -- audit: each entry carries the hash of the one before, so a changed or removed row breaks the chain -----

    def audit(self, actor: str, action: str, job_id: str | None = None, **detail) -> None:
        body, ts = json.dumps(detail, sort_keys=True, default=str), _now()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")  # another process may append too
            try:
                last = self._conn.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
                prev = last["hash"] if last else _GENESIS
                self._conn.execute(
                    "INSERT INTO audit (ts, actor, action, job_id, detail, prev_hash, hash)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (ts, actor, action, job_id, body, prev, _entry_hash(prev, ts, actor, action, job_id, body)),
                )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def audit_entries(self, *, job_id: str | None = None, after: int = 0, limit: int = 200) -> list[dict]:
        sql, params = "SELECT * FROM audit WHERE id > ?", [after]
        if job_id:
            sql += " AND job_id=?"
            params.append(job_id)
        rows = self._exec(sql + " ORDER BY id LIMIT ?", (*params, limit)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def verify_audit(self) -> dict:
        """Recompute the chain. Keep the returned head hash elsewhere: it also reveals entries cut off the end."""
        prev, count = _GENESIS, 0
        for r in self._exec("SELECT * FROM audit ORDER BY id").fetchall():
            expected = _entry_hash(prev, r["ts"], r["actor"], r["action"], r["job_id"], r["detail"])
            if r["prev_hash"] != prev or r["hash"] != expected:
                return {"ok": False, "entries": count, "broken_at": r["id"], "head": prev}
            prev, count = r["hash"], count + 1
        return {"ok": True, "entries": count, "broken_at": None, "head": prev}

    # -- retention ---------------------------------------------------------------------------------------------

    def erase(self, job_id: str) -> bool:
        """Delete the document, the extracted data and the review. Returns False if the job does not exist."""
        job = self.get(job_id)
        if job is None:
            return False
        Path(job["upload_path"]).unlink(missing_ok=True)
        self._exec("DELETE FROM jobs WHERE id=?", (job_id,))
        return True

    def expired(self, days: int) -> tuple[list[str], int]:
        """(jobs past retention, how many are kept because nobody has reviewed them yet)."""
        limit = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
        old = self._exec("SELECT id, state, decision, review FROM jobs WHERE updated_at < ?"
                         " AND state IN ('done', 'failed') ORDER BY updated_at", (limit,)).fetchall()  # fmt: skip
        waiting = [r["id"] for r in old if r["decision"] == "needs_review" and r["review"] is None]
        return [r["id"] for r in old if r["id"] not in set(waiting)], len(waiting)

    def purge(self, days: int, actor: str) -> dict:
        ids, waiting = self.expired(days)
        for job_id in ids:
            self.erase(job_id)
            self.audit(actor, "job.erased", job_id, reason="retention", days=days)
        if ids:
            self._exec("PRAGMA wal_checkpoint(TRUNCATE)")  # the log file still holds the old pages
        return {"erased": len(ids), "waiting_for_review": waiting}

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        d = dict(row)
        for key in ("result", "error", "review"):
            if d.get(key):
                d[key] = json.loads(d[key])
        return d

    def close(self) -> None:
        with self._lock:
            self._conn.close()
