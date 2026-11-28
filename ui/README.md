# 成员 C 交互与演示

本目录由成员 C 独立维护。Streamlit 页面、导出、回放与扩展测试均放在本目录；不要修改 engine/ 或 workflow/。

## 任务

- Streamlit 看板：班次时间轴、覆盖与缺口、待回复邀请、模拟回复、审批与借调录入。
- 场景控制台：正常、拒绝顺延、主动顶班超限、无人可用及借调；追加事件和重置。
- 展示持久化恢复状态，导出独立变更单，支持事件回放。
- 变更单包含前后班次、三档成本工时、排序和拦截依据、操作日志。
- 补充重启恢复、审批借调、防重、追加事件失效、异常输入、模型回退测试。

## 对外契约

仅调用根目录 top_level.py 的公开函数；禁止直接修改 JSON、直接调用 app.save 或导入 engine/workflow 私有实现。初期可在本目录创建 mock_client.py 提供符合 shared/CONTRACT.md 的模拟响应。当前 top_level 为契约骨架，会明确返回 NOT_IMPLEMENTED，不代表功能已接通。

## 独立开发

在 feature/ui 分支开发，测试放 ui/tests/，按需创建 ui/requirements.txt。页面入口建议 ui/streamlit_app.py；从仓库根目录启动。回放只读取历史快照，不能修改实时业务状态。
