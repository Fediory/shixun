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

## 启动当前看板

从项目根目录运行，Python 3.10 或更新版本：

```bash
python -m pip install -r ui/requirements.txt
python -m streamlit run ui/streamlit_app.py
```

打开网页后点击「以演示店长登录」，即可使用本会话的模拟数据。加载「拒绝后顺延」，提交小李 07:00–11:00 的请假，依次点击「拒绝补班」和「同意补班」。点击时间轴上的缺口可跳到对应的待处理事件。补位后，在「今日班表」展开这次变更单即可下载 HTML 单据。在「事件回放」按受影响的排班日期筛选，点击事件标题可展开处理记录和当时班表。

联调时设置环境变量 `SHIXUN_UI_BACKEND=top_level` 后重启 Streamlit。

```bash
python -m unittest -v
python -m unittest discover -s ui/tests -v
```

## 规则引擎联调

本地工作区包含成员 A 的引擎和 SQLite 样例时，演示看板会出现「试排补班」页。默认打开枢纽店 2026-11-28 的样例。可按门店、日期查看班表，选择缺口和候选人，勾选「预览班表和费用」查看重新校验后的班表和三档成本。预览使用内存中的样例，现有演示请假与协商流程仍可从「今日班表」操作。

「今日班表」在标题显示店长所属门店。展开「工资怎么算」可查看当前在岗人员的时薪、计薪时长、小计及三阶段工资。试排页通过 `engine.database.load_demo_state()` 读取 SQLite，并使用引擎的统计范围和计薪时长。
