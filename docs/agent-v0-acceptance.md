# Agent v0 验收记录

## 2026-10-29

### 自动化测试

- Agent 全量测试：`47 passed`
- HTTP 工具：连接错误、超时和 5xx 最多重试一次
- 不重试边界：4xx、非法 JSON 和 schema 不匹配
- Trace 写入使用同目录临时文件加原子替换

### 真实四工具链路

- Trace：`data/runtime/runs/run_9f921a255a35.json`
- 运行状态：`completed`
- EvidenceLab collection：`default`
- 工具顺序：
  `rag_search -> rag_answer -> calculator -> save_note`
- 四个工具状态：全部 `succeeded`
- 报告：`completed`，4 条 finding，3 条 EvidenceLab citation
- 笔记：`note_b794e20a8851`
- 运行错误：0

### 可复现命令

先启动 EvidenceLab：

```powershell
cd E:\LearningForOffer\projects\evidence-lab
..\..\venv\Scripts\python.exe -m uvicorn app.main:app `
  --host 127.0.0.1 --port 8000
```

再启动固定验收：

```powershell
cd E:\LearningForOffer\projects\evidence-research-agent
..\..\venv\Scripts\python.exe .\verify_fixed_chain.py `
  --evidence-url http://127.0.0.1:8000 `
  --collection default
```

验收脚本会检查运行状态、工具顺序、步骤状态、报告 citation、
笔记文件是否存在，以及落盘 Trace 是否与运行响应一致。
