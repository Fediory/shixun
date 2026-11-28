# 成员 A 规则与优化

本目录由成员 A 独立维护。实现文件、单元测试、合成数据和模型训练代码均放在本目录；不要修改 workflow/ 或 ui/。

## 任务

- 正式工、兼职、实习生与技能资格分开建模，同一时间人员不重复计入多个岗位。
- 多日期与自然周工时，区分已完成工时和未来已排班。
- 保留原排班、请假后未补位、最终排班三档成本和工时。
- 技能、可用性、班次和请假冲突、工时上限硬校验，输出计算依据。
- 用合成数据实现轻量疲劳度预测；评分仅供排序参考，不替代硬约束。
- 有余力再增加 OR-Tools 多人、多缺口联合优化。

## 对外契约

建议公开函数放在 api.py：validate_assignment(state, assignment)、find_candidates(state, gap)、calculate_metrics(state)、solve_gaps(state, gaps)。全部接收和返回可 JSON 序列化的字典；不得修改传入 state，不负责磁盘写入。

校验返回 {"valid": bool, "violations": [{"code": str, "message": str, "evidence": dict}]}。排序结果保留每名候选的成本、工时、疲劳参考和排序理由。完整契约见 ../shared/CONTRACT.md。

## 独立开发

在 feature/engine 分支开发，测试放 engine/tests/，本地依赖清单放 engine/requirements.txt（需要时创建）。使用自有 fixtures，不能写根目录 data/state.json。公共契约变更先协商，再由集成人修改。
