import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from traceproof.approval_demo import CASES, propose, scenario
from traceproof.review import ReviewQueue


class ReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "example.sqlite3"
        self.queue = ReviewQueue(self.path, "checkout")
        self.addCleanup(self.queue.close)
        self.plan = propose(self.queue)

    def test_exact_preview_required(self):
        for forged in (
            replace(self.plan, target="another"),
            replace(self.plan, after_ms=101),
            replace(self.plan, query_id="other"),
            replace(self.plan, version=2),
        ):
            with self.subTest(forged=forged), self.assertRaisesRegex(ValueError, "content"):
                self.queue.review(forged, "r", 1000, approve=True)
        self.assertEqual(self.queue.review(self.plan, "r", 22, approve=True), "queued")

    def test_only_an_explicit_approval_can_enqueue(self):
        self.assertEqual(self.queue.dispatch("change-1", 21), "pending")
        with self.assertRaises(ValueError):
            self.queue.review(self.plan, "r", 23, approve="yes")
        with self.assertRaises(ValueError):
            self.queue.review(self.plan, " ", 23, approve=True)
        self.queue.review(self.plan, "r", 24, approve=False)
        self.assertEqual(self.queue.dispatch("change-1", 25), "declined")
        with self.assertRaises(ValueError):
            self.queue.review(self.plan, "r", 26, approve=True)

    def test_duplicate_proposals(self):
        self.assertEqual(self.queue.propose("change-1", "A", 100, 21), self.plan)
        with self.assertRaisesRegex(ValueError, "reused"):
            self.queue.propose("change-1", "A", 101, 21)
        self.assertEqual(len(self.queue.inspect("change-1")["history"]), 1)

    def test_expiration_and_refresh_guards(self):
        for name, reason in [
            ("expired_at_review", "expired"),
            ("expired_in_queue", "expired"),
            ("refresh_pending", "superseded"),
            ("changed_rule", "rule_changed"),
        ]:
            with self.subTest(name=name):
                row = scenario(name)
                self.assertEqual((row["status"], row["reason"]), ("blocked", reason))
                self.assertNotIn("applied", [r["stage"] for r in row["history"]])

    def test_ttl_is_inclusive(self):
        self.queue.review(self.plan, "r", 70, approve=True)
        self.assertEqual(self.queue.dispatch("change-1", 70), "applied")

    def test_earlier_refresh_blocks_approval(self):
        self.queue.start("B", 21)
        self.assertEqual(self.queue.review(self.plan, "r", 22, approve=True), "blocked")
        self.assertEqual(self.queue.inspect("change-1")["reason"], "superseded")

    def test_reopen_does_not_restore_old_evidence(self):
        self.queue.review(self.plan, "r", 21, approve=True)
        with closing(ReviewQueue(self.path, "checkout")) as other:
            other.start("B", 25)
        self.assertEqual(self.queue.dispatch("change-1", 30), "blocked")
        for target, ttl in [("another", 60), ("checkout", 70)]:
            with self.assertRaisesRegex(ValueError, "another target or policy"):
                ReviewQueue(self.path, target, ttl_ms=ttl)

    def test_workers_contend_for_same_operation(self):
        self.queue.review(self.plan, "r", 21, approve=True)
        barrier = Barrier(8, timeout=10)

        def worker(_):
            with closing(ReviewQueue(self.path, "checkout")) as other:
                barrier.wait()
                return other.dispatch("change-1", 30)

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(worker, range(8))), ["applied"] * 8)
        row = self.queue.inspect("change-1")
        self.assertEqual([r["stage"] for r in row["history"]], ["proposed", "queued", "applied"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT version,threshold FROM service").fetchone(), (2, 100)
            )

    def test_transaction_rolls_back_rule_write_on_ledger_error(self):
        self.queue.review(self.plan, "r", 21, approve=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER fail_test BEFORE INSERT ON audit WHEN NEW.stage='applied'
                        BEGIN SELECT RAISE(ABORT,'injected failure'); END""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "injected failure"):
                self.queue.dispatch("change-1", 30)
            self.assertEqual(
                db.execute("SELECT version,threshold FROM service").fetchone(), (1, 80)
            )
            self.assertEqual(self.queue.inspect("change-1")["status"], "queued")
            db.execute("DROP TRIGGER fail_test")
        self.assertEqual(self.queue.dispatch("change-1", 31), "applied")

    def test_post_change_observation_required(self):
        self.queue.review(self.plan, "r", 21, approve=True)
        self.queue.dispatch("change-1", 30)
        with self.assertRaisesRegex(ValueError, "new observation"):
            self.queue.verify("change-1", "A", 31)
        self.queue.start("B", 35)
        self.queue.result("B", 40, observed_ms=30, latency_ms=60)
        with self.assertRaisesRegex(ValueError, "new observation"):
            self.queue.verify("change-1", "B", 41)
        self.queue.start("C", 50)
        self.queue.result("C", 55, observed_ms=51, latency_ms=80)
        self.assertTrue(self.queue.verify("change-1", "C", 60)["within_slo"])
        self.assertEqual(self.queue.dispatch("change-1", 65), "verified")

    def test_drift_during_verification(self):
        self.queue.review(self.plan, "r", 21, approve=True)
        self.queue.dispatch("change-1", 30)
        self.queue.start("B", 40)
        self.queue.result("B", 45, observed_ms=41, latency_ms=110)
        second = self.queue.propose("change-2", "B", 120, 46)
        self.queue.review(second, "r", 47, approve=True)
        self.queue.dispatch("change-2", 48)
        with self.assertRaisesRegex(ValueError, "latest change"):
            self.queue.verify("change-1", "B", 49)
        self.queue.start("C", 50)
        self.queue.result("C", 55, observed_ms=51, latency_ms=110)
        result = self.queue.verify("change-1", "C", 60)
        self.assertFalse(result["rule_matches"])
        self.assertTrue(result["alert_cleared"])
        self.assertFalse(result["within_slo"])

    def test_same_observation_cannot_drive_a_second_rule_change(self):
        plan = self.queue.propose("change-2", "A", 90, 21)
        self.queue.review(plan, "r", 22, approve=True)
        self.queue.dispatch("change-2", 23)
        with self.assertRaisesRegex(ValueError, "latest change"):
            self.queue.propose("change-3", "A", 100, 24)

    def test_three_independent_postconditions(self):
        for name, cleared, healthy in [
            ("threshold_only", True, False),
            ("recovered", True, True),
            ("still_firing", False, False),
        ]:
            result = scenario(name)["outcome"]
            self.assertTrue(result["rule_matches"])
            self.assertEqual((result["alert_cleared"], result["within_slo"]), (cleared, healthy))
            self.assertEqual(result["root_cause"], "unresolved")

    def test_uncommitted_refresh_does_not_supersede_persisted_evidence(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER stop_refresh BEFORE INSERT ON evidence
                       BEGIN SELECT RAISE(ABORT,'no writes'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.queue.start("B", 35)
            db.execute("DROP TRIGGER stop_refresh")
        self.assertEqual(self.queue.review(self.plan, "r", 25, approve=True), "queued")
        self.assertEqual(self.queue.dispatch("change-1", 26), "applied")

    def test_invalid_event_does_not_advance_persisted_clock(self):
        with self.assertRaises(ValueError):
            self.queue.result("absent", 1000, observed_ms=21, latency_ms=95)
        self.assertEqual(self.queue.review(self.plan, "r", 22, approve=True), "queued")
        with self.assertRaisesRegex(ValueError, "clock regression"):
            self.queue.dispatch("change-1", 20)
        self.assertEqual(self.queue.inspect("change-1")["status"], "queued")

    def test_demo_is_reproducible(self):
        path = Path(__file__).resolve().parents[1] / "docs" / "approval.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), [scenario(n) for n in CASES])
