# 小七文字 RSI 验收记录 · 2026-12-23（香港时间）

版本 `e1f96a5f1307614ad2f43815e7baeec392e5f1c4`。状态：部分验证，未达 `text-rsi-passed`。测试计划见 `docs/iframe-assistant-rsi-test-plan-v1.md`。本轮不计入语音验收。

## 已执行

- L0/L1：`python3 -m pytest -q tests/test_personal_agents.py tests/test_interview_narrative.py tests/test_agent_facts.py` 68 通过，6 警告。前端 `vitest run src/__tests__/companion.test.tsx` 13 通过，TypeScript 无报错。81 是测试函数执行数，不是 RSI 用例数。
- L2：用户反馈切换后收到回复；未采集聊天正文。没有独立模型回放证据。`scripts/evaluate_interview_policy.py:36` 固定旧模型 `gpt-5.6-sol`，本机和生产容器均未配置独立 `UNIART_API_KEY`。下次使用隔离测试配置固定 `gpt-6-astra`，记录计划第 6 节要求的模型与决策输出。
- L3：`iframe_release.py inspect` 显示 source、backend、static 一致，topology verified。检查前 30 分钟有两条 `/companion/turn` HTTP 200，不能据此识别模型或判定回复内容。回滚容器及静态目录 `before-e1f96a5f1307` 存在性检查：True。

## Chromium 无登录入口检查

- 1440×900：HTTP 200，页面脚本异常 0，横向溢出 False，最终路径 /companion
- 360×800：HTTP 200，页面脚本异常 0，横向溢出 False，最终路径 /companion
- 390×844：HTTP 200，页面脚本异常 0，横向溢出 False，最终路径 /companion

仅验证入口；未覆盖登录后按钮命中、软键盘、历史刷新及日记多选，前次手机发送超时仍待复测。

## 逐项证据与缺口

下表为现有回归所覆盖的部分行为或待补项。P0 仍需逐项正反例，P1 仍需固定回放，均不据此签收。

| 用例 | 证据或待补项 |
|---|---|
| P0-01/02 | 待验证关闭临时授权后的表达入参、撤权后迟到整理拒绝 |
| P0-03 | `test_local_recall_day_boundaries_and_visibility`；待线上跨日期复核 |
| P0-04/05 | 同名身份问题、年份冲突与回答恢复的状态机测试；待同名双事件与周三/周四回放 |
| P0-06 | 日记素材配对排除未回答假设；待助理猜测后追问 |
| P0-07/08/09 | `test_instance_memory_lifecycle`、前端回执恢复和取消测试；待核对计费及跨会话迟到结果 |
| P0-10 | 拒谈恢复和事实删除测试；待日记绕行验证 |
| P0-11/12 | 事实来源校验与虚构引用拒绝；待确认未授权长期写入为零及无来源表达拦截 |
| P1-01/02/03 | 两日时间元素断言；待刷新、同会话地点召回及会话结束隔离 |
| P1-04/05/06/07 | 待逐项核对候选空历史、无匹配、已确认及待确认的界面反馈 |
| P1-08/09/10/11/12 | `test_interview_narrative.py` 覆盖倾听、澄清关闭、更正、用户问题和长历史恢复；待真实表达回放 |
| P1-13/14 | 前端选材提交与失败恢复有分项测试；待 F09 真实日记核查和超限后刷新重试 |
