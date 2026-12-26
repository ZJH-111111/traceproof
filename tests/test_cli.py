import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from traceproof import evaluate_suite
from traceproof.__main__ import main, render
from traceproof.baseline import compare

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class CommandTests(unittest.TestCase):
    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return main(list(map(str, args)))

    def test_exit_codes(self):
        self.assertEqual(self.run_cli(EXAMPLES / "clean.json", "--check"), 0)
        self.assertEqual(self.run_cli(EXAMPLES / "checkout.json", "--check"), 1)
        self.assertEqual(self.run_cli(EXAMPLES / "checkout.json"), 0)
        self.assertEqual(self.run_cli(EXAMPLES / "missing.json"), 2)

    def test_duplicate_json_key_and_path_alias(self):
        with TemporaryDirectory() as dirname:
            path = Path(dirname) / "input.json"
            payload = (EXAMPLES / "clean.json").read_text(encoding="utf-8")
            path.write_text('{"cases": [],' + payload[1:], encoding="utf-8")
            self.assertEqual(self.run_cli(path), 2)
            path.write_text(payload, encoding="utf-8")
            self.assertEqual(self.run_cli(path, "--html", path), 2)
            self.assertEqual(path.read_text(encoding="utf-8"), payload)

    def test_reports_persist_on_rejection(self):
        with TemporaryDirectory() as dirname:
            html = Path(dirname) / "reports" / "index.html"
            data = Path(dirname) / "report.json"
            status = self.run_cli(
                EXAMPLES / "checkout.json", "--check", "--html", html, "--json", data
            )
            self.assertEqual(status, 1)
            report = json.loads(data.read_text(encoding="utf-8"))
            self.assertEqual(len(report["cases"]), 12)
            self.assertEqual(html.read_text(encoding="utf-8"), render(report))

    def test_html_escape(self):
        body = render({"cases": [{"title": "</script><script>alert(42)</script>"}]})
        self.assertNotIn("</script><script>alert", body)
        self.assertNotIn("__TRACE_DATA__", body)
        self.assertIn(r"\u003c/script>", body)

    @unittest.skipUnless(find_spec("agentevals"), "install the baseline extra")
    def test_strict_matches_both_answers(self):
        raw = json.loads((EXAMPLES / "checkout.json").read_text(encoding="utf-8"))
        report = evaluate_suite(raw)
        with self.assertRaises(ValueError):
            compare(report, "late-return")
        scored = compare(report, "fresh")["cases"]
        self.assertTrue(scored[0]["strict_match"])
        self.assertTrue(scored[1]["strict_match"])
        self.assertFalse(scored[0]["ok"])
        self.assertTrue(scored[1]["ok"])
        self.assertFalse(scored[3]["strict_match"])
