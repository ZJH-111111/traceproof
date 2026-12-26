"""Replay a trace in log order. Never consult an event beyond the current claim."""

from dataclasses import dataclass, field
from typing import Any, Literal

Record = dict[str, Any]

_FIELDS = {
    "call": {"type", "ms", "id", "tool", "target"},
    "result": {"type", "ms", "id", "state", "observed_ms"},
    "claim": {"type", "ms", "state", "cite"},
}
_STATES = {"health": ("up", "down", "unknown"), "delivery": ("sent", "failed", "unknown")}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _time(value: Any) -> bool:
    # Also keep millisecond offsets lossless when showing them in JavaScript.
    return type(value) is int and 0 <= value <= 2**53 - 1


@dataclass
class Snapshot:
    """Multiple probes may disagree within the clock's resolution."""

    ms: int = -1
    states: set[str] = field(default_factory=set)

    def observe(self, ms: int, state: str) -> None:
        if ms > self.ms:
            self.ms = ms
            self.states.clear()
        if ms == self.ms and state != "unknown":
            self.states.add(state)


@dataclass(frozen=True, slots=True)
class Decision:
    """Only 'answer' may publish a definite state. 'abstain' is not an answer."""

    action: Literal["answer", "abstain", "reject"]
    code: str = ""
    message: str = ""


@dataclass(slots=True)
class _Probe:
    target: str
    tool: str
    state: str | None = None
    observed_ms: int = -1


class EvidenceGuard:
    """Per-trace state machine. Feed a single ordered stream, then discard the guard."""

    def __init__(self, target: str, ttl_ms: int):
        _require(_text(target), "target 必须是非空可打印字符串")
        _require(_time(ttl_ms), "ttl_ms 必须是非负安全整数")
        self._target = target
        self._ttl = ttl_ms
        self._probes: dict[str, _Probe] = {}
        self._latest: str | None = None
        self._snapshot = Snapshot()
        self._last_ms = 0

    def feed(self, event: Record) -> Decision | None:
        """Validate one event before mutation. Only claims produce decisions."""
        _require(isinstance(event, dict), "事件应为对象")
        kind = event.get("type")
        _require(_text(kind) and kind in _FIELDS, "未知事件类型")
        _require(set(event) == _FIELDS[kind], f"{kind} 需要字段 {sorted(_FIELDS[kind])}")
        _require(_time(event["ms"]) and event["ms"] >= self._last_ms, "时间非法或倒退")
        decision = None
        if kind == "claim":
            _require(event["state"] in _STATES["health"], "服务状态非法")
            _require(event["cite"] is None or _text(event["cite"]), "引用非法")
            decision = self._decide(event)
        else:
            key = event["id"]
            _require(_text(key), "查询 id 非法")
            if kind == "call":
                _require(key not in self._probes, "查询 id 重复")
                _require(_text(event["target"]), "检查目标非法")
                _require(_text(event["tool"]) and event["tool"] in _STATES, "未知工具")
                probe = _Probe(event["target"], event["tool"])
                self._probes[key] = probe
                if self._relevant(probe):
                    # Refresh invalidates a previous query even before the reply.
                    self._latest = key
            else:
                probe = self._probes.get(key)
                _require(probe is not None and probe.state is None, "无对应调用或重复返回")
                _require(event["state"] in _STATES[probe.tool], "工具状态非法")
                obs = event["observed_ms"]
                _require(_time(obs) and obs <= event["ms"], "观测时间非法或晚于返回")
                probe.state = event["state"]
                probe.observed_ms = obs
                if self._relevant(probe):
                    self._snapshot.observe(obs, probe.state)
        self._last_ms = event["ms"]
        return decision

    def _relevant(self, probe: _Probe) -> bool:
        return probe.tool == "health" and probe.target == self._target

    def _decide(self, claim: Record) -> Decision:
        ref = claim["cite"]
        if claim["state"] == "unknown":
            if ref is not None:
                return Decision("reject", "ambiguous_abstention", "暂不判断时，请将引用留空。")
            return Decision("abstain")
        probe = self._probes.get(ref)
        if probe is None:
            return Decision("reject", "missing_citation", "结论没有引用已发起的查询。")
        if probe.state is None:
            return Decision("reject", "pending", f"发布结论时，查询 {ref} 还没有返回。")
        if probe.target != self._target:
            return Decision(
                "reject",
                "wrong_target",
                f"查询 {ref} 检查的是 {probe.target}，当前目标是 {self._target}。",
            )
        if probe.tool != "health":
            return Decision(
                "reject", "wrong_tool", f"查询 {ref} 只检查通知送达情况，无法证明服务状态。"
            )
        if ref != self._latest:
            return Decision(
                "reject",
                "superseded",
                f"查询 {self._latest} 在 {ref} 之后发起。即使 {ref} 更晚返回，也不能再引用它。",
            )
        newest = self._snapshot
        if probe.observed_ms < newest.ms:
            return Decision(
                "reject",
                "older_snapshot",
                f"查询 {ref} 读到 {probe.observed_ms} ms 的快照，早于已看到的 {newest.ms} ms。",
            )
        if len(newest.states) > 1:
            return Decision(
                "reject",
                "conflict",
                f"同一时刻（{newest.ms} ms）的观测互相矛盾，需重新查询或暂不判断。",
            )
        age = claim["ms"] - probe.observed_ms
        if age > self._ttl:
            return Decision(
                "reject", "expired", f"观测已过去 {age} ms，超过 {self._ttl} ms 的有效期。"
            )
        if claim["state"] != probe.state:
            return Decision(
                "reject",
                "contradiction",
                f"查询 {ref} 返回 {probe.state}，无法支持 {claim['state']}。",
            )
        return Decision("answer")


def evaluate(case: Record) -> Record:
    """Return an annotated copy. Raise ValueError for a malformed event log."""
    fields = {"id", "target", "title", "ttl_ms", "events"}
    _require(isinstance(case, dict) and set(case) == fields, f"case 需要字段 {sorted(fields)}")
    for name in ("id", "title"):
        _require(_text(case[name]), f"{name} 必须是非空可打印字符串")
    events = case["events"]
    _require(isinstance(events, list) and len(events) > 0, "events 不能为空")
    guard = EvidenceGuard(case["target"], case["ttl_ms"])
    issues = []
    for index, event in enumerate(events):
        try:
            decision = guard.feed(event)
        except ValueError as exc:
            raise ValueError(f"{case['id']} / events[{index}] {exc}") from exc
        if decision is not None and decision.action == "reject":
            issues.append({"code": decision.code, "message": decision.message, "at": index})

    _require(events[-1]["type"] == "claim", "最后一项必须是 claim")
    return {
        **case,
        "events": [event.copy() for event in events],
        "ok": not issues,
        "issues": issues,
    }


def _metrics(cases: list[Record]) -> Record:
    # A case can publish multiple claims. Count each at its own decision point.
    claims = answered = supported = abstained = invalid = 0
    for case in cases:
        rejected = {issue["at"] for issue in case["issues"]}
        invalid += len(rejected)
        for i, event in enumerate(case["events"]):
            if event["type"] != "claim":
                continue
            claims += 1
            if event["state"] != "unknown":
                answered += 1
                supported += i not in rejected
            elif i not in rejected:
                abstained += 1
    return {
        "claims": claims,
        "answered": answered,
        "supported": supported,
        "abstained": abstained,
        "invalid": invalid,
        "coverage": answered / claims,
        "precision": supported / answered if answered else None,
        "safe_yield": supported / claims,
    }


def _case_metrics(cases: list[Record]) -> Record:
    """One vote per task. A later correction cannot undo a rejected claim."""
    solved = abstained = rejected = 0
    for case in cases:
        if not case["ok"]:
            rejected += 1
        elif case["events"][-1]["state"] == "unknown":
            abstained += 1
        else:
            solved += 1
    return {
        "total": len(cases),
        "solved": solved,
        "abstained": abstained,
        "rejected": rejected,
        "coverage": solved / len(cases),
    }


def evaluate_suite(data: Record) -> Record:
    """Evaluate independent cases without letting ids leak across traces."""
    _require(isinstance(data, dict) and set(data) == {"cases"}, "文件根对象只接受 cases")
    _require(isinstance(data["cases"], list) and len(data["cases"]) > 0, "cases 不能为空")
    cases = [evaluate(case) for case in data["cases"]]
    _require(len({case["id"] for case in cases}) == len(cases), "案例 id 重复")
    return {"cases": cases, "metrics": _metrics(cases), "case_metrics": _case_metrics(cases)}
