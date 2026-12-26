import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from traceproof.study import Trial, grid, policies, run, save
from traceproof.sweep import exact_counts, experiment


class CountingTests(unittest.TestCase):
    def test_closed_form_oracle(self):
        # Positions paired by request determine the issue order. If the
        # last-issued request returns last, its start must follow all starts.
        for n in (1, 2, 5, 10, 100, 1000):
            total, wrong, stale = exact_counts(n)
            self.assertEqual(total, math.factorial(2 * n) // (2**n * math.factorial(n)))
            self.assertEqual(total - wrong - stale, 2 ** (n - 1) * math.factorial(n - 1))

    def test_same_state_is_not_always_current(self):
        for n in range(1, 6):
            self.assertEqual((*exact_counts(n), 0), experiment(n))

    def test_nonpositive(self):
        for func in (exact_counts, experiment):
            with self.assertRaises(ValueError):
                func(0)


class PolicyTests(unittest.TestCase):
    def test_matched_population(self):
        self.assertEqual(len(set(grid())), 4096)

    def test_late_reply_cannot_change_earlier_selection(self):
        fast = policies(Trial(15, 80, 12, 4, 100).events())
        slow = policies(Trial(15, 80, 12, 52, 100).events())
        for name in ("last-return", "latest-call", "guard"):
            self.assertEqual(fast[name], slow[name])
        self.assertEqual(fast["refresh-15"].state, "up")
        self.assertIsNone(slow["refresh-15"].state)
        self.assertEqual(slow["refresh-15"].wait_ms, 15)
        self.assertEqual(slow["refresh-60"].state, "up")

    def test_valid_evidence_can_be_factually_wrong(self):
        trial = Trial(15, 8, 0, 4, 105)
        result = policies(trial.events())
        self.assertTrue(result["guard"].supported)
        self.assertNotEqual(result["guard"].state, trial.state_at(120))
        self.assertEqual(result["refresh-30"].retries, 0)
        self.assertEqual(result["always-30"].state, trial.state_at(120))

    def test_published_counters(self):
        rows = run()
        table = {r.policy: r for r in rows}
        self.assertEqual(table["last-return"].unsupported, 2816)
        self.assertEqual(table["guard"].answered, 1024)
        self.assertEqual(table["refresh-30"].answered, 3328)
        self.assertEqual(table["refresh-30"].wrong, 288)
        self.assertEqual(table["refresh-30"].unsupported, 0)
        self.assertEqual(table["always-30"].answered, 3072)
        self.assertEqual(table["always-30"].wrong, 0)
        for r in rows:
            self.assertEqual(r.trials, 4096)
            self.assertLessEqual(r.wrong, r.answered)
            self.assertLessEqual(r.unsupported, r.answered)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "results.csv"
            save(rows, path)
            artifact = Path(__file__).resolve().parents[1] / "docs" / "policies.csv"
            self.assertEqual(path.read_bytes(), artifact.read_bytes())
