# iFrame RSI 文字交互测试运行记录 v1

2026-12-21 · 本地/CI 第一轮 L0–L1 回放

## 结果摘要

| 层级 | 命令/范围 | 结果 |
|---|---|---|
| L0 | `tests/test_personal_agents.py`、`tests/test_interview_narrative.py` | 50 passed |
| L1 | `tests/test_agent_chat.py`、`tests/test_agent_facts.py`、`tests/test_personal_agents.py` | 88 passed |
| 前端类型 | `frontend/npm run typecheck` | passed |
| 前端 companion | `frontend/src/__tests__/companion.test.tsx` | 4 passed |
| 格式检查 | `git diff --check` | passed |

## 已覆盖的程序保证

- 会话 revision 过期时拒绝覆盖；
- 相同 session 写入重试保持幂等；
- 不同账户不能读取或修改助理会话和记忆；
- 临时记忆开关关闭时不返回记忆召回结果；
- 空历史返回 `no_history`；
- 无匹配、已确认和有候选分别返回结构化 reason；
- 候选来源必须来自用户原话，助理回复不能作为来源；
- 记忆来源、来源引用和助理范围不匹配时拒绝保存；
- 重复保存返回冲突，不产生重复记忆；
- 删除后的记忆不再被召回；
- 话题暂停、拒绝追问、澄清关闭和叙事状态恢复通过现有回归。

## 尚未完成的验证

以下项目仍需要专门的浏览器或生产回放，不能由本轮单元/API 测试代替：

- `P0-02`：授权关闭后迟到整理任务在真实部署中的拒绝；
- `P0-07`：真实 API 并发下的 `412` 冲突和数据库不覆盖；
- `P0-09`：session/revision 切换后迟到表达结果丢弃；
- `P0-11`：未确认的候选不会进入长期记忆的浏览器端回放；
- `P1-01`：刷新后的日期显示、时区和历史排序；
- `P1-02`：先写临时会话原话再查询“刚才提到哪里”；
- `P1-13`：日记草稿仅使用用户原话，并验证消息数量上限；
- 生产 `iframe` 上的 backend/static/source revision 一致性和 rollback smoke。

## 结论

当前状态保持为 `text-rsi-shadow`，不能升级为 `text-rsi-passed`。自动化 L0–L1 基线通过，但生产文字 smoke、并发冲突、迟到结果和浏览器端临时记忆链仍未完成。

本轮未修改 Talking 工作区，也未执行生产部署。
