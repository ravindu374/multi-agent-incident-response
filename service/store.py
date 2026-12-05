"""Block 8 - What the service must not forget across a restart, in one SQLite file (stdlib sqlite3).

    runs        each run's summary and the controller's record (the dashboard lists them after a restart)
    approvals   approval requests and decisions (a pending one stays decidable after a restart)
    events      every step of every run, in order (the live feed replays them after a restart)
    executions  the execution ledger: a stage's actions are written "started" BEFORE the executor is called
                and "done" (with the outcomes) after. A run resumed after a crash finds "started" without
                "done" and does NOT run those actions again: whether they took effect is left to the
                health check. So a state-changing action never runs twice.

The workflow's own state (where each run is in its graph) is LangGraph's checkpoint file, next to this one.
Writes are small and few per step, so the file is opened once, in WAL mode, with autocommit.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, data TEXT NOT NULL, resolution TEXT, execution TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS approvals (id TEXT PRIMARY KEY, run_id TEXT NOT NULL, stage INTEGER NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS approvals_run ON approvals (run_id, stage);
CREATE TABLE IF NOT EXISTS events (run_id TEXT NOT NULL, seq INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY (run_id, seq));
CREATE TABLE IF NOT EXISTS executions (key TEXT PRIMARY KEY, status TEXT NOT NULL CHECK (status IN ('started', 'done')),
                                       outcomes TEXT, at TEXT NOT NULL);
"""


class RunStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # -- runs, approvals, events
    def save_run(self, run_id: str, data: dict, resolution: dict | None = None, execution: list | None = None) -> None:
        self.db.execute(
            "INSERT INTO runs (id, data, resolution, execution) VALUES (?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
            "data = excluded.data, resolution = COALESCE(excluded.resolution, runs.resolution), execution = excluded.execution",
            (run_id, json.dumps(data), None if resolution is None else json.dumps(resolution), json.dumps(execution or [])))

    def save_approval(self, approval_id: str, run_id: str, stage: int, data: dict) -> None:
        self.db.execute("INSERT INTO approvals (id, run_id, stage, data) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (id) DO UPDATE SET data = excluded.data", (approval_id, run_id, stage, json.dumps(data)))

    def add_event(self, run_id: str, seq: int, data: dict) -> None:
        self.db.execute("INSERT OR IGNORE INTO events (run_id, seq, data) VALUES (?, ?, ?)", (run_id, seq, json.dumps(data)))

    def runs(self) -> list[tuple[dict, dict | None, list]]:
        rows = self.db.execute("SELECT data, resolution, execution FROM runs").fetchall()
        return [(json.loads(d), None if r is None else json.loads(r), json.loads(e)) for d, r, e in rows]

    def approvals(self) -> list[dict]:
        return [json.loads(d) for (d,) in self.db.execute("SELECT data FROM approvals")]

    def events(self, run_id: str) -> list[dict]:
        rows = self.db.execute("SELECT data FROM events WHERE run_id = ? ORDER BY seq", (run_id,))
        return [json.loads(d) for (d,) in rows]

    # -- the execution ledger
    def execution(self, key: str) -> tuple[str, list[dict] | None] | None:
        row = self.db.execute("SELECT status, outcomes FROM executions WHERE key = ?", (key,)).fetchone()
        return None if row is None else (row[0], None if row[1] is None else json.loads(row[1]))

    def execution_started(self, key: str) -> None:
        self.db.execute("INSERT INTO executions (key, status, at) VALUES (?, 'started', ?)", (key, _now()))

    def execution_done(self, key: str, outcomes: list[dict[str, Any]]) -> None:
        self.db.execute("UPDATE executions SET status = 'done', outcomes = ?, at = ? WHERE key = ?",
                        (json.dumps(outcomes), _now(), key))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
