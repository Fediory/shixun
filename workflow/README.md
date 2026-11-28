# 成员 B 解析与业务流程

本目录由成员 B 独立维护。实现文件、单元测试和模拟模型响应均放在本目录；不要修改 engine/ 或 ui/。

## 任务

- 大模型解析自然语言，缺字段时追问；超时或错误时支持结构化输入。
- 拒绝后顺延，同意前调用 engine 最新校验。
- 新请假或班次变化时刷新关联邀请，处理请求幂等和过期、失效回复。
- 无候选时生成应急提案并转审批。
- 跨店人员录入与原门店排班检查，确认并通过校验后才入班。

## 对外契约

`api.py` 提供 `parse_leave_message(message, context)`、`transition(state, command, engine_api)`。解析返回结构化字段、缺失字段和追问；转换返回新的 state 和统一结果，不直接写磁盘。`engine_api` 由集成层注入，测试时可用 mock，不导入 engine 内部实现。

### LLM 配置与调用

`llm_client.py` 提供标准库实现的 OpenAI-compatible `/chat/completions` 客户端。解析器优先使用 `context['model_client']`；未显式注入时，如果配置了 `WORKFLOW_LLM_API_KEY`、`OPENAI_API_KEY` 或 `DEEPSEEK_API_KEY`，会自动读取环境变量创建客户端。支持的配置包括：

- `WORKFLOW_LLM_API_KEY`（优先）、`OPENAI_API_KEY` 或 `DEEPSEEK_API_KEY`
- `WORKFLOW_LLM_BASE_URL`、`OPENAI_BASE_URL` 或 `DEEPSEEK_BASE_URL`（仅有 DeepSeek 密钥时默认 `https://api.deepseek.com`）
- `WORKFLOW_LLM_MODEL`、`OPENAI_MODEL` 或 `DEEPSEEK_MODEL`（DeepSeek 默认 `deepseek-flash`）
- `WORKFLOW_LLM_TIMEOUT_SECONDS` 或 `DEEPSEEK_TIMEOUT`
- `WORKFLOW_LLM_MAX_TOKENS`

客户端要求模型只返回 JSON 字段，解析器仍会对员工、日期、时间和缺失字段做二次校验。调用 DeepSeek 时关闭思考模式。未配置密钥时不发起网络请求；调用超时、HTTP 错误或非法 JSON 时返回 `NEEDS_INPUT` 和结构化追问；显式设置 `model_required=True` 时返回 `MODEL_UNAVAILABLE`。配置模板见 `.env.example`，真实密钥不能提交到仓库。命令行 `app.py message` 使用 `message_parse.py`，并会读取仓库根目录 `.env` 里的 `DEEPSEEK_API_KEY`。

PowerShell 示例（在当前终端设置，不写入仓库）：

```powershell
$env:WORKFLOW_LLM_API_KEY = "your-key"
$env:WORKFLOW_LLM_BASE_URL = "https://api.openai.com/v1"
$env:WORKFLOW_LLM_MODEL = "gpt-4o-mini"
python -c "from workflow.api import parse_leave_message; print(parse_leave_message('小李明早请假', {'today':'2026-11-28', 'employees':[{'id':'E1','name':'小李'}]}))"
```

批准提案不等于缺口解决。邀请与事件独立维护状态；记录审计日志和当时规则依据。完整契约见 ../shared/CONTRACT.md。

## 独立开发

在 feature/workflow 分支开发，测试放 workflow/tests/，按需创建本目录 requirements.txt。模型密钥使用环境变量，不能提交密钥或真实员工数据。公共契约和持久化入口由集成人维护。
