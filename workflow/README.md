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

批准提案不等于缺口解决。邀请与事件独立维护状态；记录审计日志和当时规则依据。完整契约见 ../shared/CONTRACT.md。

## 独立开发

在 feature/workflow 分支开发，测试放 workflow/tests/，按需创建本目录 requirements.txt。模型密钥使用环境变量，不能提交密钥或真实员工数据。公共契约和持久化入口由集成人维护。
