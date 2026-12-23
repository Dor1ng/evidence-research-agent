# Evidence Research Agent

Evidence Research Agent 是 EvidenceLab 之上的受控研究编排层。它通过 HTTP
调用 EvidenceLab，按受限计划执行、校验并按需重新规划，并记录可复现的
运行 Trace。

[直接开始双服务联调](#第一次联调)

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

## 第一次联调

准备 Windows PowerShell、Git、Python 3.11 和 DeepSeek API 密钥。两个服务各用一个虚拟环境和一份 `.env`。请勿提交密钥。生成计划和回答会调用在线模型，可能产生费用，请用示例资料。

### 终端 A · 准备 EvidenceLab

已安装 [EvidenceLab](https://github.com/Dor1ng/evidence-lab) 时，先停止旧服务，在其根目录直接从配置密钥开始。

```powershell
git clone https://github.com/Dor1ng/evidence-lab.git
cd evidence-lab
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

在 EvidenceLab 的 `.env` 中填写 `EVIDENCELAB_LLM_API_KEY`。第一份文件用于可追溯性问答和四工具验收，第二份包含默认 Demo 要比较的两组评测结果。首次导入需要下载嵌入模型。

```powershell
.\venv\Scripts\python.exe -m app.cli ingest .\data\corpus\demo.md
.\venv\Scripts\python.exe -m app.cli ingest .\evals\reports\week6-context-k-and-default-strategy.md
.\venv\Scripts\python.exe -m app.cli retrieve "context_k=3 context_k=5"
.\venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

确认检索输出包含评测报告，打开 [EvidenceLab 健康检查](http://127.0.0.1:8000/api/v1/health) 确认返回 JSON。保持终端 A 运行。

### 终端 B · 配置 Agent

在两个仓库共同的父目录打开第二个终端。已有源码时进入 Agent 根目录，从创建虚拟环境开始。

```powershell
git clone https://github.com/Dor1ng/evidence-research-agent.git
cd evidence-research-agent
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

在 Agent 的 `.env` 中填写 `AGENT_LLM_API_KEY`，确认 `AGENT_EVIDENCE_BASE_URL=http://127.0.0.1:8000` 和 `AGENT_MODEL=deepseek-chat`。保存后运行以下命令，保持终端 B 开启。

```powershell
.\venv\Scripts\python.exe -m uvicorn app.main:app --port 8001
```

### 终端 C · 第一次研究

在 Agent 仓库根目录另开 PowerShell。Agent 提供 API，访问根路径返回 404 属于正常情况。

```powershell
Invoke-RestMethod http://127.0.0.1:8001/api/v1/health
.\venv\Scripts\python.exe .\demo_agent.py --show-trace
```

脚本先打印研究结果，再打印执行记录。以下为成功结果的字段节选示意，每次运行的 ID 和模型输出会变化。

```json
{"run_id":"run_9f921a255a35","status":"completed"}
```

可对照[原始报告](https://github.com/Dor1ng/evidence-lab/blob/main/evals/reports/week6-context-k-and-default-strategy.md)核验引用。两组严格通过数均值分别为 32.67 和 33.00，报告推荐 context_k=5。若证据不足，先检查两份文件是否导入同一个 `default` 知识库。连接失败时分别检查 8000 和 8001，鉴权失败时核对两份密钥并重启对应服务。结束时在 A、B 按 Ctrl+C。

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

完成上方双服务配置后，在终端 C 执行：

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

脚本要求 EvidenceLab 已启动且已导入 demo.md，并依次执行：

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
