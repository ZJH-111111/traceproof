import json
import unittest
from copy import deepcopy
from pathlib import Path

from traceproof import evaluate, evaluate_suite
from traceproof.sweep import experiment, schedules

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def load(name="checkout"):
    return json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.cases = {c["id"]: c for c in load()["cases"]}
        self.fresh = self.cases["fresh"]

    def test_golden_cases(self):
        expected = {
            "late-return": ["superseded"],
            "fresh": [],
            "expired": ["expired"],
            "other-target": ["wrong_target"],
            "delivery": ["wrong_tool"],
            "in-flight": [],
            "made-up": ["missing_citation"],
            "reversed": ["contradiction"],
            "isolated": [],
            "pending": ["pending"],
            "at-limit": [],
            "snapshot": ["older_snapshot"],
        }
        report = evaluate_suite(load())
        self.assertEqual(
            {c["id"]: [i["code"] for i in c["issues"]] for c in report["cases"]}, expected
        )

    def test_no_retroactive_fix(self):
        annotated = evaluate(self.cases["pending"])
        self.assertFalse(annotated["ok"])
        self.assertEqual(annotated["issues"][0]["at"], 1)

    def test_equal_timestamps_follow_log_order(self):
        case = self.cases["pending"]
        case["events"][1]["ms"] = case["events"][2]["ms"]
        self.assertFalse(evaluate(case)["ok"])

    def test_ttl_is_inclusive_and_uses_observation_time(self):
        case = self.cases["at-limit"]
        self.assertTrue(evaluate(case)["ok"])
        case["events"][-1]["ms"] += 1
        self.assertEqual(evaluate(case)["issues"][0]["code"], "expired")

    def test_new_request_invalidates_old_even_if_pending(self):
        case = self.cases["in-flight"]
        case["events"][-1].update(state="up", cite="A")
        self.assertEqual(evaluate(case)["issues"][0]["code"], "superseded")

    def test_unrelated_tool_does_not_invalidate_health(self):
        case = self.cases["isolated"]
        case["events"][1].update(tool="delivery", target="checkout")
        case["events"][3].update(state="failed")
        self.assertTrue(evaluate(case)["ok"])

    def test_abstention_is_explicit(self):
        case = self.cases["in-flight"]
        case["events"][-1]["cite"] = "A"
        self.assertEqual(evaluate(case)["issues"][0]["code"], "ambiguous_abstention")

    def test_malformed_logs_are_not_rejections(self):
        for index, patch in [
            (0, {"tool": ["health"]}),
            (0, {"ms": True}),
            (1, {"id": "A"}),
            (2, {"observed_ms": 10000}),
            (2, {"id": "not-started"}),
            (2, {"state": "sent"}),
            (3, {"id": "B"}),
            (4, {"ms": 90}),
            (4, {"cite": ""}),
            (4, {"extra": "not allowed"}),
        ]:
            with self.subTest(index=index, patch=patch), self.assertRaises(ValueError):
                case = deepcopy(self.fresh)
                case["events"][index].update(patch)
                evaluate(case)

    def test_conflicting_samples_at_equal_time_need_a_refresh(self):
        events = self.fresh["events"]
        events[3]["observed_ms"] = events[2]["observed_ms"]
        self.assertEqual(evaluate(self.fresh)["issues"][0]["code"], "conflict")
        events[-1:] = [
            {"type": "call", "id": "C", "ms": 122, "target": "checkout", "tool": "health"},
            {"type": "result", "id": "C", "ms": 142, "observed_ms": 124, "state": "up"},
            {"type": "claim", "ms": 143, "cite": "C", "state": "up"},
        ]
        self.assertTrue(evaluate(self.fresh)["ok"])

    def test_report_is_independent_of_original_log(self):
        report = evaluate(self.fresh)
        self.fresh["events"][-1]["cite"] = "bad"
        self.assertEqual(report["events"][-1]["cite"], "B")

    def test_missing_claim(self):
        self.fresh["events"].pop()
        with self.assertRaises(ValueError):
            evaluate(self.fresh)

    def test_no_empty_or_duplicate_cases(self):
        for cases in ([], [self.fresh, self.fresh], [None]):
            with self.subTest(cases=cases), self.assertRaises(ValueError):
                evaluate_suite({"cases": cases})

    def test_enumeration(self):
        orders = list(schedules(5))
        self.assertEqual(len(set(orders)), 945)
        for order in orders:
            self.assertEqual([i for i in order if i > 0], list(range(1, 6)))
            for key in range(1, 6):
                self.assertLess(order.index(key), order.index(-key))
        self.assertEqual(experiment(5), (945, 312, 249, 0))
        self.assertEqual(experiment(2), (3, 1, 0, 0))
