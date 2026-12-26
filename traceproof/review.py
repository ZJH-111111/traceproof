"""SQLite simulation of one latency alert. No credentials, network or external writes."""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from .core import EvidenceGuard, Record, _require, _text, _time

_SCHEMA = """
CREATE TABLE IF NOT EXISTS service (
    target TEXT PRIMARY KEY, slo INTEGER NOT NULL, ttl INTEGER NOT NULL,
    threshold INTEGER NOT NULL, version INTEGER NOT NULL, clock INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence (
    seq INTEGER PRIMARY KEY, event TEXT NOT NULL, query_id TEXT NOT NULL,
    kind TEXT NOT NULL, latency INTEGER, UNIQUE (query_id, kind)
);
CREATE TABLE IF NOT EXISTS operations (
    id TEXT PRIMARY KEY, plan TEXT NOT NULL, status TEXT NOT NULL,
    reviewer TEXT, reason TEXT, applied_ms INTEGER, outcome TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY, operation TEXT NOT NULL REFERENCES operations(id),
    ms INTEGER NOT NULL, stage TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS applied_clock ON operations(applied_ms);
"""


@dataclass(frozen=True)
class Plan:
    operation: str
    target: str
    version: int
    before_ms: int
    after_ms: int
    query_id: str
    latency_ms: int
    observed_ms: int
    created_ms: int


def _encode(plan: Plan) -> str:
    return json.dumps(asdict(plan), sort_keys=True, ensure_ascii=False)


class ReviewQueue:
    """One service per database. Use one connection per worker, and a shared logical clock."""

    def __init__(self, path: Path | str, target: str, *, slo_ms: int = 80, ttl_ms: int = 60):
        _require(_text(target) and _time(slo_ms) and _time(ttl_ms), "invalid service settings")
        self._db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self._db.row_factory = sqlite3.Row
        self._live = EvidenceGuard(target, ttl_ms)
        self._cursor = 0
        self._policy = (target, ttl_ms)
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.executescript(_SCHEMA)
            with self._transaction():
                row = self._db.execute("SELECT * FROM service").fetchone()
                if row is None:
                    self._db.execute(
                        "INSERT INTO service VALUES (?,?,?,?,1,0)", (target, slo_ms, ttl_ms, slo_ms)
                    )
                else:
                    _require(
                        (row["target"], row["slo"], row["ttl"]) == (target, slo_ms, ttl_ms),
                        "database belongs to another target or policy",
                    )
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _transaction(self):
        # No RPC is made under this lock. The simulated rule is in this same DB.
        try:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                yield
        except BaseException:
            # feed() may have advanced before SQL failed. Discard uncommitted memory.
            self._live = EvidenceGuard(*self._policy)
            self._cursor = 0
            raise

    def _tick(self, ms: int) -> sqlite3.Row:
        row = self._db.execute("SELECT * FROM service").fetchone()
        _require(_time(ms) and ms >= row["clock"], "invalid time or clock regression")
        self._db.execute("UPDATE service SET clock=?", (ms,))
        return row

    def _guard(self) -> EvidenceGuard:
        # Under the writer lock, catch up on observations from other connections.
        for entry in self._db.execute(
            "SELECT seq,event FROM evidence WHERE seq>? ORDER BY seq", (self._cursor,)
        ):
            self._live.feed(json.loads(entry["event"]))
            self._cursor = entry["seq"]
        return self._live

    def _record(self, event, latency=None):
        self._guard().feed(event)
        cursor = self._db.execute(
            "INSERT INTO evidence(event,query_id,kind,latency) VALUES (?,?,?,?)",
            (json.dumps(event), event["id"], event["type"], latency),
        )
        self._cursor = cursor.lastrowid

    def start(self, query_id: str, ms: int) -> None:
        with self._transaction():
            row = self._tick(ms)
            self._record(
                {
                    "type": "call",
                    "ms": ms,
                    "id": query_id,
                    "target": row["target"],
                    "tool": "health",
                },
            )

    def result(self, query_id: str, ms: int, *, observed_ms: int, latency_ms: int) -> None:
        _require(_time(latency_ms), "latency must be a nonnegative integer")
        with self._transaction():
            row = self._tick(ms)
            # Business health always uses the initial SLO, never the mutable alert threshold.
            self._record(
                {
                    "type": "result",
                    "ms": ms,
                    "id": query_id,
                    "observed_ms": observed_ms,
                    "state": "down" if latency_ms > row["slo"] else "up",
                },
                latency_ms,
            )

    def _sample(self, query_id: str) -> tuple[int, int]:
        _require(_text(query_id), "invalid query id")
        row = self._db.execute(
            "SELECT event,latency FROM evidence WHERE kind='result' AND query_id=?", (query_id,)
        ).fetchone()
        _require(row is not None, "no result for query")
        return row["latency"], json.loads(row["event"])["observed_ms"]

    def _check(self, query_id, state, ms):
        return self._guard().feed({"type": "claim", "ms": ms, "state": state, "cite": query_id})

    def _require_current_sample(self, observed: int) -> None:
        # A later operation may already have changed the rule being read back.
        latest = self._db.execute("SELECT MAX(applied_ms) FROM operations").fetchone()[0]
        _require(
            latest is None or observed > latest, "need a new observation after the latest change"
        )

    def _load(self, operation):
        row = self._db.execute("SELECT * FROM operations WHERE id=?", (operation,)).fetchone()
        _require(row is not None, "unknown operation")
        return row

    def _log(self, operation, ms, stage, detail=""):
        self._db.execute(
            "INSERT INTO audit(operation,ms,stage,detail) VALUES (?,?,?,?)",
            (operation, ms, stage, detail),
        )

    def propose(self, operation: str, query_id: str, after_ms: int, ms: int) -> Plan:
        _require(_text(operation) and _time(after_ms), "invalid operation or threshold")
        with self._transaction():
            stored = self._db.execute(
                "SELECT plan FROM operations WHERE id=?", (operation,)
            ).fetchone()
            if stored:
                plan = Plan(**json.loads(stored["plan"]))
                _require(
                    (query_id, after_ms) == (plan.query_id, plan.after_ms), "operation id reused"
                )
                return plan
            row = self._tick(ms)
            latency, observed = self._sample(query_id)
            self._require_current_sample(observed)
            decision = self._check(query_id, "down", ms)
            _require(decision.action == "answer", decision.code)
            _require(latency > row["threshold"], "alert is not firing")
            _require(after_ms != row["threshold"], "unchanged threshold")
            plan = Plan(
                operation,
                row["target"],
                row["version"],
                row["threshold"],
                after_ms,
                query_id,
                latency,
                observed,
                ms,
            )
            self._db.execute(
                "INSERT INTO operations(id,plan,status) VALUES (?,?,'pending')",
                (operation, _encode(plan)),
            )
            self._log(operation, ms, "proposed")
            return plan

    def _block_if_stale(self, row, plan: Plan, ms: int, stage: str) -> bool:
        if row["version"] != plan.version or row["threshold"] != plan.before_ms:
            reason = "rule_changed"
        else:
            reason = self._check(plan.query_id, "down", ms).code
        if not reason:
            return False
        self._db.execute(
            "UPDATE operations SET status='blocked',reason=? WHERE id=?", (reason, plan.operation)
        )
        self._log(plan.operation, ms, stage, reason)
        return True

    def review(self, plan: Plan, reviewer: str, ms: int, *, approve: bool) -> str:
        """Bind a human decision to the exact preview. Approval also enqueues the operation."""
        _require(
            _text(reviewer) and type(approve) is bool, "explicit decision and reviewer required"
        )
        with self._transaction():
            op = self._load(plan.operation)
            _require(_encode(plan) == op["plan"], "reviewed content differs from the stored plan")
            _require(op["status"] == "pending", "operation is not pending")
            row = self._tick(ms)
            self._db.execute(
                "UPDATE operations SET reviewer=? WHERE id=?", (reviewer, plan.operation)
            )
            if approve and self._block_if_stale(row, plan, ms, "blocked_at_review"):
                return "blocked"
            status = "queued" if approve else "declined"
            self._db.execute("UPDATE operations SET status=? WHERE id=?", (status, plan.operation))
            self._log(plan.operation, ms, status, reviewer)
            return status

    def dispatch(self, operation: str, ms: int) -> str:
        """Return the persisted state on retries. The local side effect commits with the journal."""
        with self._transaction():
            op = self._load(operation)
            if op["status"] != "queued":
                return op["status"]
            plan = Plan(**json.loads(op["plan"]))
            row = self._tick(ms)
            if self._block_if_stale(row, plan, ms, "blocked_at_dispatch"):
                return "blocked"
            changed = self._db.execute(
                "UPDATE service SET threshold=?,version=version+1 WHERE target=? AND version=?",
                (plan.after_ms, plan.target, plan.version),
            )
            _require(changed.rowcount == 1, "concurrent rule change")
            self._db.execute(
                "UPDATE operations SET status='applied',applied_ms=? WHERE id=?", (ms, operation)
            )
            self._log(operation, ms, "applied", f"v{plan.version + 1}")
            return "applied"

    def verify(self, operation: str, query_id: str, ms: int) -> Record:
        """Read the rule back, then evaluate a strictly post-change sample separately."""
        with self._transaction():
            op = self._load(operation)
            _require(op["status"] == "applied", "operation must be applied and unverified")
            plan = Plan(**json.loads(op["plan"]))
            row = self._tick(ms)
            latency, observed = self._sample(query_id)
            self._require_current_sample(observed)
            healthy = latency <= row["slo"]
            decision = self._check(query_id, "up" if healthy else "down", ms)
            _require(decision.action == "answer", decision.code)
            outcome = {
                "query_id": query_id,
                "observed_ms": observed,
                "latency_ms": latency,
                "readback_ms": row["threshold"],
                "readback_version": row["version"],
                "rule_matches": row["version"] == plan.version + 1
                and row["threshold"] == plan.after_ms,
                "alert_cleared": latency <= row["threshold"],
                "within_slo": healthy,
                "slo_ms": row["slo"],
                "root_cause": "unresolved",
            }
            self._db.execute(
                "UPDATE operations SET status='verified',outcome=? WHERE id=?",
                (json.dumps(outcome), operation),
            )
            self._log(operation, ms, "verified", query_id)
            return outcome

    def inspect(self, operation: str) -> Record:
        with self._transaction():
            op = dict(self._load(operation))
            op["plan"] = json.loads(op["plan"])
            op["outcome"] = json.loads(op["outcome"]) if op["outcome"] else None
            op["history"] = [
                dict(r)
                for r in self._db.execute(
                    "SELECT ms,stage,detail FROM audit WHERE operation=? ORDER BY seq", (operation,)
                )
            ]
            return op
