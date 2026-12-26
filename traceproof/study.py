"""Matched replay of decision policies with ground truth hidden from the guard."""

import argparse
import csv
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path

from .core import EvidenceGuard, Record

DEADLINE = 120
TTL = 60


@dataclass(frozen=True)
class Trial:
    # All times are milliseconds on one simulated clock.
    a_delay: int
    b_delay: int
    b_cache_age: int
    refresh_delay: int
    recovery_ms: int

    def state_at(self, ms: int) -> str:
        return "up" if ms >= self.recovery_ms else "down"

    def events(self) -> list[Record]:
        events = []
        for key, start, delay, age in (
            ("A", 40, self.a_delay, 0),
            ("B", 80, self.b_delay, self.b_cache_age),
            ("C", DEADLINE, self.refresh_delay, 0),
        ):
            observed = start - age
            events.append(
                {"type": "call", "id": key, "ms": start, "tool": "health", "target": "checkout"}
            )
            events.append(
                {
                    "type": "result",
                    "id": key,
                    "ms": start + delay,
                    "state": self.state_at(observed),
                    "observed_ms": observed,
                }
            )
        return sorted(events, key=lambda event: event["ms"])


def grid():
    """Full factorial design. Each parameter tuple gets equal weight."""
    for params in product(
        (15, 45, 75, 105), (8, 24, 42, 80), (0, 12, 45, 64), (4, 12, 24, 52), range(5, 160, 10)
    ):
        yield Trial(*params)


@dataclass(frozen=True)
class Outcome:
    state: str | None
    supported: bool = False
    retries: int = 0
    wait_ms: int = 0


def _answer(guard: EvidenceGuard, result: Record | None, ms: int) -> Outcome:
    if result is None:
        return Outcome(None)
    decision = guard.feed(
        {"type": "claim", "ms": ms, "state": result["state"], "cite": result["id"]}
    )
    return Outcome(result["state"], decision.action == "answer")


def policies(events: list[Record]) -> dict[str, Outcome]:
    """Never inspect the recovery timestamp. C is a counterfactual, billed only if issued."""
    guard = EvidenceGuard("checkout", TTL)
    last = latest = None
    for event in events:
        if event["ms"] > DEADLINE:
            break
        if event["id"] == "C":
            continue
        guard.feed(event)
        if event["type"] == "result":
            last = event
            if event["id"] == "B":
                latest = event

    candidate = _answer(guard, latest, DEADLINE)
    outcomes = {
        "last-return": _answer(guard, last, DEADLINE),
        "latest-call": candidate,
        "guard": candidate if candidate.supported else Outcome(None),
    }
    # A claim never changes evidence. For a rejected/missing answer, try exactly
    # one uncached sample as of the original deadline; do not move the target.
    for key, budget in (
        ("refresh-15", 15),
        ("refresh-30", 30),
        ("refresh-60", 60),
        ("always-30", 30),
    ):
        if key != "always-30" and candidate.supported:
            outcomes[key] = candidate
            continue
        wait, state = budget, None
        retry_guard = EvidenceGuard("checkout", TTL)
        for event in events:
            if event["ms"] > DEADLINE + budget:
                break
            retry_guard.feed(event)
            if event["id"] == "C" and event["type"] == "result":
                answer = _answer(retry_guard, event, event["ms"])
                wait = event["ms"] - DEADLINE
                if answer.supported:
                    state = answer.state
                break
        outcomes[key] = Outcome(state, state is not None, retries=1, wait_ms=wait)
    return outcomes


@dataclass
class Summary:
    policy: str
    trials: int = 0
    answered: int = 0
    unsupported: int = 0
    wrong: int = 0
    retries: int = 0
    wait_ms: int = 0

    def record(self, outcome: Outcome, truth: str) -> None:
        self.trials += 1
        self.retries += outcome.retries
        self.wait_ms += outcome.wait_ms
        if outcome.state is not None:
            self.answered += 1
            self.unsupported += not outcome.supported
            self.wrong += outcome.state != truth


def run() -> list[Summary]:
    rows = {}
    for trial in grid():
        choices = policies(trial.events())
        truth = trial.state_at(DEADLINE)
        for name, outcome in choices.items():
            if name not in rows:
                rows[name] = Summary(name)
            rows[name].record(outcome, truth)
    return list(rows.values())


def save(rows: list[Summary], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(asdict(rows[0])), lineterminator="\n")
        writer.writeheader()
        writer.writerows(asdict(row) for row in rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="save exact counters")
    args = parser.parse_args()
    rows = run()
    print("policy       trials  coverage  unsupported  wrong  wrong/answers  retries  mean wait")
    for r in rows:
        error = f"{r.wrong / r.answered:.2%}" if r.answered else "n/a"
        print(
            f"{r.policy:13}{r.trials:6}  {r.answered / r.trials:8.2%}  {r.unsupported:11}"
            f"  {r.wrong:5}  {error:>13}  {r.retries:7}  {r.wait_ms / r.trials:6.3f} ms"
        )
    if args.csv:
        save(rows, args.csv)


if __name__ == "__main__":
    main()
