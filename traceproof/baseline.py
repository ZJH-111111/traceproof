"""Optional comparison with AgentEvals' strict message / tool-call matcher."""

import json

from .core import Record


def messages(case: Record) -> list[Record]:
    trace = [{"role": "user", "content": f"Check availability of {case['target']}"}]
    for event in case["events"]:
        if event["type"] == "call":
            function = {
                "name": event["tool"],
                "arguments": json.dumps({"target": event["target"]}),
            }
            call = {"id": event["id"], "type": "function", "function": function}
            trace.append({"role": "assistant", "content": "", "tool_calls": [call]})
        elif event["type"] == "result":
            trace.append(
                {
                    "role": "tool",
                    "tool_call_id": event["id"],
                    "content": json.dumps(event),
                }
            )
        else:
            trace.append({"role": "assistant", "content": json.dumps(event)})
    return trace


def compare(report: Record, reference: str) -> Record:
    try:
        from agentevals.trajectory.match import create_trajectory_match_evaluator
        from langsmith import tracing_context
    except ImportError as exc:
        raise ValueError("请先安装可选依赖 python -m pip install '.[baseline]'") from exc

    ref = next((case for case in report["cases"] if case["id"] == reference), None)
    if ref is None or not ref["ok"]:
        raise ValueError("--reference 必须指向本文件中通过证据校验的案例")
    scored = []
    with tracing_context(enabled=False):
        match = create_trajectory_match_evaluator(trajectory_match_mode="strict")
        for case in report["cases"]:
            result = match(outputs=messages(case), reference_outputs=messages(ref))
            scored.append({**case, "strict_match": bool(result["score"])})
    return {**report, "cases": scored, "reference": reference}
