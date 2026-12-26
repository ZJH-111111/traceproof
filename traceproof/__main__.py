"""Command-line runner. Malformed input is distinct from a rejected claim."""

import argparse
import json
import sys
from decimal import Decimal, InvalidOperation
from importlib.resources import files
from pathlib import Path

from .core import Record, evaluate_suite


def unique_fields(pairs: list[tuple[str, object]]) -> Record:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("JSON 对象存在重复字段")
    return data


def render(report: Record) -> str:
    template = files("traceproof").joinpath("report.html").read_text(encoding="utf-8")
    data = json.dumps(report, ensure_ascii=True).replace("<", r"\u003c")
    return template.replace("__TRACE_DATA__", data)


def write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def threshold(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("expected a ratio between 0 and 1") from exc
    if (
        not value.is_finite()
        or not 0 <= value <= 1
        or len(text) > 32
        or value.as_tuple().exponent < -18
    ):
        raise argparse.ArgumentTypeError("expected 0..1 with up to 18 decimal places")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay and check agent claims offline.")
    parser.add_argument("input", type=Path, help="trace suite in JSON")
    parser.add_argument("--html", type=Path, help="interactive offline report")
    parser.add_argument("--json", type=Path, help="machine-readable results")
    parser.add_argument("--reference", metavar="ID", help="compare to this case via AgentEvals")
    parser.add_argument("--check", action="store_true", help="return 1 for any rejected claim")
    parser.add_argument(
        "--min-coverage",
        type=threshold,
        metavar="RATIO",
        help="require this share of definite claims (0..1), implies --check",
    )
    args = parser.parse_args(argv)
    try:
        paths = [p.resolve() for p in (args.input, args.json, args.html) if p]
        if len(set(paths)) != len(paths) or any(
            p.exists() and q.exists() and p.samefile(q)
            for i, p in enumerate(paths)
            for q in paths[:i]
        ):
            raise ValueError("输入和各输出文件必须使用不同路径")
        raw = args.input.read_text(encoding="utf-8-sig")
        report = evaluate_suite(json.loads(raw, object_pairs_hook=unique_fields))
        if args.reference:
            from .baseline import compare

            report = compare(report, args.reference)
        if args.json:
            write(args.json, json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        if args.html:
            write(args.html, render(report))
    except (OSError, ValueError, RecursionError) as exc:
        print(f"traceproof: {exc}", file=sys.stderr)
        return 2

    rejected = 0
    for case in report["cases"]:
        rejected += not case["ok"]
        status = "PASS" if case["ok"] else "FAIL"
        if case["ok"] and case["events"][-1]["state"] == "unknown":
            status = "ABSTAIN"
        baseline = ""
        if "strict_match" in case:
            baseline = f" strict={case['strict_match']}"
        reasons = ", ".join(f"{i['code']}@{i['at']}" for i in case["issues"])
        print(f"{status} {case['id']}{baseline} {reasons}".rstrip())
    print(f"{len(report['cases'])} cases, {rejected} rejected")
    m = report["metrics"]
    precision = f"{m['precision']:.2%}" if m["precision"] is not None else "n/a"
    print(
        f"{m['claims']} claims | coverage={m['coverage']:.2%} "
        f"supported/answered={precision} supported/all={m['safe_yield']:.2%}"
    )
    if args.min_coverage is not None:
        num, den = args.min_coverage.as_integer_ratio()
        if m["answered"] * den < m["claims"] * num:
            print(
                f"coverage below {args.min_coverage}: {m['answered']}/{m['claims']}",
                file=sys.stderr,
            )
            return 1
        return int(rejected > 0)
    return int(args.check and rejected > 0)


if __name__ == "__main__":
    sys.exit(main())
