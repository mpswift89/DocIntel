"""SQLite job store for asynchronous extraction and the human review queue.

One table, WAL mode, a process-local lock around writes. That is enough for one
service instance; see TUTORIAL.md ("Scaling out") for moving to Postgres + a queue.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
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
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class JobStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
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
