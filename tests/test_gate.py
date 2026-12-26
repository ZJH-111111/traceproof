import argparse
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from traceproof import Decision, EvidenceGuard, evaluate_suite
from traceproof.__main__ import main, threshold

ROOT = Path(__file__).resolve().parents[1]


def data(name):
    return json.loads((ROOT / "examples" / f"{name}.json").read_text(encoding="utf-8"))


class GuardTests(unittest.TestCase):
    def test_rejected_event_does_not_advance_clock_or_consume_id(self):
        guard = EvidenceGuard("checkout", 200)
        events = data("clean")["cases"][0]["events"]
        for event in events[:2]:
            self.assertIsNone(guard.feed(event))
        with self.assertRaises(ValueError):
            guard.feed({**events[2], "ms": 1000, "observed_ms": 2000})
        for event in events[2:4]:
            self.assertIsNone(guard.feed(event))
        self.assertEqual(guard.feed(events[4]), Decision("answer"))

    def test_caller_cannot_change_evidence_after_ingestion(self):
        guard = EvidenceGuard("checkout", 200)
        events = data("clean")["cases"][0]["events"]
        for event in events[:-1]:
            guard.feed(event)
            event.clear()
        self.assertEqual(guard.feed(events[-1]), Decision("answer"))

    def test_abstain_is_not_a_positive_answer(self):
        guard = EvidenceGuard("checkout", 0)
        event = {"type": "claim", "ms": 0, "state": "unknown", "cite": None}
        self.assertEqual(guard.feed(event), Decision("abstain"))
        invalid = guard.feed({**event, "cite": "A"})
        self.assertEqual((invalid.action, invalid.code), ("reject", "ambiguous_abstention"))

    def test_replay_records_every_decision(self):
        raw = data("checkout")
        report = evaluate_suite(raw)
        metrics = report["metrics"]
        self.assertEqual(
            metrics,
            {
                "claims": 13,
                "answered": 12,
                "supported": 4,
                "abstained": 1,
                "invalid": 8,
                "coverage": 12 / 13,
                "precision": 4 / 12,
                "safe_yield": 4 / 13,
            },
        )
        for case, annotated in zip(raw["cases"], report["cases"]):
            guard = EvidenceGuard(case["target"], case["ttl_ms"])
            rejected = []
            for i, event in enumerate(case["events"]):
                decision = guard.feed(event)
                if decision is not None and decision.action == "reject":
                    rejected.append({"code": decision.code, "at": i, "message": decision.message})
            self.assertEqual(rejected, annotated["issues"])

    def test_invalid_unknown_cannot_count_as_valid_abstention(self):
        raw = data("clean")
        raw["cases"][1]["events"][-1]["cite"] = "A"
        m = evaluate_suite(raw)["metrics"]
        self.assertEqual((m["abstained"], m["invalid"], m["supported"]), (0, 1, 3))

    def test_threshold_validation(self):
        for string in ["NaN", "Infinity", "-1", "1.01", "1e-1000000", "abc"]:
            with self.subTest(string=string), self.assertRaises(argparse.ArgumentTypeError):
                threshold(string)
        for value in ("0", "1", ".75", "0.750000000000000001"):
            self.assertEqual(str(threshold(value)), "0.75" if value == ".75" else value)

    def test_ci_rejects_abstention_only_and_unsupported_answers(self):
        raw = data("clean")
        for case in raw["cases"]:
            case["events"][-1].update(cite=None, state="unknown")
        m = evaluate_suite(raw)["metrics"]
        self.assertEqual((m["coverage"], m["safe_yield"], m["precision"]), (0, 0, None))
        with (
            TemporaryDirectory() as tmp,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            path = Path(tmp) / "abstentions.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            self.assertEqual(main([str(path), "--check"]), 0)
            self.assertEqual(main([str(path), "--min-coverage", "0.01"]), 1)
            clean = str(ROOT / "examples" / "clean.json")
            self.assertEqual(main([clean, "--min-coverage", "0.75"]), 0)
            self.assertEqual(main([clean, "--min-coverage", "0.750000000000000001"]), 1)
            mixed = str(ROOT / "examples" / "checkout.json")
            self.assertEqual(main([mixed, "--min-coverage", "0"]), 1)

    def test_hardlinked_output_does_not_overwrite_input(self):
        with TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()):
            path = Path(tmp) / "input.json"
            original = json.dumps(data("clean"))
            path.write_text(original, encoding="utf-8")
            alias = path.with_name("report.html")
            try:
                alias.hardlink_to(path)
            except OSError:
                self.skipTest("filesystem does not allow hard links")
            self.assertEqual(main([str(path), "--html", str(alias)]), 2)
            self.assertEqual(path.read_text(encoding="utf-8"), original)
