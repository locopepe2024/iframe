# 小七文字回归计划与记录 · 2026-12-23

基线 `3af60c79`，仅文字。按 [RSI](../iframe-assistant-rsi-test-plan-v1.md) 执行风险优先的子集。每次先跑本地虚构对话，再复核真实模型与浏览器。任一 P0 失败或缺少正反例，都不签署完整验收。

| 阶段 | 操作与判断标准 | 基线结果 |
| --- | --- | --- |
| 保存、恢复 | 带关系信号发送，重复同一提交、用旧版本重发并重新读取；只增加一轮，旧版本不能覆盖 | 本地接口回归通过 |
| 记忆 | 询问昨天的内容、给出冲突年份；只取有日期的原话，冲突等待澄清 | 本地相关用例通过 |
| 话轮 | 从已要求听完的快照开始，模拟模型错误提议 opinion、yielded、reply；故事结束动作、引语、未讲完、叙述引子继续等待，两种主动邀请才回复 | 首测 5/6；“你知道吗，那时台下还有个人。”提前回复。扩展到 8 例，增加相同开头后的继续讲述与明确邀请 |
| 人格和页面 | 固定抽样对比温和、直爽，核对拒绝调侃；运行 companion 与 tavern 组件测试 | 本地候选与组件通过，不代表模型正文 |
| 线上复核 | 用隔离测试会话发送、刷新、核对单条记录；两个人格各回放同一故事，检查插话、无依据道歉、重复开场 | 待执行，未使用私人会话 |

基线后端 74 项、前端 93 项。复现命令：

```sh
python3 -m pytest -q tests/test_personal_agents.py tests/test_interview_narrative.py tests/test_agent_facts.py tests/test_communication_skills.py
npm --prefix frontend test -- --run companion tavern
```
