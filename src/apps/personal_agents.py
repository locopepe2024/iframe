import unicodedata
import json
import re
from contextlib import contextmanager
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .identity import UserContext, require_user_context


MEMORY_RULES = (("preference", r"(?:我喜欢|我爱|我最喜欢)([^。！？\n]{1,80})"), ("profile", r"(?:我叫|我的名字是)([^。！？\n]{1,40})"), ("date", r"(?:我的生日是|生日是)([^。！？\n]{1,40})"))


def _memory_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"\s+", "", normalized).rstrip("。！？.!?；;，,")


def _duplicate_memory(rows, content: str, quote: str = "", exclude_id: str = "") -> bool:
    keys = {_memory_key(value) for value in (content, quote) if value.strip()}
    return any(row["id"] != exclude_id and keys.intersection(
        {_memory_key(row["content"]), _memory_key(row["source_quote"])}) for row in rows)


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
    db.execute('''CREATE TABLE IF NOT EXISTS personal_memory_sources (
        owner TEXT NOT NULL, agent TEXT NOT NULL, memory TEXT NOT NULL,
        message TEXT NOT NULL, quote TEXT NOT NULL, category TEXT NOT NULL,
        PRIMARY KEY(owner,agent,memory))''')
    db.execute('''CREATE TABLE IF NOT EXISTS personal_memory_grants (
        owner TEXT NOT NULL, agent TEXT NOT NULL, memory TEXT NOT NULL,
        target TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(owner, agent, memory, target))''')


    db.execute('''CREATE TEMP VIEW IF NOT EXISTS scoped_agent_memory AS
        SELECT owner, 'default' AS reader, content, updated_at AS recency FROM agent_memories
        UNION ALL SELECT owner, agent, content, rowid FROM personal_memories
        UNION ALL SELECT mem.owner, grants.target, mem.content, mem.rowid
        FROM personal_memories mem JOIN personal_memory_grants grants
        ON grants.owner=mem.owner AND grants.agent=mem.agent AND grants.memory=mem.id
        AND grants.revision=mem.revision WHERE grants.target != 'default' ''')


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


def recall(db, owner, agent, question=''):
    if not instance(db, owner, agent)['enabled']:
        return []
    initialize(db)
    rows = db.execute('''SELECT content FROM scoped_agent_memory
        WHERE owner=? AND reader=? ORDER BY recency DESC''', (owner, agent)).fetchall()
    if question:
        from .agent_facts import _recall_terms
        terms = _recall_terms(question[:500])
        if terms:
            rows.sort(key=lambda row: len(terms & _recall_terms(row[0])), reverse=True)
    return [row[0] for row in rows[:30]]


def decision_memories(db, owner, agent, question):
    from .agent_facts import _recall_terms
    terms = _recall_terms(question[:500])
    if not terms:
        return []
    return [content for content in recall(db, owner, agent, question)
            if terms & _recall_terms(content)][:3]


class RecallQuery(BaseModel):
    question: str = Field(max_length=4000)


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


from .decision_engine import CharacterContext, Intention, Interest, Temperament, WritingProject


class CompanionTurn(BaseModel):
    temperament: Temperament | None = None
    question: str = Field(min_length=1, max_length=4000)
    reply: str = Field(max_length=32000)
    emotion: str = Field(max_length=80)
    relationship: dict | None = None
    feeling: str | None = Field(default=None, max_length=80)
    motivation: dict[str, str] | None = Field(default=None, max_length=3)


class NarrativeSnapshot(BaseModel):
    history_start: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)
    project: WritingProject | None = None
    temperament: Temperament | None = None
    personality_key: str | None = Field(default=None, max_length=64)
    awaiting_finish: bool = Field(default=False, exclude_if=lambda value: not value)
    parked: list[Interest] = Field(default_factory=list, max_length=8, exclude_if=lambda value: not value)
    refused: dict[str, list[str]] = Field(default_factory=dict, max_length=256, exclude_if=lambda value: not value)
    pending_association: dict[str, str | int] | None = None
    cooldowns: dict[str, Annotated[int, Field(ge=1, le=8)]] = Field(default_factory=dict, max_length=8, exclude_if=lambda value: not value)
    interests: list[Interest] = Field(default_factory=list, max_length=4, exclude_if=lambda value: not value)
    deferred: int = Field(default=0, ge=0, le=3, exclude_if=lambda value: value == 0)
    last_behavior: Literal['listen', 'comfort', 'share', 'ask'] | None = None
    pending: Intention | None = None
    topics: dict[Annotated[str, Field(min_length=1, max_length=80)], Literal['active', 'open', 'closed', 'paused', 'blocked']] = Field(default_factory=dict, max_length=256)
    current: str = Field(default='', max_length=80)
    quiet: bool = False


class NarrativeRequest(BaseModel):
    character: CharacterContext | None = None
    revision: int = Field(ge=0)
    question: str = Field(min_length=1, max_length=4000)


class CompanionSession(BaseModel):
    narrative: NarrativeSnapshot | None = None
    profile: CompanionProfile
    turns: list[CompanionTurn] = Field(max_length=2000)
    revision: int = Field(ge=0)


class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class MemoryText(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


class ConfirmMemory(MemoryText):
    source_session_id: str = ''
    source_message_id: str = ''
    source_quote: str = ''
    category: str = ''


class MemorySwitch(BaseModel):
    enabled: bool


def saved_rows(db, owner, agent):
    return [dict(row) for row in db.execute('''SELECT mem.id,mem.content,mem.revision,
        COALESCE(src.quote,'') AS source_quote,src.message AS source_message_id,src.category
        FROM personal_memories mem LEFT JOIN personal_memory_sources src
        ON src.owner=mem.owner AND src.agent=mem.agent AND src.memory=mem.id
        WHERE mem.owner=? AND mem.agent=? ORDER BY mem.rowid DESC''', (owner, agent))]


def proposals(db, owner, agent):
    row = db.execute('SELECT turns FROM companion_sessions WHERE owner=? AND agent=?', (owner, agent)).fetchone()
    if not row:
        return []
    saved = saved_rows(db, owner, agent)
    turns = json.loads(row[0])
    items = []
    for index in reversed(range(len(turns))):
        text = turns[index]['question']
        for category, pattern in MEMORY_RULES:
            match = re.search(pattern, text)
            if not match:
                continue
            quote = match.group(0).strip()[:300]
            if not quote or _duplicate_memory(saved, quote, quote):
                continue
            if any(_memory_key(item['content']) == _memory_key(quote) for item in items):
                continue
            items.append(dict(content=quote, category=category, source_session_id=agent,
                              source_message_id=str(index), source_quote=quote))
            if len(items) == 3:
                return items
    return items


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

    @router.get('/{agent}/memory-settings')
    def read_settings(agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            return instance(db, owner, agent)

    @router.patch('/{agent}/memory-settings')
    def patch_settings(agent: str, body: MemorySwitch, owner=Depends(account)):
        return settings(body.enabled, agent, owner)

    @router.post('/{agent}/memories/extract')
    def extract(agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            return {'candidates': proposals(db, owner, agent)}

    @router.put('/{agent}/memory-settings')
    def settings(enabled: bool, agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            db.execute('UPDATE personal_agents SET enabled=? WHERE owner=? AND id=?', (enabled, owner, agent))
            return instance(db, owner, agent)

    @router.get('/{agent}/memories')
    def memories(agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            return saved_rows(db, owner, agent)

    @router.post('/{agent}/recall')
    def related(agent: str, body: RecallQuery, owner=Depends(account)):
        with connection(owner, agent) as db:
            return recall(db, owner, agent, body.question)

    @router.get('/{agent}/recall')
    def context(agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            return recall(db, owner, agent)

    @router.post('/{agent}/memories')
    def remember(body: ConfirmMemory, agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            content = body.content.strip()
            if not content:
                raise HTTPException(422, '请输入记忆内容')
            memory = uuid4().hex
            db.execute('BEGIN IMMEDIATE')
            saved = saved_rows(db, owner, agent)
            if len(saved) >= 100 or _duplicate_memory(saved, content, body.source_quote):
                raise HTTPException(409, '记忆重复或已达上限')
            if body.source_quote or body.source_session_id or body.source_message_id or body.category:
                if body.model_dump() not in proposals(db, owner, agent):
                    raise HTTPException(422, '请重新提取记忆并核对来源')
                db.execute('INSERT INTO personal_memory_sources VALUES (?,?,?,?,?,?)',
                           (owner, agent, memory, body.source_message_id, body.source_quote, body.category))
            db.execute('INSERT INTO personal_memories(owner,agent,id,content) VALUES (?,?,?,?)',
                       (owner, agent, memory, content))
            return {'id': memory, 'content': content, 'revision': 1}

    @router.patch('/{agent}/memories/{memory}')
    @router.put('/{agent}/memories/{memory}')
    def revise(memory: str, body: MemoryRevision, agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            content = body.content.strip()
            if not content:
                raise HTTPException(422, '请输入记忆内容')
            db.execute('BEGIN IMMEDIATE')
            if _duplicate_memory(saved_rows(db, owner, agent), content, exclude_id=memory):
                raise HTTPException(409, '记忆重复')
            result = db.execute('''UPDATE personal_memories SET content=?, revision=revision+1
                WHERE owner=? AND agent=? AND id=? AND revision=?''', (content, owner, agent, memory, body.revision))
            if not result.rowcount:
                raise HTTPException(409, '记忆已变更，请刷新后重试')
            return {'id': memory, 'content': content, 'revision': body.revision + 1}

    @router.delete('/{agent}/memories/{memory}')
    def forget(memory: str, agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            args = (owner, agent, memory)
            db.execute('DELETE FROM personal_memory_sources WHERE owner=? AND agent=? AND memory=?', args)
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
            profile = json.loads(row[0])
            narrative = profile.pop('_narrative', None)
            return {'profile': profile, 'turns': json.loads(row[1]), 'revision': row[2], 'narrative': narrative}

    @router.post('/{agent}/companion/plan')
    def plan(agent: str, body: NarrativeRequest, ctx: UserContext = Depends(require_user_context)):
        from dataclasses import asdict
        from .agent_api import TavernRequest, tavern_chat
        from .interview_policy import EXAMPLES, Narrative

        session = load_chat(agent, ctx.owner_profile_id)
        if session['revision'] != body.revision:
            raise HTTPException(409, '请重新打开助理')
        saved = session.get('narrative') or {}
        state = Narrative(**dict(NarrativeSnapshot.model_validate(saved)))
        turns = [part for turn in session['turns'] for part in (turn['question'], turn['reply'])]
        with connection(ctx.owner_profile_id, agent) as db:
            memories = decision_memories(db, ctx.owner_profile_id, agent, body.question)

        def complete(system, history):
            messages = [{'role': 'system', 'content': system}]
            messages.extend({'role': ('user', 'assistant')[index % 2], 'content': text}
                            for index, text in enumerate(history) if text)
            return tavern_chat(TavernRequest(messages=messages), ctx)['reply']

        try:
            updated, decision = state.advance([*turns, body.question], complete, session['profile'].get('personality', ''), body.character, memories=memories)
            snapshot = NarrativeSnapshot(**asdict(updated))
        except (ValueError, AttributeError, TypeError, KeyError) as error:
            raise HTTPException(502, '未能识别本轮话题') from error
        return {'narrative': snapshot.model_dump(exclude_none=True), 'guidance': updated.guidance(decision, EXAMPLES),
                'relationship': decision.relationship, 'project_draft': decision.intent == 'draft',
                'chat_start': updated.project.chat_start if updated.project else updated.history_start,
                'decision_trace': {'scores': decision.scores, 'behavior': decision.behavior,
                                   'score_skip': decision.score_skip, 'awaiting_finish': updated.awaiting_finish,
                                   'remaining': len(updated.interests)},
                'recalled': decision.recalled if decision.intent != 'draft' and decision.participation in ('ack', 'reply') else [],
                'participation': decision.participation, 'floor': decision.floor, 'turn_reason': decision.turn_reason}

    @router.put('/{agent}/companion')
    def save_chat(agent: str, body: CompanionSession, owner=Depends(account)):
        name = body.profile.name.strip()
        if not name:
            raise HTTPException(422, '请填写助理名称')
        with connection(owner, agent) as db:
            payload = body.profile.model_dump()
            if body.narrative is not None:
                payload['_narrative'] = body.narrative.model_dump(exclude_none=True)
            elif body.revision:
                previous = db.execute('SELECT profile FROM companion_sessions WHERE owner=? AND agent=? AND revision=?',
                                      (owner, agent, body.revision)).fetchone()
                if previous and '_narrative' in (saved := json.loads(previous[0])):
                    payload['_narrative'] = saved['_narrative']
            profile = json.dumps(payload, ensure_ascii=False)
            turns = json.dumps([turn.model_dump(exclude_none=True) for turn in body.turns], ensure_ascii=False)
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
