"""Demonstrate the full review lifecycle without touching a live alerting system."""

import argparse
import json
from contextlib import closing
from pathlib import Path

from .core import Record
from .review import ReviewQueue


def propose(queue: ReviewQueue):
    queue.start("A", 0)
    queue.result("A", 15, observed_ms=10, latency_ms=95)
    return queue.propose("change-1", "A", 100, 20)


def scenario(name: str, *, interactive: bool = False) -> Record:
    with closing(ReviewQueue(":memory:", "checkout")) as queue:
        plan = propose(queue)
        consent = name != "declined"
        if interactive:
            print(f"Sandbox | {plan.target} v{plan.version} | {plan.operation}")
            print(f"Query {plan.query_id} sampled {plan.latency_ms} ms at t={plan.observed_ms} ms")
            print(f"Alert threshold: {plan.before_ms} -> {plan.after_ms} ms. SLO stays at 80 ms.")
            consent = input("Apply to the in-memory demo? [y/N] ").strip().lower() == "y"
        if name == "changed_rule":
            other = queue.propose("change-2", "A", 90, 21)
            queue.review(other, "reviewer-2", 22, approve=True)
        queue.review(
            plan,
            "operator" if interactive else "demo-reviewer",
            71 if name == "expired_at_review" else 23,
            approve=consent,
        )
        if name == "changed_rule":
            queue.dispatch("change-2", 24)
        if name == "refresh_pending":
            queue.start("B", 25)
        queue.dispatch(plan.operation, 71 if name == "expired_in_queue" else 30)
        if name == "redelivery":
            queue.dispatch(plan.operation, 31)
        followups = {"threshold_only": 95, "recovered": 60, "still_firing": 110, "redelivery": 95}
        if consent and name in followups:
            queue.start("C", 35)
            queue.result("C", 45, observed_ms=40, latency_ms=followups[name])
            queue.verify(plan.operation, "C", 50)
        return {"scenario": name, **queue.inspect(plan.operation)}


CASES = (
    "threshold_only",
    "recovered",
    "still_firing",
    "declined",
    "expired_at_review",
    "expired_in_queue",
    "refresh_pending",
    "changed_rule",
    "redelivery",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interactive", action="store_true", help="review one synthetic proposal")
    parser.add_argument("--json", type=Path, help="save proposal, approval and readback records")
    args = parser.parse_args()
    rows = (
        [scenario("threshold_only", interactive=True)]
        if args.interactive
        else [scenario(name) for name in CASES]
    )
    print("scenario            status      writes   cleared   within_slo   reason")
    for row in rows:
        outcome = row["outcome"] or {}
        writes = sum(item["stage"] == "applied" for item in row["history"])
        print(
            f"{row['scenario']:20}{row['status']:12}{writes:<9}"
            f"{outcome.get('alert_cleared', '-')!s:10}{outcome.get('within_slo', '-')!s:13}"
            f"{row['reason'] or '-'}"
        )
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
