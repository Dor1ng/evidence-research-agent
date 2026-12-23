# Evidence Research Agent

Evidence Research Agent 是 EvidenceLab 之上的受控研究编排层。它通过 HTTP
调用 EvidenceLab，按受限计划执行、校验并按需重新规划，并记录可复现的
运行 Trace。

## 研究流程

以“对比两个时期的指标并保存结论”为例，先从[本地知识库](https://github.com/Dor1ng/evidence-lab)取得带引用的回答，再提取数值、校验单位并调用计算工具，最后将原文和算式写入笔记。计划最多 6 步，证据不足时可重规划一次，不能临时增加写入操作。

[任务集](evals/tasks.jsonl)覆盖 30 项合成任务。使用真实模型规划和生成报告、模拟检索与问答时，[首轮](evals/reports/online09.json)通过 29 项，复测通过 28 项。复测中两项任务虽然正确拒答，但重规划调用了任务未允许的检索工具。该评测衡量编排能力，真实知识库联调另见下方四工具验收。

## 当前状态

当前版本保留 v0 固定验收，新增结果依赖、一次重规划与异步研究回放。详见[研究模式与基准](docs/research-and-evaluation.md)。

- FastAPI 应用工厂和健康检查
- 环境配置与运行目录初始化
- 计划、执行、报告、存储和工具模块的目录边界
- `rag_search` 与 `rag_answer` 的 HTTP 调用、响应校验和结构化错误
- `calculator` 的受限四则运算与 `save_note` 的安全 Markdown 落盘
- `ToolExecutor` 的统一步骤记录：工具名、参数摘要、状态和耗时
- `ResearchPlanner` 的结构化计划、一次格式修复和按需一次重规划
- 确定性的计划校验：1..6 步、固定工具、参数 schema、工具次数与证据工具要求
- `ResearchReport`、`AgentRunResponse` 和 `AgentRunTrace` 领域模型
- `AgentOrchestrator`：计划、执行、报告、状态汇总和失败 Trace 落盘
- `ResearchReporter`：只使用 EvidenceLab citation 生成报告，失败时退化为
  确定性证据摘要
- 包含报告和完整步骤的原子 JSON Trace 存储与回读
- `POST /api/v1/agent/run` 与 `GET /api/v1/agent/runs/{run_id}`
- 四工具固定验收：`rag_search -> rag_answer -> calculator -> save_note`
- HTTP 工具超时、连接错误和 5xx 最多重试一次，Trace 记录实际 attempt
- 本地 API demo、真实四工具 Trace、Reporter 回退和 Trace 往返测试
- 工具成功、异常和安全边界测试

历史实现边界见 [Agent v0 契约](docs/agent-v0-contract.md)。

## 本地运行

```powershell
# 在仓库根目录执行
python -m venv venv
./venv/Scripts/python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
.\venv\Scripts\python.exe -m uvicorn app.main:app --port 8001 --reload
```

健康检查：

```text
GET http://127.0.0.1:8001/api/v1/health
```

EvidenceLab 默认运行在 `http://127.0.0.1:8000`。如果两个服务同时启动，
Agent 建议使用 `8001` 端口。

真实运行前，`.env` 至少需要：

```text
AGENT_EVIDENCE_BASE_URL=http://127.0.0.1:8000
AGENT_LLM_API_KEY=...
AGENT_MODEL=deepseek-chat
```

EvidenceLab 必须已经启动并包含可检索的 collection。

## Agent API

运行一条研究请求：

```powershell
$body = @{
  question = "比较 context_k=3 和 context_k=5 的评测结果，并总结默认策略。"
  collection = "default"
  max_steps = 6
} | ConvertTo-Json

Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8001/api/v1/agent/run `
  -ContentType application/json `
  -Body $body
```

返回中的 `run_id` 可直接查询完整 Trace：

```text
GET http://127.0.0.1:8001/api/v1/agent/runs/{run_id}
```

Trace 文件位于：

```text
data/runtime/runs/{run_id}.json
```

## Demo

启动 Agent 后执行：

```powershell
.\venv\Scripts\python.exe .\demo_agent.py --show-trace
```

也可以传入自己的问题和 collection：

```powershell
.\venv\Scripts\python.exe .\demo_agent.py "默认检索策略是什么？" `
  --collection default --show-trace
```

## 四工具固定验收

固定计划不依赖计划器随机输出，用于验证执行、报告和 Trace 主链：

```powershell
.\venv\Scripts\python.exe .\verify_fixed_chain.py `
  --evidence-url http://127.0.0.1:8000 `
  --collection default
```

脚本要求 EvidenceLab 已启动，并依次执行：

```text
rag_search -> rag_answer -> calculator -> save_note
```

2026-10-29 真实验收 Trace：

```text
run_9f921a255a35
status: completed
tools: rag_search, rag_answer, calculator, save_note
report: 4 findings / 3 citations
note: note_b794e20a8851
```

完整记录见 [Agent v0 验收记录](docs/agent-v0-acceptance.md)。

## 测试

```powershell
.\venv\Scripts\python.exe -m pytest
```

## 目录

```text
app/
  main.py          # FastAPI 应用工厂和健康检查
  config.py        # 环境配置与目录初始化
  models.py        # 后续 Agent API 与领域模型
  planner.py       # 研究计划生成
  validator.py     # 计划与参数校验
  executor.py      # 工具执行与步骤记录
  reporter.py      # 研究报告生成
  storage.py       # Trace 与笔记持久化
  fixed_scenario.py # 四工具确定性验收计划
  tools/           # 四个固定工具适配器
verify_fixed_chain.py # 真实四工具主链验收脚本
docs/
  agent-v0-contract.md
tests/
data/
  runtime/         # 本地运行 Trace，不提交
  notes/           # 本地笔记，不提交
```
