"""Time decisions as they are emitted. Run with python -m bench.decisions."""

import platform
from statistics import median
from time import perf_counter_ns

from traceproof import EvidenceGuard, evaluate


def fixture(n):
    events = []
    for i in range(n):
        t = i * 10
        key = str(i)
        events.extend(
            [
                {"type": "call", "id": key, "target": "demo", "tool": "health", "ms": t},
                {"type": "result", "id": key, "state": "up", "observed_ms": t, "ms": t + 1},
                {
                    "type": "claim",
                    "ms": t + 2,
                    "state": "down" if i % 10 == 9 else "up",
                    "cite": key,
                },
            ]
        )
    return {"id": "live", "title": "Benchmark", "target": "demo", "ttl_ms": 50, "events": events}


def recheck_prefix(case):
    # Baseline when only an end-of-trace API is available at each publish point.
    partial = {**case, "events": []}
    blocked = []
    for i, event in enumerate(case["events"]):
        partial["events"].append(event)
        if event["type"] == "claim":
            issues = evaluate(partial)["issues"]
            if issues and issues[-1]["at"] == i:
                blocked.append(i)
    return blocked


def incremental(case):
    guard = EvidenceGuard(case["target"], case["ttl_ms"])
    blocked = []
    for i, event in enumerate(case["events"]):
        decision = guard.feed(event)
        if decision is not None and decision.action == "reject":
            blocked.append(i)
    return blocked


def offline(case):
    return [issue["at"] for issue in evaluate(case)["issues"]]


def main():
    print(
        platform.python_implementation(),
        platform.python_version(),
        platform.system(),
        platform.machine(),
    )
    print("n  mode            median_ms   five individual runs (ms)")
    for size in (50, 100, 200):
        case = fixture(size)
        expected = list(range(29, size * 3, 30))
        times = {recheck_prefix: [], incremental: [], offline: []}
        for i in range(6):
            for fn in times if i % 2 == 0 else reversed(times):
                start = perf_counter_ns()
                rejected = fn(case)
                elapsed = (perf_counter_ns() - start) / 1_000_000
                if rejected != expected:
                    raise RuntimeError(f"{fn.__name__} returned different decisions")
                if i:
                    times[fn].append(elapsed)
        for fn, runs in times.items():
            print(
                f"{size:3} {fn.__name__:16} {median(runs):8.3f}   "
                + " ".join(f"{v:.3f}" for v in runs)
            )


if __name__ == "__main__":
    main()
