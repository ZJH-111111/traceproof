"""Exact counts under alternating states, with exhaustive replay as an oracle."""

import argparse
from collections.abc import Iterator

from .core import Record, evaluate


def schedules(
    count: int, issued: int = 0, pending: tuple[int, ...] = ()
) -> Iterator[tuple[int, ...]]:
    """Positive numbers issue requests, negative numbers complete them."""
    if issued == count and not pending:
        yield ()
    if issued < count:
        new = issued + 1
        for tail in schedules(count, new, pending + (new,)):
            yield (new, *tail)
    for key in pending:
        rest = tuple(item for item in pending if item != key)
        for tail in schedules(count, issued, rest):
            yield (-key, *tail)


def simulate(order: tuple[int, ...], *, by_generation: bool) -> Record:
    events = []
    starts = {}
    chosen = 0
    for ms, token in enumerate(order):
        key = abs(token)
        if token > 0:
            starts[key] = ms
            events.append(
                {"type": "call", "ms": ms, "id": str(key), "target": "demo", "tool": "health"}
            )
        else:
            if not by_generation or key == len(starts):
                chosen = key
            events.append(
                {
                    "type": "result",
                    "ms": ms,
                    "id": str(key),
                    "observed_ms": starts[key],
                    "state": "up" if key % 2 else "down",
                }
            )
    events.append(
        {
            "type": "claim",
            "ms": len(order),
            "cite": str(chosen),
            "state": "up" if chosen % 2 else "down",
        }
    )
    return evaluate(
        {
            "id": "sweep",
            "title": "并发回放",
            "target": "demo",
            "ttl_ms": len(order),
            "events": events,
        }
    )


def experiment(count: int) -> tuple[int, int, int, int]:
    """Replay both policies on every schedule; only suitable for small counts."""
    if count < 1:
        raise ValueError("at least one call required")
    total = wrong_state = stale_only = guarded = 0
    for order in schedules(count):
        total += 1
        naive = simulate(order, by_generation=False)
        # The fixture alternates up / down in request order. Compare the value
        # with the last request independently of the citation checker.
        expected_state = "up" if count % 2 else "down"
        if naive["events"][-1]["state"] != expected_state:
            wrong_state += 1
        elif not naive["ok"]:
            stale_only += 1
        guarded += not simulate(order, by_generation=True)["ok"]
    return total, wrong_state, stale_only, guarded


def exact_counts(count: int) -> tuple[int, int, int]:
    """Count schedules, wrong states and coincidentally correct stale answers.

    Prepend a new first call to each (n-1)-call schedule. In 2n-2 insertion
    slots its reply is not last: both the previous winner and the newest
    request shift by one, preserving their relative parity and identity.
    Only the final slot creates a new stale answer. It has the wrong state
    exactly when n is even.
    """
    if count < 1:
        raise ValueError("at least one call required")
    total, wrong, stale = 1, 0, 0
    for n in range(2, count + 1):
        slots = 2 * n - 2
        wrong = slots * wrong + (total if n % 2 == 0 else 0)
        stale = slots * stale + (total if n % 2 == 1 else 0)
        total *= slots + 1
    return total, wrong, stale


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=5, help="maximum number of calls (1..1000)")
    parser.add_argument("--verify", action="store_true", help="also replay through min(calls, 6)")
    args = parser.parse_args()
    if not 1 <= args.calls <= 1000:
        parser.error("--calls must be between 1 and 1000")
    if args.verify:
        for n in range(1, min(args.calls, 6) + 1):
            if experiment(n) != (*exact_counts(n), 0):
                raise RuntimeError(f"replay disagrees at n={n}")
            print(f"verified n={n}")
    print("calls  schedules  last:wrong-state  last:stale-only  last:current")
    for n in sorted({*range(1, min(args.calls, 5) + 1), args.calls}):
        total, wrong, stale = exact_counts(n)
        print(f"{n:5}  {total:9}  {wrong:16}  {stale:15}  {total - wrong - stale:12}")


if __name__ == "__main__":
    main()
