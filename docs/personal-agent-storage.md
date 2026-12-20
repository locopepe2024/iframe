# 个人 Agent 实例与记忆存储设计

2026-12-20 · 设计原型，非生产迁移脚本。对应 [个人 Agent 需求 5.3](virtual-companion-spec.md#53-创作工作台与伴侣统一记忆工具按使用场景限定读写)。

## 以一次切换说明数据边界

用户在伴侣会话里告诉林笺「日记写朴素些」。确认时保存一条双方约定，创建者是该会话中的林笺，适用用途为日记，初始可见范围只有她的伴侣场景。工作台选中同一个林笺会新建会话并沿用身份。只有用户明确授权项目甲使用该偏好时，才为当前版本增加工作台、林笺、项目甲这组访问记录。项目乙和另一个同名林笺不能读。工作台只获得偏好文本，原话和消息定位仍需原会话读取权限。

## 写入与召回契约

- 创建助理：账户来自服务端认证，实例 ID 由服务端生成。默认助理按账户唯一，复制模板生成新 ID。档案按账户与实例保存版本、音色和性格；心境、关系和待办另存，不把聊天摘要当作完整人格。
- 开启会话：验证助理和项目权限后固定实例、场景和项目。切换时创建新会话。空项目只匹配无项目会话，绝非通配符。客户端只给出目标，会话范围不可用请求正文覆盖。
- 记忆确认：候选绑定来源消息、原话片段、归属、用途和版本。事务内重新校验用户原话、来源会话、确认人和版本，以账户、候选 ID 为幂等键写入正式记录和初始可见范围。没有授权记录时默认不可用。
- 归属校验：用户偏好指向本人，角色自身和双方约定指向来源实例，项目事实指向来源项目，任务只活在任务上下文。项目事实由项目成员权限与助理可见范围共同决定，切换助理时重新核对，私人资料不会随项目成员关系自动公开。
- 读取：用登录账户与会话解析范围，检查助理开关、项目成员资格、用途和授权有效期，再做排序、截断或向量查询。确认记忆和事实召回都必须先筛选来源。若旧事实无法定位来源则留在旧工作台，禁止用账户全库结果补空。工具返回的是可引用内容，不自动授予原会话访问权。
- 修订和撤销：按期望版本更新，冲突要求刷新。修订时递增版本并在同一事务续签原生范围，旧共享引用自动失效。撤销只删除目标引用，删除原文则清除关联授权。同步更新授权代次，按来源失效摘要和缓存，重试任务在取材、调用和结果展示前重查。已保存作品单独管理。

## SQLite 最小验证模型

下列 SQL 只验证账户、实例、会话与版本化可见范围。视图是候选集，调用方还须绑定账户、会话和用途。生产接入补充来源约束、成员权限、候选确认、开关、到期、任务状态与授权审计，不能将视图直接暴露为 API。

~~~sql
PRAGMA foreign_keys=ON;
CREATE TABLE personal_agents(
 owner TEXT NOT NULL, agent TEXT NOT NULL, name TEXT NOT NULL,
 is_default INTEGER NOT NULL DEFAULT 0 CHECK(is_default IN (0,1)),
 PRIMARY KEY(owner,agent));
CREATE UNIQUE INDEX one_default ON personal_agents(owner) WHERE is_default=1;
CREATE TABLE agent_contexts(
 owner TEXT NOT NULL, session TEXT NOT NULL, agent TEXT NOT NULL,
 surface TEXT NOT NULL CHECK(surface IN ('studio','companion')),
 project TEXT NOT NULL DEFAULT '', PRIMARY KEY(owner,session),
 FOREIGN KEY(owner,agent) REFERENCES personal_agents(owner,agent),
 CHECK(surface='studio' OR project=''));
CREATE TABLE memory_entries(
 owner TEXT NOT NULL, entry TEXT NOT NULL, origin TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('user','self','pair','project','task')),
 subject TEXT NOT NULL, purpose TEXT NOT NULL, body TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>0),
 PRIMARY KEY(owner,entry), FOREIGN KEY(owner,origin) REFERENCES agent_contexts(owner,session));
CREATE TABLE memory_access(
 owner TEXT NOT NULL, entry TEXT NOT NULL, revision INTEGER NOT NULL,
 agent TEXT NOT NULL, surface TEXT NOT NULL, project TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(owner,entry,agent,surface,project),
 FOREIGN KEY(owner,entry) REFERENCES memory_entries(owner,entry) ON DELETE CASCADE,
 FOREIGN KEY(owner,agent) REFERENCES personal_agents(owner,agent));
CREATE VIEW permitted_memory AS
 SELECT ctx.owner,ctx.session,mem.entry,mem.body,mem.purpose FROM agent_contexts ctx
 JOIN memory_access access ON access.owner=ctx.owner AND access.agent=ctx.agent
 AND access.surface=ctx.surface AND access.project=ctx.project
 JOIN memory_entries mem ON mem.owner=access.owner AND mem.entry=access.entry
 AND mem.revision=access.revision WHERE mem.kind!='task';
~~~

## 旧工作台迁移和回退

1. 在现有 Agent 数据库旁增表。先为旧账户创建唯一默认实例；会话和开关沿用原值，未开启的账户保持关闭。按原会话恢复已有项目归属，不能推断时保留原工作台私有范围。
2. 使用原记忆 ID 和来源会话映射，保存消息 ID、引用、时间及分类。缺失来源单独计数并保留在旧路径。分账户事务执行，唯一键只处理同一旧记录的重放；已迁移后删除的记录用迁移流水防止重建。
3. 对照 src/apps/agent_api.py 的 agent_memories 和 src/apps/agent_facts.py 的 recall_for_chat。先并行比较默认助理的可见 ID、开关、删除联动和事实来源，不重复注入提示词。迁移覆盖数加未映射数须等于原记录数。新实例不进入旧账户级查询。
4. 按账户切换读写；灰度阶段仅默认助理的兼容记录在同一事务维护旧格式。回退时仅恢复默认助理旧路径，保留新实例数据并暂停其读写，不把私人内容合并到旧表。

## 验证记录

已在内存 SQLite 用两个账户、每账户两位同名林笺和一位默认助理验证：重复建默认助理与重复导入模拟旧记录不增加副本；相同会话 ID 跨账户隔离；私人偏好授权给项目甲后，项目乙不可用；撤销不影响私人原件；版本变化使旧共享失效；删原件级联清除授权。

待接入后验证：真实旧库迁移及回退、两个召回分支的最终模型输入、并发确认和撤销、用户失去项目权限后的异步任务恢复。
