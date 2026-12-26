# Traceproof · 从 Agent 的证据到审批后的执行

排障 Agent 提议把告警阈值从 80 ms 调到 100 ms。变更成功，告警消失，服务延迟却仍然是 95 ms。**规则生效、告警解除、服务恢复，是三件需要分别验证的事。**

Traceproof 提供逐条证据校验、任务级评测和基于 SQLite 的审批模拟。核心功能用 Python 3.10+ 标准库运行，无需密钥、在线模型或外部服务。

| 比较 | 合成样本实测 |
| --- | --- |
| 按回答计数 vs 按任务验收 | 4 个任务只答了 1 个。重复同一答案后，按回答覆盖率从 25% 升到 75%，按任务仍是 **1/4**。 |
| 审批时有效 vs 执行时有效 | 在 9 个模拟场景中，4 个过期、查询被替代或规则版本变化的操作均被拦截。另有 1 个被人工拒绝。 |
| 重复执行 vs 幂等执行 | 8 个工作线程用独立连接同时领取同一项已批准操作，规则版本只从 v1 变到 v2，审计表只有 **1 次**生效记录。注入审计写入异常时，阈值和队列状态一起回滚。 |

[审批记录](docs/approval.json) · [并发和回滚测试](tests/test_review.py) · [状态机](traceproof/review.py) · [补查与性能实验](docs/experiments.md)

## 三分钟复现

在仓库根目录执行下列命令。第一条运行 9 个场景，第二条让你自行审批一项模拟变更。两者都使用临时内存数据库，只有指定 `--json` 才保存演示记录。

```sh
python -m traceproof.approval_demo --json reports/approval.json
python -m traceproof.approval_demo --interactive
python -m traceproof examples/checkout.json --html reports/demo.html --json reports/demo.json
python -m unittest discover -s tests -v
```

![任务与结论分开展示的离线评测报告](docs/replay.png)

## 先分清“改成功”和“恢复了”

固定服务目标为延迟不超过 80 ms。最初读到 95 ms 后提出变更，审批者确认的是目标、引用、旧值、新值和规则版本。执行后，读取当前配置并要求采样时间严格晚于最近一次变更。若其他操作已经改过规则，不能拿上一版的样本复核新配置。

| 执行后新观测 | 回读为 100 ms 且版本匹配 | 告警解除 | 满足服务目标 |
| --- | --- | --- | --- |
| 95 ms | 是 | 是 | **否** |
| 60 ms | 是 | 是 | 是 |
| 110 ms | 是 | 否 | 否 |

三种情形都完成了复核，因而状态均为 `verified`，具体结果看 `rule_matches`、`alert_cleared` 和 `within_slo`。单次采样无法确认根因，`root_cause` 仍为 `unresolved`。

[ReviewQueue](traceproof/review.py) 把目标、观测、变更计划和审计记录存入同一个 SQLite 库。每个数据库只管理一个服务，时间由调用方提供，必须单调不减。

1. **提议。** 检查当前引用和告警状态，保存确切的变更预览。相同操作 ID 搭配不同内容会报错。
2. **审批。** 对照原预览，重新校验引用和版本。人工拒绝不会入队。通过时在同一事务中保存审批人和待执行状态。
3. **执行。** 使用 `BEGIN IMMEDIATE` 串行化写入，补读其他连接新追加的观测，再核对证据时效和版本。重复投递只返回已有状态。规则更新、状态迁移和审计记录同事务提交。
4. **复核。** 回读目标版本，使用独立业务目标检查新样本。过期、仍在刷新或采样过早时不接受复核结果。

这是本地模拟。审批人是输入标签，未接入身份认证。原子性仅覆盖同一个 SQLite 数据库。如果接入远端执行器，还需接收端幂等、超时后的回读与对账。单次复核也不能证明持续恢复。

## 重复回答能否提高覆盖率？

[重复样本](examples/repeated.json) 中，一个任务重复发出 9 条有效回答，另 3 个任务各弃答一次。以下第一条命令按结论计算 `9/12`，退出 0。第二条同时要求按任务达到 75%，实测只有 `1/4`，退出 1。

```sh
python -m traceproof examples/repeated.json --min-coverage 0.75
python -m traceproof examples/repeated.json --min-coverage 0.75 --min-case-coverage 0.75
```

`case_metrics` 按独立案例 ID 计数。只有全程没有违规结论且最终给出有依据的确定回答，才算解决一个任务。合法弃答单列，不计入解决数。早先发错结论的案例即使后来答对，也属于被拒绝的任务。输入方须保证一个独立任务只分配一个案例 ID。

两个门槛都隐含 `--check`，任一结论违规或门槛未满足时退出 1。默认只生成报告，输入或参数错误退出 2。

## 顺序正确，引用也可能错误

在浏览器中打开 `reports/demo.html`，切换前两个案例。两者的调用和返回完全相同，只有最后一条结论不同。点击时间线上的点可以查看原始事件。

- `late-return` 引用 A，判断 `down`，因 `superseded` 被拒绝。
- `fresh` 引用 B，判断 `up`，通过。只把状态改为 `down` 会触发 `contradiction`。
- 搜索 `pending` 查看一个更隐蔽的问题。第 2 个事件在证据返回前下了结论。第 4 个事件即使答对，也无法撤销先前发布的错误。

[完整样本](examples/checkout.json) 有意混合 12 个案例、13 条结论，含 4 条有依据的确定回答、1 条有效弃答和 8 条不合格结论。按结论计数的三项指标分别是确定回答覆盖率 `12/13`、确定回答中的证据有效率 `4/12`、全部结论中的有效回答占比 `4/13`。未做确定回答时，证据有效率记为 `null`。

同一报告按任务看是 3 个解决、1 个有效弃答、8 个拒绝。有效回答数多于已解决任务数，是因为 `pending` 有一条后补的有效回答。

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

## 另外三组实验

```sh
python -m traceproof.study --csv docs/policies.csv
python -m traceproof.sweep --calls 10 --verify
python -m bench.decisions
```

[策略对照](traceproof/study.py) 让 7 种策略面对相同的 4,096 组采样、恢复时刻和延迟。按需补查最多等 30 ms 时，回答覆盖率从 25% 提高到 81.25%，平均多等 13.125 ms，仍有 288 条错误。补查能增加有效回答，也增加调用成本。**证据有效不保证状态没变。** 例如工具在 80 ms 取样，服务在 105 ms 恢复，120 ms 时引用 40 ms 前的观测仍在有效期内，答案却已经过时。

[时序计数器](traceproof/sweep.py) 用三个整数递推区分状态错误、状态相同但证据失效、正确引用。10 个请求对应 654,729,075 种合法时序，`--verify` 对 1 到 6 个请求做逐条穷举核对。计数不等同于模型调用量或线上错误率。

[逐条检查基准](bench/decisions.py) 中，连续 200 次决策只处理 600 个事件，每次重放全部前缀需处理 60,300 个。两者都拒绝了同样的 20 条结论。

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
