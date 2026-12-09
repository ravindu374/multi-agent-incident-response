"""The gateway's memory: what ran (the ledger) and every decision it made (the audit log). One SQLite file.

    orders      kill-switch orders already carried out (an order is good once)
    executions  one row per stage the gateway let through, claimed BEFORE the backend is called (the
                INSERT is the claim: two calls for the same stage cannot both get it). Its key is
                run:stage:fingerprint and each ticket id is unique, so a stage never runs twice and a ticket
                is never used twice, even across restarts. "started" without "done" means the gateway stopped
                mid-stage: it is not run again (the health check decides what happened).
    audit       every call, allowed or refused, with the reasons. Append-only twice over: SQLite triggers
                refuse UPDATE and DELETE, and each entry carries the hash of the one before (a hash chain),
                so an entry edited behind the gateway's back breaks the chain (verify()).

The speed limit counts automatic actions in the executions table, so it holds across restarts too.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS executions (
    key TEXT PRIMARY KEY, ticket_id TEXT NOT NULL UNIQUE, run_id TEXT NOT NULL, incident_id TEXT NOT NULL,
    stage INTEGER NOT NULL, kind TEXT NOT NULL, operator TEXT, actions TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('started', 'done')), outcomes TEXT, healthy INTEGER,
    started REAL NOT NULL, finished REAL);
CREATE INDEX IF NOT EXISTS executions_run ON executions (run_id);
CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, entry TEXT NOT NULL,
                                  prev TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
"""
GENESIS = "0" * 64


class AlreadyClaimed(Exception):
    """This stage (or this ticket) is already in the ledger."""


def _chain(prev: str, at: str, entry: str) -> str:
    return hashlib.sha256(f"{prev}|{at}|{entry}".encode("utf-8")).hexdigest()


class Ledger:
    def __init__(self, path: Path | str, clock=time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # -- the ledger
    def claimed(self, key: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT status, outcomes, healthy, ticket_id FROM executions WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        return {"status": row[0], "outcomes": None if row[1] is None else json.loads(row[1]),
                "healthy": None if row[2] is None else bool(row[2]), "ticket_id": row[3]}

    def ticket_used(self, ticket_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM executions WHERE ticket_id = ?", (ticket_id,)).fetchone() is not None

    def claim(self, key: str, ticket_id: str, run_id: str, incident_id: str, stage: int, kind: str,
              operator: str | None, actions: list[dict]) -> None:
        try:
            self.db.execute("INSERT INTO executions (key, ticket_id, run_id, incident_id, stage, kind, operator, actions, "
                            "status, started) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'started', ?)",
                            (key, ticket_id, run_id, incident_id, stage, kind, operator, json.dumps(actions), self.clock()))
        except sqlite3.IntegrityError as exc:
            raise AlreadyClaimed(str(exc)) from exc

    def finish(self, key: str, outcomes: list[dict], healthy: bool | None) -> None:
        self.db.execute("UPDATE executions SET status = 'done', outcomes = ?, healthy = ?, finished = ? WHERE key = ?",
                        (json.dumps(outcomes), None if healthy is None else int(healthy), self.clock(), key))

    def actions_ran(self, run_id: str) -> list[dict]:
        """Every action of this run that the gateway let through, in order (for the health check)."""
        rows = self.db.execute("SELECT actions FROM executions WHERE run_id = ? ORDER BY started, stage", (run_id,))
        return [a for (actions,) in rows for a in json.loads(actions)]

    def last_health(self, run_id: str) -> bool | None:
        row = self.db.execute("SELECT healthy FROM executions WHERE run_id = ? AND status = 'done' "
                              "ORDER BY finished DESC LIMIT 1", (run_id,)).fetchone()
        return None if row is None or row[0] is None else bool(row[0])

    def automatic_since(self, since: float) -> list[dict]:
        """The automatic actions let through since this time (for the speed limit)."""
        rows = self.db.execute("SELECT actions FROM executions WHERE kind = 'policy' AND started >= ?", (since,))
        return [a for (actions,) in rows for a in json.loads(actions)]

    def claim_order(self, order_id: str) -> None:
        """A kill-switch order is good once (Block 9c)."""
        try:
            self.db.execute("INSERT INTO orders (id, at) VALUES (?, ?)", (order_id, self.clock()))
        except sqlite3.IntegrityError as exc:
            raise AlreadyClaimed(str(exc)) from exc

    # -- the audit log
    def audit(self, entry: dict[str, Any]) -> int:
        at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        text = json.dumps(entry, sort_keys=True, default=str)
        last = self.db.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        prev = last[0] if last else GENESIS
        cur = self.db.execute("INSERT INTO audit (at, entry, prev, hash) VALUES (?, ?, ?, ?)",
                              (at, text, prev, _chain(prev, at, text)))
        return int(cur.lastrowid)

    def entries(self, limit: int = 20, run_id: str | None = None) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT seq, at, entry FROM audit ORDER BY seq DESC").fetchall()
        out = []
        for seq, at, text in rows:
            entry = json.loads(text)
            if run_id is None or entry.get("run_id") == run_id:
                out.append({"seq": seq, "at": at, **entry})
                if len(out) >= limit:
                    break
        return out

    def verify(self) -> tuple[bool, int | None]:
        """(True, None) if the hash chain is intact, else (False, the first entry that does not fit)."""
        prev = GENESIS
        for seq, at, text, stored_prev, stored in self.db.execute("SELECT seq, at, entry, prev, hash FROM audit ORDER BY seq"):
            if stored_prev != prev or stored != _chain(prev, at, text):
                return False, seq
            prev = stored
        return True, None

    def counts(self) -> dict[str, int]:
        allowed = refused = 0
        for (text,) in self.db.execute("SELECT entry FROM audit"):
            entry = json.loads(text)
            if entry.get("tool") == "execute_stage":
                allowed += entry.get("allowed") is True
                refused += entry.get("allowed") is False
        return {"stages_run": allowed, "stages_refused": refused,
                "audit_entries": self.db.execute("SELECT COUNT(*) FROM audit").fetchone()[0]}
