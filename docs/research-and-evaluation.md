# 研究模式、执行契约与离线验收

## 本地演示

在仓库根目录开两个 PowerShell 终端。服务均只监听本机。配置 EvidenceLab 的问答模型和 Agent 的 AGENT_LLM_API_KEY 后，真实研究会产生模型调用费用。常规问答不依赖 Agent 运行。

```powershell
# 终端 A
Set-Location projects/evidence-lab
..\..\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```powershell
# 终端 B
Set-Location projects/evidence-research-agent
..\..\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

打开 [EvidenceLab](http://127.0.0.1:8000/)，选择知识库，切换“研究”，设置步数。可在临时库分别导入写着“青松集群上期命中率为 20%。”和“青松集群本期命中率为 30%。”的两份文档，再提问“请分别查青松集群上期和本期的命中率，计算提高了多少个百分点，并保存笔记”。至少留 4 步。预期为 10 个百分点，若询问相对增幅则为 50%。实际模型可能拒答或未能规划完整步骤。运算要求每次回答明确给出一个带单位的数值及紧随其后的引用。

- R 的 EVIDENCELAB_AGENT_BASE_URL 指向 Agent。A 的 AGENT_EVIDENCE_BASE_URL 指向 EvidenceLab。若改变网页地址，AGENT_WEB_ORIGINS 设为含协议和端口的 JSON 数组。两项默认网页来源为 127.0.0.1 和 localhost 的 8000 端口。
- 网页 POST /api/v1/agent/jobs 取得 run_id，GET /api/v1/agent/jobs/{run_id}?after=N 只取序号大于 N 的记录，完成后 GET /api/v1/agent/runs/{run_id}。仅当服务明确返回 404/405 时兼容 POST /api/v1/agent/run。网络超时不会自动重发写请求。
- 同一标签页拿到 ID 后用 sessionStorage 恢复。刷新仅读取原任务，切库或切回问答清空视图并忽略迟到结果。切换不会取消服务端已经开始的任务。点击引用可读原始 RAG Trace。正在执行的任务保存在单个 Agent 进程中，最多 8 个，进程中断无法继续在途任务。已完成的 Trace 原子落盘。未收到 ID 前断线无法自动定位原任务。
- 在 R 目录运行 `node scripts/check_research_ui.mjs "C:/Program Files/Google/Chrome/Application/chrome.exe"` 可用真实无头浏览器配合模拟 HTTP 验证正常、重试、拒答、部分报告、离线、切库、重连和刷新。另有跨项目测试用真实 ASGI 上传、检索及问答响应验证 Agent 契约，模型使用替身。

## 计划与结果依赖

```json
{
  "objective": "比较两个命中率",
  "steps": [
    {"step_id":"a","purpose":"基期","tool":"rag_answer","arguments":{"query":"青松集群上期命中率"}},
    {"step_id":"b","purpose":"本期","tool":"rag_answer","arguments":{"query":"青松集群本期命中率"}},
    {"step_id":"c","purpose":"计算","tool":"calculator","arguments":{"operation":"points","base":{"step":"a","field":"number"},"current":{"step":"b","field":"number"}}},
    {"step_id":"d","purpose":"留档","tool":"save_note","arguments":{"title":"青松比较","source":{"step":"c","field":"calculation"}}}
  ]
}
```

计划必须含 rag_answer。字段引用自动加入 depends_on，也可显式声明前序 ID。允许使用 rag_search 的 query、rag_answer 的 number 或 citations、calculator 的 calculation。模型生成的表达式与笔记正文会被拒绝，固定 v0 验收与 legacy 对照保留旧参数。运算限定 points、growth、difference。后者用于同单位非百分数差值。匹配失败、多个数值、零基数、单位冲突、依赖失败时不得写入推断。未做跨单位换算。笔记内容由原文、原引用编号、Trace、片段、位置和实际算式构造。

计划格式可修正一次。执行中证据不足或可恢复错误允许一次重规划，输入包含缺口、已执行步骤和剩余预算。最多 6 步，分别限制检索 3、回答 2、计算 2、保存 1。HTTP 暂时故障允许原步骤内重试一次，attempt 与步骤预算分列。重规划不能新增原计划没有的写入动作。报告按 (evidence_trace_id, original_citation_id) 重编 C1、C2，同键冲突拒绝。工具执行状态、报告完成状态和基准事实判定分开。报告结构合法仍可能答错。

## 任务 09

[冻结任务](../evals/tasks.jsonl) 包含 6 类各 5 题，24 道开发题、6 道保留题，每类最后一题保留。脚本校验内容哈希。不同组为模板变体，保留题在本轮前后比较中已运行，只作回归。工具选择按必要次数与允许集合比较，顺序只检查依赖，任务还要满足参数、事实及其原文、计算、笔记、禁止副作用、预算和终态。计算用受限计算器，笔记写隔离临时目录，结束后移除。报告和时延来自 Trace。

| 一轮 30 题 | 任务通过 | 选工具 | 参数 | 可恢复故障恢复 | 平均步骤 | p95 ms |
|---|---:|---:|---:|---:|---:|---:|
| [legacy 静态对照，含故障](../evals/reports/legacy.json) | 14/30 | 25/30 | 20/30 | 4/9 | 1.83 | 10.86 |
| [fixed 动态依赖，无故障](../evals/reports/fixed.json) | 30/30 | 30/30 | 30/30 | 无故障 | 2.00 | 11.83 |
| [fault 动态依赖，含故障](../evals/reports/fault.json) | 29/30 | 30/30 | 30/30 | 9/9 | 2.17 | 9.81 |

legacy 用固定算式与固定笔记模拟旧链路限制，不代表旧线上模型的自由规划成功率。带故障的动态组开发题 24/24，保留题 5/6。failure-5 故意让 Reporter 给出 999%，结构校验可过，独立评分器根据原文判错。该对照应保持失败。延迟是本机模拟下游单轮数据，不可外推到真实大模型。

在 A 目录执行，输出目录必须尚不存在。

```powershell
$py = '..\..\venv\Scripts\python.exe'
foreach ($mode in 'legacy','fixed','fault') {
  & $py -m evals.run --mode $mode --split all --out ".runtime/repeat-$mode"
}
& $py -m pytest -q -o addopts=
```

2026-12-17 [真实自由规划评测](../evals/reports/online09.json)通过 29/30，含独立验收 6/6。检索与问答为固定 HTTP 替身。compare-4 的查询含空格，模拟器未匹配到连续的语料键，最终拒答。

后续模拟检索与参数评分统一忽略空白。复测 28/30，compare-4 恢复，unknown-1 和 unknown-4 多调用搜索。详见[复测记录](../../../交接/EvidenceLab检索优化复测.md)。

每组输出 summary.json 和逐题 runs.jsonl，后者含输入、实际参数、来源、事件、报告、各评分项和模型分项。真实自由规划入口为 `--mode free --paid`，可加 `--rounds 3 --split dev`，锁定后再选 acceptance。该入口使用配置的真实 Planner、Reporter 与受控语料 HTTP 替身，未授权付费时不运行。planner、rag、reporter 用量缺失记 null。Agent 单价可通过 AGENT_INPUT_COST_PER_MILLION 和 AGENT_OUTPUT_COST_PER_MILLION 配置，需与 RAG 成本币种一致。任何分项未知时总成本未知。
