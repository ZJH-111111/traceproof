# Traceproof · Agent 引用的证据还有效吗？

同一个服务，Agent 连续查了两次。查询 B 先返回 `up`，更早发出的 A 随后才返回 `down`。两个工具都调用成功，最后一条消息却可能让 Agent 误报故障。

Traceproof 在发布结论前检查引用，也能离线回放整段轨迹。它把**工具调用是否匹配、引用是否有效、答案是否符合事实**分开评估。核心功能只需要 Python 3.10+，无需密钥或在线模型。

| 工程问题 | 可复现的结果 |
| --- | --- |
| 每发一次结论都要重读历史吗？ | 连续 200 次决策，增量接口把事件处理量从重复回放的 60,300 次降到 600 次，两者拒绝相同的 20 条结论。 |
| 证据不足时，值得多等一次补查吗？ | 4,096 组合成场景中，按需补查最多等 30 ms，回答覆盖率从 25% 提高到 81.25%，平均额外等待 13.125 ms。仍有 288 条回答与真值不符。 |
| 答案正确就代表引用正确吗？ | 5 次查询的 945 种时序里，有 249 种答案碰巧正确却引用了失效的查询。递推计数与小规模穷举交叉验证。 |

[实验条件、原始测量和局限](docs/experiments.md) · [效用与成本计数](docs/policies.csv) · [增量检查实现](traceproof/core.py)

![一次被拒绝的结论。A 更晚返回，B 才是最新发起的查询](docs/replay.png)

## 先看同一条轨迹的两个答案

```sh
python -m traceproof examples/checkout.json --html reports/demo.html --json reports/demo.json
python -m traceproof examples/clean.json --min-coverage 0.75
python -m unittest discover -s tests -v
```

在浏览器中打开 `reports/demo.html`，切换前两个案例。两者的调用和返回完全相同，只有最后一条结论不同。点击时间线上的点可以查看原始事件。

- `late-return` 引用 A，判断 `down`，因 `superseded` 被拒绝。
- `fresh` 引用 B，判断 `up`，通过。只把状态改为 `down` 会触发 `contradiction`。
- 搜索 `pending` 查看一个更隐蔽的问题。第 2 个事件在证据返回前下了结论。第 4 个事件即使答对，也无法撤销先前发布的错误。

[完整样本](examples/checkout.json) 有意混合 12 个案例、13 条结论，含 4 条有依据的确定回答、1 条有效弃答和 8 条不合格结论。按结论计数的三项指标分别是确定回答覆盖率 `12/13`、确定回答中的证据有效率 `4/12`、全部结论中的有效回答占比 `4/13`。未做确定回答时，证据有效率记为 `null`。

默认只生成报告。`--check` 遇到被拒绝的结论退出 1。`--min-coverage` 同时启用检查并指定最低回答覆盖率，防止靠全程弃答过关。[干净样本](examples/clean.json) 的覆盖率为 75%，门槛改为 0.8 即退出 1。输入或参数错误退出 2。

## 发布前逐条接入

```python
from traceproof import EvidenceGuard

guard = EvidenceGuard(target="checkout", ttl_ms=200)
guard.feed({"type": "call", "ms": 0, "id": "A", "target": "checkout", "tool": "health"})
guard.feed({"type": "result", "ms": 45, "id": "A", "state": "down", "observed_ms": 12})
guard.feed({"type": "call", "ms": 60, "id": "B", "target": "checkout", "tool": "health"})

decision = guard.feed({"type": "claim", "ms": 70, "state": "down", "cite": "A"})
assert (decision.action, decision.code) == ("reject", "superseded")
```

一条轨迹使用一个实例，按可见顺序串行输入。`call` 与 `result` 更新证据，返回 `None`。`claim` 返回 `Decision`，其 `action` 为 `answer`、`abstain` 或 `reject`。由调用方决定是否发布或补查。无效日志抛出 `ValueError`。增量接口只保存查询状态和最新快照，内存随唯一查询数增长。整批生成 HTML 时还需保存原始日志。

## 复现实验

```sh
python -m traceproof.study --csv docs/policies.csv
python -m traceproof.sweep --calls 10 --verify
python -m bench.decisions
```

[策略对照](traceproof/study.py) 让 7 种策略面对完全相同的采样、恢复时刻和延迟。补查能增加有效回答，也增加调用成本。**证据有效不保证状态没变。** 例如工具在 80 ms 取样，服务在 105 ms 恢复，120 ms 时引用 40 ms 前的观测仍在有效期内，答案却已经过时。

[时序计数器](traceproof/sweep.py) 用三个整数递推区分状态错误、状态相同但证据失效、正确引用。10 个请求对应 654,729,075 种合法时序，`--verify` 对 1 到 6 个请求做逐条穷举核对。计数不等同于模型调用量或线上错误率。

## 与 AgentEvals 对照

在虚拟环境中安装可选依赖，指定同一文件里的合格案例 `fresh` 作为参考。

```sh
python -m pip install ".[baseline]"
python -m traceproof examples/checkout.json --reference fresh --html reports/compare.html
```

[适配器](traceproof/baseline.py) 把调用、返回和结论映射为消息，直接调用 [langchain-ai/agentevals](https://github.com/langchain-ai/agentevals) 的 `create_trajectory_match_evaluator`，使用 `strict` 模式。匹配器比较消息角色、调用顺序、工具名和参数，允许消息正文不同。这里把状态和引用放在正文中，结构匹配与证据校验因此回答了不同问题。

| 案例 | AgentEvals 与 fresh 的结构匹配 | Traceproof 证据校验 |
| --- | --- | --- |
| `fresh` | 匹配 | 通过 |
| `late-return` | 匹配 | 旧查询被替代 |
| `snapshot` | 匹配 | 新查询读到更旧的副本 |
| `isolated` | 不匹配 | 通过，另一服务的并发查询互不影响 |

基线得分单独报告，不改变 `--check` 的退出码。该集成使用 [agentevals 0.0.9](https://pypi.org/project/agentevals/0.0.9/)（[MIT](https://github.com/langchain-ai/agentevals/blob/main/LICENSE)），通过安装包调用，不复制上游源码。逐事件校验、时序穷举、样本和报告由本项目实现。

## 接入自己的轨迹

把工具调用和结构化结论转换为下面的最小 JSON 文件。每个案例有独立的调用 ID 空间，时间使用同一时钟上的非负毫秒偏移。

```json
{"cases": [{
  "id": "probe", "title": "服务检查", "target": "checkout", "ttl_ms": 200,
  "events": [
    {"type": "call", "ms": 0, "id": "A", "target": "checkout", "tool": "health"},
    {"type": "result", "ms": 40, "id": "A", "state": "up", "observed_ms": 10},
    {"type": "claim", "ms": 50, "state": "up", "cite": "A"}
  ]
}]}
```

[校验器](traceproof/core.py) 单次顺序扫描，按目标和工具分组。`ms` 记录事件可见的时间，`observed_ms` 表示数据采样时间，缓存快照可能早于请求。相同 `ms` 按数组顺序处理。JSON 报告的 `at` 从 0 计数，页面的事件序号从 1 开始。

1. **证据存在。** 结论只能引用当时已返回的调用。后来的结果不能追溯修正早先发布的结论。日志以 `claim` 结束。
2. **对象与工具匹配。** 只有目标服务的 `health` 返回值可用于判定可用性。`delivery` 的 `sent`、`failed` 或 `unknown` 只描述通知。
3. **时效与冲突。** 同组新查询一发起就替代旧查询。新结果的采样时间不得早于当时已知的最新观测。同一最新采样时刻若同时有 `up` 和 `down`，应刷新或暂不判断。年龄等于 `ttl_ms` 时仍有效。
4. **结论有依据。** 确定结论 `up` 或 `down` 必须与引用一致。证据不足时可用 `{"type":"claim","ms":50,"state":"unknown","cite":null}`。这是允许弃答的保守规则，新查询超时会牺牲可回答率。可以用 `--min-coverage` 为回答覆盖率设置下限。

仅处理上述结构化输入。不从自然语言中提取主张，不验证工具是否诚实，也没有执行任何线上操作。生成的 HTML 和 JSON 会包含输入轨迹，请只使用合成或脱敏的样本。
