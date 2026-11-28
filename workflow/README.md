# 成员 B 解析与业务流程

本目录由成员 B 独立维护。实现文件、单元测试和模拟模型响应均放在本目录；不要修改 engine/ 或 ui/。

## 任务

- 大模型解析自然语言，缺字段时追问；超时或错误时支持结构化输入。
- 拒绝后顺延，同意前调用 engine 最新校验。
- 新请假或班次变化时刷新关联邀请，处理请求幂等和过期、失效回复。
- 无候选时生成应急提案并转审批。
- 跨店人员录入与原门店排班检查，确认并通过校验后才入班。

## 对外契约

建议 api.py 提供 parse_leave_message(message, context)、transition(state, command, engine_api)。解析返回结构化字段、缺失字段和追问；转换返回新的 state 和统一结果，不直接写磁盘。engine_api 由集成层注入，测试时可用 mock，不导入 engine 内部实现。

`parse_leave_message` 已调用 DeepSeek。`context` 提供 `today` 和 `employees`（只需 `id`、`name`）。模型只负责提议字段；姓名必须出现在原文中，明确日期和整点时段以原文为准。缺字段返回 `NEEDS_INPUT` 并追问。密钥缺失、超时或返回无法解析时返回 `MODEL_UNAVAILABLE`，不补造员工、日期或时间。有限格式仍可由规则解析。`draft_invitation` 生成邀请文案，模型改写人选或调用失败时使用固定模板。

密钥放在环境变量或仓库根目录 `.env`（可从 `.env.example` 复制）。使用 `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com`）、`DEEPSEEK_MODEL`（默认 `deepseek-flash`）和 `DEEPSEEK_TIMEOUT`。不要提交密钥。本目录只用 Python 标准库。

批准提案不等于缺口解决。邀请与事件独立维护状态；记录审计日志和当时规则依据。完整契约见 ../shared/CONTRACT.md。

## 独立开发

在 feature/workflow 分支开发，测试放 workflow/tests/，按需创建本目录 requirements.txt。模型密钥使用环境变量，不能提交密钥或真实员工数据。公共契约和持久化入口由集成人维护。
