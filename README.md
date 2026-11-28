# 咖啡店突发请假与动态排班

## 三人协作目录

- `engine/`：成员 A，规则、工时、成本、疲劳度与优化。
- `workflow/`：成员 B，大模型解析、协商、审批与借调。
- `ui/`：成员 C，Streamlit、场景、导出、回放及扩展测试。
- `shared/CONTRACT.md`：统一数据与接口契约，由团队指定集成人维护。
- `top_level.py`：本地演示接口，连接 SQLite 场景、工作流和引擎。

各成员只修改自己的目录，使用 `feature/engine`、`feature/workflow`、`feature/ui` 等独立分支提交 PR。公共文件改动先协商，由集成人统一合并。每人在自己的 clone 中开发，避免共用同一工作目录切换分支。文件夹是协作边界，不是权限隔离；当前未配置 GitHub 分支保护或目录级访问限制。

各目录 README 包含任务及接口职责；详细约定见 [shared/CONTRACT.md](shared/CONTRACT.md)。

Python 3.7+，仅使用标准库，无需安装依赖。当前为单进程、串行操作的 CLI 基础原型。`message` 在配置 `DEEPSEEK_API_KEY` 后调用 DeepSeek 解析自然语言；未配置或调用失败时，有限格式仍按规则解析，缺字段或无法核对的内容不会被自动补全。尚未接入真实消息渠道。复制 `.env.example` 为 `.env` 后填写密钥。

## 本地看板联调

使用 Python 3.12，在仓库根目录安装界面依赖并启动：

```powershell
python -m pip install -r ui/requirements.txt
python -m streamlit run ui/streamlit_app.py
```

点击「以演示店长登录」，提交默认的 07:30–11:30 请假，可模拟员工回复并查看变更单。选择「无人可用与借调」并重新提交请假，可验证审批、跨店校验及确认入班。

看板默认从 SQLite 加载初始排班，在每个浏览器会话中维护演示状态。自然语言请假先显示解析响应、登记 JSON 和时间确认；未配置模型密钥时使用本地规则，配置 `WORKFLOW_LLM_API_KEY` 或 `DEEPSEEK_API_KEY` 后会在预览阶段调用模型。演示状态在退出、重置或进程重启时清除。旧界面模拟客户端可通过环境变量 `SHIXUN_UI_BACKEND=mock` 选择。联调测试入口为 `python -m unittest test_integration -v`。

## 线上部署与维护

在线演示首选 [Streamlit Community Cloud](https://share.streamlit.io/)。选择 GitHub 仓库 Fediory/shixun、分支 main、入口 ui/streamlit_app.py，Advanced settings 选 Python 3.12。依赖固定在 ui/requirements.txt。部署可使用模拟模式，无需设置模型密钥。部署完成后检查应用可匿名打开，再把实际 HTTPS 地址写入网站仓库的 project/shixun/deployment.json。

网站入口位于 https://fediory.com/project/shixun/ 。看板由 ui/ 维护，业务状态与接口由 top_level.py、workflow/ 和 engine/ 维护。前端与业务改动在本仓库联调后发布，GitHub Pages 入口与应用分开更新。

### 启用团队共享排班

Streamlit Community Cloud 的本地文件不保证长期保存。给团队部署时，在 PostgreSQL 中准备一个专用数据库，给应用账号建表以及查询、插入、更新的权限。在应用设置的 **Secrets** 中填写：

```toml
SHIXUN_DATABASE_URL = "postgresql://用户名:密码@主机:5432/数据库名?sslmode=require"
SHIXUN_TEAM_PASSWORD = "一串仅发给团队成员的强口令"
```

首次登录会从仓库内的 SQLite 模拟快照初始化一次。以后打开网页、重新部署或重启服务，都会从 PostgreSQL 读取现有排班。提交请假、同意或拒绝补位、审批和变更单会随排班一起写入。页面轮询版本并在有新修改时刷新，提交旧版本会提示重试。共享模式关闭演示重置，数据库不可用时不会写到会话副本。团队口令控制此演示工作台访问，适用于受信任的实训小组。

本地也可设置 `SHIXUN_SQLITE_PATH=data/shared.sqlite3` 和 `SHIXUN_TEAM_PASSWORD`，验证两个浏览器会话共享同一文件。服务器上使用 PostgreSQL，两个数据库选项只设置一个。连接配置可以使用环境变量或未提交的 `.streamlit/secrets.toml`。

未配置共享数据库时，继续提供独立演示会话。当前保存在各浏览器会话内的临时操作不会迁移到共享数据库。

## 快速开始

在项目目录执行：

```powershell
python app.py reset
python app.py message "小李 2026-11-29 7到11点请假"
python app.py reply EV1 E2 yes
python app.py show
```

也可以结构化提交：`python app.py leave E1 2026-11-29 7 11`。

## 演示场景

每组演示前执行 `python app.py reset`，会覆盖本地模拟状态。

1. 正常补班：按快速开始执行，E2 接受后覆盖缺口。
2. 首选拒绝：提交 E1 请假后，执行 `python app.py reply EV1 E2 no --reason "明早有课"`，再执行 `python app.py reply EV1 E3 yes`。
3. 工时拦截：提交 E1 请假后，输出会显示 E4 加班后 43 小时超过模拟上限 40，即使时薪最低也不进入邀请队列。
4. 极端缺人：E2、E3 依次回复 no，事件进入待店长审批。执行 `python app.py approve EV1 yes` 记录批准借调提案，状态变为待借调落实，缺口仍然保留。
5. 动态追加：E1 请假后，执行 `python app.py leave E2 2026-11-29 7 11`，旧邀请失效，自动改邀 E3。
6. 局部请假：`python app.py leave E1 2026-11-29 8 10`，保留原班次的 7—8 和 10—11，单独补 8—10。

## 数据及模拟规则

- 内置 8 名员工，演示日期固定为 2026-11-29，高峰 7—11 点。
- 逐小时至少 1 名持证资深咖啡师和 2 名兼职，岗位不重复计数。
- 每周上限 40 小时，是实训假设，不代表法律意见。当前单周数据中的 `other_hours` 是本周不受本次调整影响的其他工时，另加当前班次计算总工时。
- 所有人员可用时段默认 7—18，配置位于 `app.py` 的 `seed()`。
- 按技能、可用性、重叠班次、请假和工时筛选，再按补位成本、周总工时、ID 排序。
- 成本仅统计演示日期排班的计划出勤工资，按时薪计算；请假时段不计计划出勤工资，无加班费或请假薪资结算。变更单同时展示替补成本和相对被替换班段的成本差。
- 同意时重新校验；失效/重复回复被拒绝。审批不绕过约束，不自动生成未验证的借调班次。
- `message` 优先调用 DeepSeek，再用代码核对唯一员工姓名、日期和整点时段。姓名必须出现在原文里；明确写出的日期和时间覆盖模型结果。半小时等非整点、缺字段或模型不可用时会追问，或提示改用 `leave`。未配置密钥时，仍支持唯一员工姓名、明确日期或“明天”、整数小时范围。“明天”相对 `--today`，默认是本机日期。

状态、邀请回复、候选排序、排除原因和日志持久化到 `data/state.json`，使用临时文件替换写入。该文件不提交到 Git。基础版本不支持多进程并发写入。

## 验证

```powershell
python -m unittest -v
```

## 后续扩展

命令行 `message` 已接入 DeepSeek 提取结构化事件，并由规则代码最终校验。网页看板、共享数据库和流程审批见上文。旧命令行审批只记录决定，不会自动完成跨店入班。
