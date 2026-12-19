import json
from contextlib import contextmanager
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .identity import UserContext, require_user_context


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS companion_sessions (
        owner TEXT NOT NULL, agent TEXT NOT NULL, profile TEXT NOT NULL,
        turns TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(owner, agent))''')
    db.execute('''CREATE TABLE IF NOT EXISTS personal_agents (
        owner TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(owner, id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS personal_memories (
        owner TEXT NOT NULL, agent TEXT NOT NULL, id TEXT NOT NULL,
        content TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY(owner, agent, id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS personal_memory_grants (
        owner TEXT NOT NULL, agent TEXT NOT NULL, memory TEXT NOT NULL,
        target TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(owner, agent, memory, target))''')


def instance(db, owner, agent):
    if agent == 'default':
        row = db.execute('SELECT enabled FROM agent_memory_settings WHERE owner=?', (owner,)).fetchone()
        return {'id': agent, 'name': '创作助理', 'enabled': bool(row and row[0])}
    row = db.execute('SELECT name, enabled FROM personal_agents WHERE owner=? AND id=?',
                     (owner, agent)).fetchone()
    if not row:
        raise HTTPException(404, '助理不存在')
    return {'id': agent, 'name': row[0], 'enabled': bool(row[1])}


def create_instance(db, owner, name):
    name = name.strip()
    if not name:
        raise HTTPException(422, '请填写助理名称')
    agent = uuid4().hex
    db.execute('INSERT INTO personal_agents(owner,id,name) VALUES (?,?,?)', (owner, agent, name))
    return instance(db, owner, agent)


def recall(db, owner, agent):
    if not instance(db, owner, agent)['enabled']:
        return []
    if agent == 'default':
        return [row[0] for row in db.execute(
            'SELECT content FROM agent_memories WHERE owner=? ORDER BY updated_at DESC LIMIT 30', (owner,))]
    return [row[0] for row in db.execute('''SELECT content FROM personal_memories AS mem
        WHERE mem.owner=? AND (mem.agent=? OR EXISTS (
            SELECT 1 FROM personal_memory_grants AS grant_row
            WHERE grant_row.owner=mem.owner AND grant_row.agent=mem.agent
            AND grant_row.memory=mem.id AND grant_row.revision=mem.revision AND grant_row.target=?))
        ORDER BY mem.rowid DESC LIMIT 30''', (owner, agent, agent))]


def change_grant(db, owner, agent, memory, target, revision, allow):
    instance(db, owner, agent)
    instance(db, owner, target)
    if 'default' in (agent, target) or agent == target:
        raise HTTPException(422, '请选择另一位个人助理')
    if not allow:
        db.execute('DELETE FROM personal_memory_grants WHERE owner=? AND agent=? AND memory=? AND target=?',
                   (owner, agent, memory, target))
        return
    result = db.execute('''INSERT OR REPLACE INTO personal_memory_grants(owner,agent,memory,target,revision)
        SELECT owner,agent,id,?,revision FROM personal_memories
        WHERE owner=? AND agent=? AND id=? AND revision=?''', (target, owner, agent, memory, revision))
    if not result.rowcount:
        raise HTTPException(409, '记忆已变更，请刷新后重试')


class CompanionProfile(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    background: str = Field(default='', max_length=8000)
    knowledge: str = Field(default='', max_length=16000)
    personality: str = Field(default='', max_length=8000)
    voice: str = Field(default='', max_length=512)
    mood: str = Field(default='平静', max_length=80)


class CompanionTurn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    reply: str = Field(min_length=1, max_length=32000)
    emotion: str = Field(max_length=80)


class CompanionSession(BaseModel):
    profile: CompanionProfile
    turns: list[CompanionTurn] = Field(max_length=2000)
    revision: int = Field(ge=0)


class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class MemoryText(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


class MemoryRevision(MemoryText):
    revision: int = Field(ge=1)


def routes(database):
    router = APIRouter(prefix='/instances')

    @contextmanager
    def connection(owner, agent=None):
        with database() as db:
            initialize(db)
            if agent is not None:
                if agent == 'default':
                    raise HTTPException(422, '请在创作工作台管理默认助理记忆')
                instance(db, owner, agent)
            yield db

    def account(ctx: UserContext = Depends(require_user_context)):
        return ctx.owner_profile_id

    @router.get('')
    def listing(owner=Depends(account)):
        with connection(owner) as db:
            rows = db.execute('SELECT id,name,enabled FROM personal_agents WHERE owner=? ORDER BY rowid', (owner,))
            return [instance(db, owner, 'default')] + [
                {'id': row[0], 'name': row[1], 'enabled': bool(row[2])} for row in rows]

    @router.post('')
    def create(body: AgentCreate, owner=Depends(account)):
        with connection(owner) as db:
            return create_instance(db, owner, body.name)

    @router.put('/{agent}/memory-settings')
    def settings(enabled: bool, agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            db.execute('UPDATE personal_agents SET enabled=? WHERE owner=? AND id=?', (enabled, owner, agent))
            return instance(db, owner, agent)

    @router.get('/{agent}/memories')
    def memories(agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            return [dict(row) for row in db.execute('''SELECT id,content,revision FROM personal_memories
                WHERE owner=? AND agent=? ORDER BY rowid DESC''', (owner, agent))]

    @router.get('/{agent}/recall')
    def context(agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            return recall(db, owner, agent)

    @router.post('/{agent}/memories')
    def remember(body: MemoryText, agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            content = body.content.strip()
            if not content:
                raise HTTPException(422, '请输入记忆内容')
            memory = uuid4().hex
            db.execute('INSERT INTO personal_memories(owner,agent,id,content) VALUES (?,?,?,?)',
                       (owner, agent, memory, content))
            return {'id': memory, 'content': content, 'revision': 1}

    @router.put('/{agent}/memories/{memory}')
    def revise(memory: str, body: MemoryRevision, agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            content = body.content.strip()
            if not content:
                raise HTTPException(422, '请输入记忆内容')
            result = db.execute('''UPDATE personal_memories SET content=?, revision=revision+1
                WHERE owner=? AND agent=? AND id=? AND revision=?''', (content, owner, agent, memory, body.revision))
            if not result.rowcount:
                raise HTTPException(409, '记忆已变更，请刷新后重试')
            return {'id': memory, 'content': content, 'revision': body.revision + 1}

    @router.delete('/{agent}/memories/{memory}')
    def forget(memory: str, agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            args = (owner, agent, memory)
            db.execute('DELETE FROM personal_memory_grants WHERE owner=? AND agent=? AND memory=?', args)
            db.execute('DELETE FROM personal_memories WHERE owner=? AND agent=? AND id=?', args)
            return {'deleted': True}

    @router.put('/{agent}/memories/{memory}/grants/{target}')
    def grant(memory: str, target: str, revision: int, allow: bool, agent: str,
              owner=Depends(account)):
        with connection(owner, agent) as db:
            change_grant(db, owner, agent, memory, target, revision, allow)
            return {'allowed': allow}

    @router.get('/{agent}/companion')
    def load_chat(agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            row = db.execute('SELECT profile,turns,revision FROM companion_sessions WHERE owner=? AND agent=?',
                             (owner, agent)).fetchone()
            if not row:
                return {'profile': {'name': instance(db, owner, agent)['name']}, 'turns': [], 'revision': 0}
            return {'profile': json.loads(row[0]), 'turns': json.loads(row[1]), 'revision': row[2]}

    @router.put('/{agent}/companion')
    def save_chat(agent: str, body: CompanionSession, owner=Depends(account)):
        name = body.profile.name.strip()
        if not name:
            raise HTTPException(422, '请填写助理名称')
        with connection(owner, agent) as db:
            profile = body.profile.model_dump_json()
            turns = json.dumps([turn.model_dump() for turn in body.turns], ensure_ascii=False)
            if body.revision == 0:
                result = db.execute('INSERT OR IGNORE INTO companion_sessions VALUES (?,?,?,?,1)',
                                    (owner, agent, profile, turns))
            else:
                result = db.execute('''UPDATE companion_sessions SET profile=?,turns=?,revision=revision+1
                    WHERE owner=? AND agent=? AND revision=?''', (profile, turns, owner, agent, body.revision))
            if not result.rowcount:
                raise HTTPException(409, '对话已在其他页面更新，请重新打开助理')
            db.execute('UPDATE personal_agents SET name=? WHERE owner=? AND id=?', (name, owner, agent))
            return {'revision': body.revision + 1}

    return router
