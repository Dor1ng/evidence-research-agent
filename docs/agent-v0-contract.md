# Evidence Research Agent v0 契约

状态：Accepted，2026-10-20 已确认
日期：2026-10-20
范围：Week 7 最小研究闭环，不包含 Agent v1 能力

## 1. 目标

Agent v0 接收一个研究问题，生成受控的 `ResearchPlan`，通过 EvidenceLab
HTTP API 和本地工具完成最多 6 步执行，最后输出带证据引用的
`ResearchReport` 和可复现的 `AgentRunTrace`。

最小闭环：

```text
AgentRunRequest
  -> ResearchPlan
  -> ToolCall / AgentStep
  -> ResearchReport
  -> AgentRunTrace
```

Agent v0 的价值不是替代 EvidenceLab，而是把 EvidenceLab 的单次检索和问答
能力组织成可检查的多步骤研究流程。

## 2. 边界与非目标

### 2.1 必须遵守

- Agent 只通过 HTTP 调用 EvidenceLab，不导入 EvidenceLab 的 Python 模块。
- 固定工具集为 `rag_search`、`rag_answer`、`calculator`、`save_note`。
- 单次运行最多 6 步。
- 计划器只做单轮任务拆解，执行中不重新规划。
- 大模型输出的计划和参数必须经过确定性校验。
- 每个工具调用都必须记录参数摘要、状态、结果摘要和耗时。
- 最终报告中的证据引用必须来自成功的 EvidenceLab 工具结果。
- 没有足够证据时必须明确拒答，不能用模型常识补写。
- 工具失败、超时和非法响应不能导致进程崩溃或静默伪成功。

### 2.2 明确不做

- 不提供自由联网搜索。
- 不执行任意 Python、Shell 或系统命令。
- 不允许模型安装依赖或修改项目文件。
- 不允许直接访问 Chroma、SQLite 或 EvidenceLab 内部对象。
- 不允许多 Agent 协作。
- 不提供长期记忆、定时任务或后台自主运行。
- 不提供自动投递、自动修改简历或自动操作浏览器。
- v0 不支持根据中间结果动态重排计划。
- v0 不支持跨步骤变量引用和复杂数据绑定。

## 3. 组件与职责

```text
POST /api/v1/agent/run
        |
        v
  Orchestrator
        |
        +--> Planner LLM ----> ResearchPlanDraft
        |                         |
        |                         v
        |                    PlanValidator
        |                         |
        |                         v
        |                    Executor
        |                    /   |   \   \
        |              rag_search rag_answer calculator save_note
        |                    \   |   /
        |                         v
        |                  AgentStep records
        |                         |
        +--> Reporter LLM <-------+
                    |
                    v
             ResearchReport
                    |
                    v
             AgentRunTrace
```

### 3.1 Orchestrator

负责创建 `run_id`、维护状态机、调用 Planner 和 Executor、汇总错误、生成
Trace。即使计划或工具失败，也必须尝试写出失败 Trace。

### 3.2 Planner LLM

接收研究问题、工具白名单、工具参数 schema 和硬性限制，输出
`ResearchPlanDraft`。计划器不执行工具，不读取 EvidenceLab 数据。

要求：

- 只输出 JSON object，不输出解释文字或 Markdown code fence。
- 最多生成 6 个步骤。
- 每个步骤只能使用固定工具。
- 至少包含一个证据工具：`rag_search` 或 `rag_answer`。
- `collection` 由运行请求注入，计划器不得自行指定。
- 模型输出无效时允许一次修复调用；第二次仍无效则运行失败。

### 3.3 PlanValidator

只做确定性校验，不调用大模型。负责检查：

- JSON 是否符合 schema。
- 步骤数是否为 1 到 6。
- 工具名是否在白名单中。
- 工具参数是否符合该工具 schema。
- 是否至少包含一个证据工具。
- 各工具调用次数是否超过上限。
- 是否出现未知字段、空参数或禁止的 collection 参数。

### 3.4 Executor

按计划顺序执行步骤，逐步写入 `AgentStep`。执行器负责：

- 生成 `call_id`。
- 记录开始时间、结束时间和耗时。
- 对 HTTP 工具执行超时控制和一次瞬时错误重试。
- 校验 EvidenceLab 响应结构。
- 将参数和结果序列化为可审计 JSON。
- 不把 API key、Authorization header 或完整环境变量写入 Trace。

### 3.5 Reporter LLM

只根据成功的工具结果生成报告文字。报告中的 finding 必须引用已有
`citation_id`。如果 Reporter 调用失败，使用确定性摘要生成
`partial` 报告，不把 run 标记为成功。

## 4. 状态机

```text
received
  -> planning
  -> plan_validated
  -> executing
  -> reporting
  -> completed

planning | plan_validated
  -> failed

executing
  -> refused | partial | failed

reporting
  -> completed | partial | failed
```

运行状态：

- `completed`：计划合法，所有计划步骤成功，报告至少有 1 条有证据的 finding。
- `partial`：报告仍有有效证据，但至少一个步骤失败或 Reporter 使用了确定性回退。
- `refused`：没有足够证据，或计划器判断任务不属于证据研究范围。
- `failed`：请求无效、计划非法、关键工具失败且无可信结果、Trace 无法落盘等。

工具调用状态：

- `pending`
- `running`
- `succeeded`
- `failed`
- `timed_out`
- `rejected`

`AgentStep.status` 必须与对应的 `ToolCall.status` 一致。

## 5. 数据模型

所有模型默认 `extra="forbid"`，时间统一使用 UTC ISO-8601，ID 使用
`<prefix>_<12 位小写十六进制>`。

### 5.1 AgentRunRequest

```text
AgentRunRequest
- question: str, 1..4000
- collection: str = "default", 1..100
- max_steps: int = 6, 1..6
```

### 5.2 PlanStepDraft

```text
PlanStepDraft
- purpose: str, 1..300
- tool: "rag_search" | "rag_answer" | "calculator" | "save_note"
- arguments: object
```

### 5.3 ResearchPlan

```text
ResearchPlan
- plan_id: str
- objective: str, 1..1000
- steps: list[PlanStepDraft], 0..6
- status: "accepted" | "rejected"
- created_at: datetime
- rejection_reason: str | null
```

被拒绝的计划也必须保留在 Trace 中，便于调试模型输出和校验结果。

计划结果与 run 状态的对应关系：

- 空计划：计划标记为 `rejected`，错误码为 `plan_empty`，run 为 `refused`。
- 只有 calculator 或 save_note：计划标记为 `rejected`，错误码为
  `plan_missing_evidence_tool`，run 为 `refused`。
- JSON 非法、超过步数、未知工具或参数非法：计划标记为 `rejected`，run 为
  `failed`。

### 5.4 ToolResult

```text
ToolResult
- outcome: "ok" | "insufficient_evidence" | "error"
- summary: str
- data: object
- evidence_trace_ids: list[str]
```

`summary` 只用于展示，不得作为唯一事实来源。`data` 保存经过裁剪和校验的
工具原始结果。

工具调用成功但未找到证据或收到 EvidenceLab 明确拒答时，
`ToolCall.status` 仍为 `succeeded`，由 `ToolResult.outcome` 表达
`insufficient_evidence`。

### 5.5 ToolCall

```text
ToolCall
- call_id: str
- tool: "rag_search" | "rag_answer" | "calculator" | "save_note"
- arguments: object
- argument_summary: str
- status: "pending" | "running" | "succeeded" | "failed" | "timed_out" | "rejected"
- attempt: int, 1..2
- started_at: datetime | null
- completed_at: datetime | null
- latency_ms: float >= 0
- result: ToolResult | null
- error: AgentError | null
```

### 5.6 AgentStep

```text
AgentStep
- step_index: int, 1..6
- purpose: str
- status: same as ToolCall.status
- tool_call: ToolCall
- observation: str | null
```

`observation` 只能总结 `ToolResult`，不能引入新事实。

### 5.7 AgentError

```text
AgentError
- code: str
- message: str
- scope: "request" | "plan" | "tool" | "report" | "persistence"
- tool: str | null
- retryable: bool
- details: object
```

### 5.8 EvidenceCitation

```text
EvidenceCitation
- citation_id: str
- chunk_id: str
- source: str
- heading_path: list[str]
- quote: str
- start_char: int >= 0
- end_char: int > start_char
- evidence_trace_id: str
```

`EvidenceCitation` 是 EvidenceLab `Citation` 的稳定镜像。Agent 不得自行生成
`chunk_id`、`quote` 或字符范围。

### 5.9 ReportFinding

```text
ReportFinding
- finding_id: str
- text: str, 1..2000
- citation_ids: list[str], 至少 1 项
```

### 5.10 ResearchReport

```text
ResearchReport
- report_id: str
- run_id: str
- question: str
- status: "completed" | "partial" | "refused"
- summary: str
- findings: list[ReportFinding]
- citations: list[EvidenceCitation]
- limitations: list[str]
- saved_note_ids: list[str]
- generated_at: datetime
- model: str | null
- token_usage: TokenUsage
```

约束：

- `completed` 或 `partial` 时至少有一条 finding，且每条 finding 的
  `citation_ids` 都能在 `citations` 中找到。
- `refused` 时 `findings` 和 `citations` 必须为空。
- 未成功保存的 note 不得出现在 `saved_note_ids` 中。

### 5.11 AgentRunResponse

```text
AgentRunResponse
- run_id: str
- status: "completed" | "partial" | "refused" | "failed"
- question: str
- collection: str
- plan: ResearchPlan | null
- steps: list[AgentStep]
- report: ResearchReport | null
- errors: list[AgentError]
- started_at: datetime
- completed_at: datetime
- duration_ms: float >= 0
```

### 5.12 AgentRunTrace

```text
AgentRunTrace
- run_id: str
- request: AgentRunRequest
- runtime_config: object
- status: "completed" | "partial" | "refused" | "failed"
- plan: ResearchPlan | null
- steps: list[AgentStep]
- report: ResearchReport | null
- errors: list[AgentError]
- started_at: datetime
- completed_at: datetime
```

`runtime_config` 至少包含：

- EvidenceLab base URL，不包含凭据。
- 运行使用的 collection。
- Agent 模型名和 temperature。
- EvidenceLab 检索使用的 `top_k`。
- 各工具超时和重试次数。
- Agent 代码版本或 Git revision，可为空。

### 5.13 TokenUsage

```text
TokenUsage
- prompt_tokens: int >= 0
- completion_tokens: int >= 0
- total_tokens: int >= 0
- estimated_cost: float >= 0
```

字段与 EvidenceLab 保持一致。Agent 自身多个模型调用的用量在 run 级汇总，
EvidenceLab `rag_answer` 返回的单次用量仍保留在对应 `ToolResult.data` 中。

## 6. HTTP API

### 6.1 POST /api/v1/agent/run

请求：

```json
{
  "question": "比较 context_k=3 和 context_k=5 的评测结果，并总结默认策略。",
  "collection": "default",
  "max_steps": 6
}
```

成功和可审计失败统一返回 `AgentRunResponse`：

```json
{
  "run_id": "run_5a83f2c1d7e9",
  "status": "completed",
  "question": "比较 context_k=3 和 context_k=5 的评测结果，并总结默认策略。",
  "collection": "default",
  "plan": {},
  "steps": [],
  "report": {},
  "errors": [],
  "started_at": "2026-10-20T02:00:00Z",
  "completed_at": "2026-10-20T02:00:08Z",
  "duration_ms": 8000.0
}
```

HTTP 状态语义：

- `200`：请求已被处理，包括 `completed`、`partial`、`refused` 和已落盘的
  `failed` 运行。
- `400`：请求结构合法，但业务前置条件不满足，例如未知 collection。
- `422`：请求本身不符合 `AgentRunRequest` schema。
- `503`：Agent 无法开始运行，例如 Trace 目录不可写；此时不保证有 run_id。
- `500`：未预期内部错误。

### 6.2 GET /api/v1/agent/runs/{run_id}

返回已落盘的 `AgentRunTrace`，不存在时返回 `404`。该查询接口用于本地
调试和复现，不要求 v0 提供运行历史列表或删除接口。

## 7. 工具契约

### 7.1 rag_search

输入：

```json
{
  "query": "context_k 对比结果",
  "top_k": 5
}
```

限制：

- `query` 长度 1..1000。
- `top_k` 为 1..20，默认 5。
- `collection` 由运行请求注入，工具参数中出现时直接拒绝。
- 对应 EvidenceLab：`POST /api/v1/retrieve`。

成功 `data`：

- `query`
- `hits`
- `trace_id`

空命中是合法结果，`outcome` 为 `insufficient_evidence`，不是工具异常。

### 7.2 rag_answer

输入：

```json
{
  "query": "EvidenceLab 的默认检索策略是什么？",
  "top_k": 5
}
```

限制：

- `query` 长度 1..1000。
- `top_k` 为 1..20，默认 5。
- 对应 EvidenceLab：`POST /api/v1/answer`。

成功 `data` 保留：

- `answer_id`
- `query`
- `answer`
- `citations`
- `claims`
- `trace_id`
- `model`
- `latency_ms`
- `token_usage`

EvidenceLab 的明确拒答是 `insufficient_evidence`。HTTP 超时、502、非法 JSON
和 schema 不匹配是工具错误。

### 7.3 calculator

输入：

```json
{
  "expression": "(5 - 3) / 3 * 100"
}
```

限制：

- 只允许十进制数字、括号和 `+ - * /`。
- 不允许变量、函数、属性访问、幂运算或任意表达式求值。
- 表达式长度 1..200。
- 除零返回工具错误。
- 结果以规范化十进制字符串保存，避免二进制浮点展示差异。

成功 `data`：

- `expression`
- `value`
- `scale`，默认 12 位小数

v0 不从历史工具结果中自动提取变量。计算器只能计算计划中给出的显式表达式。

### 7.4 save_note

输入：

```json
{
  "title": "context_k 对比结论",
  "content": "Markdown 文本"
}
```

限制：

- `title` 长度 1..120，不能包含路径分隔符或控制字符。
- `content` 长度 1..10000。
- 文件名由程序生成，不直接信任模型输入。
- 默认保存到 `data/notes/YYYY-MM-DD/{note_id}.md`。
- 路径必须解析在 notes 根目录内部，任何 path traversal 都返回工具错误。

成功 `data`：

- `note_id`
- `path`
- `byte_count`

v0 的 `save_note` 不读取已有笔记，也不支持更新或删除。

## 8. 工具次数与超时

每次运行固定上限：

| 工具 | 最大次数 | 单次超时 |
|---|---:|---:|
| `rag_search` | 3 | 20 秒 |
| `rag_answer` | 2 | 90 秒 |
| `calculator` | 2 | 2 秒 |
| `save_note` | 1 | 5 秒 |
| 总计 | 6 | - |

HTTP 工具对连接错误、超时和 `5xx` 最多重试一次。`4xx`、非法 JSON 和 schema
错误不重试。`rag_answer` 慢调用可能占满大部分运行预算，因此默认
`max_steps=6`，实际计划可以使用更少步骤。

## 9. Trace 与持久化

### 9.1 完整 Trace

每次运行写一个 JSON 文件：

```text
data/runtime/runs/{run_id}.json
```

内容为完整 `AgentRunTrace`，使用 UTF-8、2 空格缩进和稳定字段顺序。该文件
是 v0 的权威 Trace。

### 9.2 笔记

`save_note` 的默认目录：

```text
data/notes/YYYY-MM-DD/{note_id}.md
```

### 9.3 配置

建议环境变量：

```text
AGENT_EVIDENCE_BASE_URL=http://127.0.0.1:8000
AGENT_RUNTIME_DIR=data/runtime
AGENT_NOTES_DIR=data/notes
AGENT_LLM_API_KEY=...
AGENT_MODEL=deepseek-chat
AGENT_PLANNER_TIMEOUT_SECONDS=60
AGENT_REPORTER_TIMEOUT_SECONDS=60
```

Trace 中不得写入 `AGENT_LLM_API_KEY` 或 Authorization header。

## 10. 错误码

计划错误：

- `invalid_plan_json`
- `plan_schema_invalid`
- `plan_empty`
- `plan_too_many_steps`
- `plan_tool_not_allowed`
- `plan_arguments_invalid`
- `plan_missing_evidence_tool`
- `plan_tool_limit_exceeded`

执行错误：

- `tool_timeout`
- `tool_http_error`
- `tool_invalid_response`
- `tool_rejected`
- `evidence_unavailable`
- `calculator_invalid_expression`
- `note_write_failed`

报告错误：

- `report_generation_failed`
- `report_without_supported_finding`
- `report_citation_invalid`

持久化错误：

- `trace_write_failed`

## 11. 验收标准

Agent v0 只有满足以下条件才算完成：

1. 一个合法请求可以生成计划、执行工具、返回报告和写入 Trace。
2. Trace 至少在一次固定演示中覆盖全部四个工具。
3. 报告中每条 finding 都能映射到 EvidenceLab 返回的真实 citation。
4. EvidenceLab 返回空命中或明确拒答时，Agent 返回 `refused`。
5. 工具超时、HTTP 错误和非法响应都能产生结构化错误，而不是进程异常。
6. 超过 6 步、使用未知工具或参数非法的计划会被拒绝。
7. 同一请求在相同固定输入下可以重复运行，Trace 能解释结果差异来自计划、
   工具响应还是模型输出。
8. 路径穿越和任意表达式执行测试必须失败。
9. 运行完成后可以从 `GET /api/v1/agent/runs/{run_id}` 读取同一份 Trace。
10. 全量测试覆盖成功、拒答、无工具、工具失败、超时、非法响应和步数上限。

## 12. 建议目录边界

Agent 作为独立项目存在，不把编排代码放进 EvidenceLab：

```text
projects/evidence-research-agent/
  app/
    main.py
    config.py
    models.py
    planner.py
    validator.py
    executor.py
    reporter.py
    storage.py
    tools/
      __init__.py
      rag_search.py
      rag_answer.py
      calculator.py
      save_note.py
  tests/
  docs/
  data/
    runtime/
    notes/
```

EvidenceLab 仍然只负责导入、检索、回答、Claim 证据映射和自身的
RetrievalTrace。

## 13. 已确认决策

以下决策已于 2026-10-20 确认，作为 Agent v0 的实现边界：

1. 是否同意 Agent 作为独立项目目录 `projects/evidence-research-agent/`。
2. 是否同意 v0 只做单轮计划，不在执行中根据中间结果重新规划。
3. 是否同意固定状态为 `completed`、`partial`、`refused`、`failed`。
4. 是否同意运行失败也尽量落盘 Trace，并通过 `200 + status=failed` 返回。
5. 是否同意工具上限为 search 3、answer 2、calculator 2、save_note 1。
6. 是否同意 v0 不支持跨步骤变量引用，calculator 只计算显式表达式。
7. 是否同意完整 Trace 使用单个 JSON 文件，不引入运行历史数据库。
