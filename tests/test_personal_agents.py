import sqlite3

import pytest
from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.apps import personal_agents


def test_append_preserves_legacy_history_and_rejects_stale_revision(tmp_path):
    import json

    @contextmanager
    def database():
        db = sqlite3.connect(tmp_path / 'legacy.db')
        db.row_factory = sqlite3.Row
        try:
            with db:
                personal_agents.initialize(db)
                yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(personal_agents.routes(database))
    app.dependency_overrides[personal_agents.require_user_context] = lambda: SimpleNamespace(owner_profile_id='demo')
    client = TestClient(app)
    agent = client.post('/instances', json={'name': '测试'}).json()['id']
    legacy = {'question': '以前的消息', 'reply': '好的', 'emotion': '平静', 'created_at': None, 'legacy_id': 42}
    with database() as db:
        db.execute('INSERT INTO companion_sessions VALUES (?,?,?,?,1)',
                   ('demo', agent, json.dumps({'name': '测试'}), json.dumps([legacy])))
    path = '/instances/' + agent + '/companion'
    payload = {'question': '昨天我们聊了什么？', 'revision': 1, 'submission_id': 'legacy-append',
               'local_timezone': 'Asia/Hong_Kong', 'casual': True}
    result = client.post(path + '/turn', json=payload)
    assert result.status_code == 200, result.text
    assert client.post(path + '/turn', json=payload).json() == result.json()
    assert client.post(path + '/turn', json={**payload, 'submission_id': 'stale'}).status_code == 409
    saved = client.get(path).json()
    assert saved['revision'] == 2 and len(saved['turns']) == 2
    assert saved['turns'][0] == legacy


def test_draft_pairs_answers_without_importing_unanswered_assumptions():
    from src.apps.decision_engine import WritingProject

    turns = [{'question': '我问她要微信', 'reply': '她给了微信吗？'},
             {'question': '给了', 'reply': '加了好友之后，你们聊天了吗？', 'created_at': '2026-12-22T00:01:00+08:00'}]
    project = WritingProject(goal='日记', sources={1: '给了'})
    messages = personal_agents.draft_context(turns, 0, project)
    assert [message['role'] for message in messages] == ['assistant', 'user']
    assert '她给了微信吗？' in messages[0]['content']
    assert messages[1]['content'].endswith('给了') and '00:01' in messages[1]['content']
    assert '好友' not in str(messages) and '问她要' not in str(messages)
    assert messages[1]['reply_to'] == messages[0]['source_id']
    isolated = personal_agents.draft_context(turns, 1, project)
    assert len(isolated) == 1 and 'reply_to' not in isolated[0]
    assert isolated[0]['source_id'] == messages[1]['source_id']
    assert not personal_agents.draft_context(turns, 0, project.model_copy(update={'paused': True}))
    for count in (8, 9, 40):
        history = turns + [{'question': str(index), 'reply': '后来呢？'} for index in range(count - 2)]
        recent = personal_agents.draft_context(history, 0, None)
        assert len(recent) <= 16
        assert '我问她要微信' in str(recent)
        assert '给了' in str(recent)


def test_repeated_short_answers_keep_distinct_sources_as_history_moves():
    turns = [{'question': '我问她要微信', 'reply': '她给了微信吗？'},
             {'question': '给了', 'reply': '她也给了地址吗？'},
             {'question': '给了', 'reply': ''}]
    original = personal_agents.draft_context(turns, 0, None)
    first, second = original[2], original[4]
    assert first['source_id'] != second['source_id']
    assert first['reply_to'] == original[1]['source_id']
    assert second['reply_to'] == original[3]['source_id']
    assert first['reply_to'] != second['reply_to']
    turns.extend([{'question': '继续', 'reply': ''}] * 6)
    assert personal_agents.draft_context(turns, 0, None)[:5] == original
    turns[0]['reply'] = '她给了电话号码吗？'
    revised = personal_agents.draft_context(turns, 0, None)
    assert revised[2]['reply_to'] != first['reply_to']
    assert revised[4] == second


def test_local_recall_day_boundaries_and_visibility():
    from datetime import datetime
    from src.apps.interview_policy import Narrative

    now = datetime.fromisoformat('2026-12-22T16:08:00+00:00')
    turns = [{'question': '前天的事', 'created_at': '2026-12-21T15:59:59Z'},
             {'question': '我去了图书馆', 'created_at': '2026-12-21T16:00:00Z', 'reply': '你借了书吗？'},
             {'question': '今天的事', 'created_at': '2026-12-22T16:00:00Z'},
             {'question': '日期未知'}]
    def recall(state):
        return personal_agents.dated_recall('昨天我们聊了什么？', turns, state, 'Asia/Hong_Kong', now)

    answer = recall(Narrative())
    assert '2026-12-22' in answer and '图书馆' in answer
    assert not any(word in answer for word in ('借了书', '前天的事', '今天的事', '日期未知'))
    assert '没找到' in recall(Narrative(history_start=2))
    assert '图书馆' not in recall(Narrative(topics={'阅读': 'blocked'}))


def test_instance_memory_lifecycle(tmp_path, monkeypatch):
    @contextmanager
    def database():
        db = sqlite3.connect(tmp_path / 'agents.sqlite')
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    with database() as db:
        db.execute('CREATE TABLE agent_memory_settings(owner TEXT, enabled INTEGER)')
        db.execute('CREATE TABLE agent_memories(owner TEXT, content TEXT, updated_at REAL)')
        db.execute("INSERT INTO agent_memory_settings VALUES ('first',1)")
        db.execute("INSERT INTO agent_memories VALUES ('first','工作台偏好',1)")
        assert personal_agents.recall(db, 'first', 'default') == ['工作台偏好']
    app = FastAPI()
    app.include_router(personal_agents.routes(database))
    identity = SimpleNamespace(owner_profile_id='first')
    app.dependency_overrides[personal_agents.require_user_context] = lambda: identity
    client = TestClient(app)
    assert client.get('/instances').json() == [{'id': 'default', 'name': '创作助理', 'enabled': True}]
    first, second = ['/instances/' + client.post('/instances', json={'name': '林笺'}).json()['id'] for index in range(2)]
    empty = client.post('/instances', json={'name': '空白'}).json()['id']
    empty_result = client.post('/instances/' + empty + '/memories/extract').json()
    assert empty_result == {'candidates': [], 'reason': 'no_history', 'scanned_turns': 0}
    assert first != second
    snapshot = {'profile': {'name': '林笺', 'voice': 'voice-one'}, 'turns': [
        {'question': '放学去哪？', 'reply': '面馆', 'emotion': '开心'}], 'revision': 0}
    assert client.put(first + '/companion', json=snapshot).json() == {'revision': 1}
    assert client.put(first + '/companion', json=snapshot).status_code == 409
    restored = client.get(first + '/companion').json()
    assert restored['profile']['voice'] == 'voice-one'
    assert restored['turns'] == snapshot['turns']
    plain = '/instances/' + empty + '/companion'
    submission = {**snapshot, 'submission_id': 'turn-one'}
    assert client.put(plain, json=submission).json() == {'revision': 1}
    assert client.put(plain, json=submission).json() == {'revision': 1}
    assert client.put(plain, json={**submission, 'turns': []}).status_code == 409
    assert client.put(plain, json={**submission, 'submission_id': 'other-tab'}).status_code == 409
    assert client.get(plain).json()['turns'] == snapshot['turns']
    check_voice_switch(client, first, second, identity, restored)
    assert client.get(second + '/companion').json()['turns'] == []
    from src.apps import agent_api
    check_draft_generation(client, monkeypatch, agent_api)
    prompts = []

    def classify(body, ctx):
        prompts.append(body.messages[0].content)
        return {'reply': '{"topic":"放学","transition":"follow","mode":"keep","intent":"story","narrating":true,"open_event":true}'}

    monkeypatch.setattr(agent_api, 'tavern_chat', classify)
    plan_path = second + '/companion/plan'
    state = {'current':'放学', 'topics':{'放学':'open'}, 'quiet':True}
    assert client.put(second + '/companion', json={**snapshot, 'narrative':state}).is_success
    assert client.post(plan_path, json={'revision':0,'question':'继续'}).status_code == 409
    assert not prompts
    plan = client.post(plan_path, json={'revision':1,'question':'继续'}).json()
    assert plan['narrative'] == state and '不提问' in plan['guidance']
    assert plan['participation'] == 'silent'
    assert '只听' in plan['guidance'] and '放学' not in plan['guidance']
    assert client.get(second + '/companion').json()['revision'] == 1
    assert client.put(second + '/companion', json={**snapshot, 'revision':1}).is_success
    assert client.get(second + '/companion').json()['narrative'] == state
    retry_plan = client.post(plan_path, json={'revision': 2, 'question': '继续'}).json()
    retry = {**snapshot, 'revision': 2, 'narrative': retry_plan['narrative'],
             'turns': [*snapshot['turns'], {'question': '继续', 'reply': '', 'emotion': '平静'}]}
    assert client.put(second + '/companion', json={**retry, 'narrative': None}).status_code == 412
    assert client.put(second + '/companion', json=retry).json() == {'revision': 3}
    assert client.put(second + '/companion', json=retry).json() == {'revision': 3}
    assert client.put(second + '/companion', json={**retry, 'profile': {'name': '另一份'}}).status_code == 409
    assert client.get(second + '/companion').json()['turns'] == retry['turns']
    assert client.get(first + '/companion').json()['narrative'] is None
    identity.owner_profile_id = 'other'
    assert client.get(second + '/companion').status_code == 404
    identity.owner_profile_id = 'first'
    item = client.post(first + '/memories', json={'content': '学校对面的面馆'}).json()
    assert client.get(first + '/recall').json() == []
    def planned_context(path, question):
        revision = client.get(path + '/companion').json()['revision']
        assert client.post(path + '/companion/plan', json={'revision': revision, 'question': question}).is_success
        return prompts[-1]

    assert '学校对面的面馆' not in planned_context(first, '还记得那家面馆吗？')
    for path in (first, second):
        assert client.put(path + '/memory-settings?enabled=true').is_success
    assert client.get(first + '/recall').json() == ['学校对面的面馆']
    assert '学校对面的面馆' in planned_context(first, '还记得那家面馆吗？')
    assert '学校对面的面馆' not in planned_context(first, '我今天去写信了。')
    assert '学校对面的面馆' not in planned_context(second, '还记得那家面馆吗？')
    assert client.get(second + '/recall').json() == []
    memory = first + '/memories/' + item['id']
    grant = memory + '/grants/' + second.split('/')[-1] + '?revision=1&allow='
    assert client.put(grant + 'true').is_success
    assert client.get(second + '/recall').json() == ['学校对面的面馆']
    assert client.get(second + '/memories').json() == []
    assert client.put(grant + 'false').is_success
    assert client.get(second + '/recall').json() == []
    assert client.put(grant + 'true').is_success
    assert client.put(memory, json={'content': '新地点', 'revision': 1}).is_success
    assert client.put(grant + 'true').status_code == 409
    assert client.get(second + '/recall').json() == []
    snapshot.update(revision=1, turns=[{'question':'我喜欢喝绿茶。','reply':'我喜欢咖啡。','emotion':'平静'}])
    assert client.put(first + '/companion', json=snapshot).is_success
    extraction = client.post(first + '/memories/extract').json()
    assert extraction['reason'] == 'candidates_found'
    proposed = extraction['candidates']
    assert len(proposed) == 1 and '绿茶' in proposed[0]['source_quote']
    assert client.post(second + '/memories', json=proposed[0]).status_code == 422
    assert client.post(first + '/memories', json=proposed[0]).is_success
    assert client.post(first + '/memories', json=proposed[0]).status_code == 409
    assert client.post(first + '/memories/extract').json()['reason'] == 'already_confirmed'
    entry = client.get(first + '/memories').json()[0]
    assert entry['source_quote'] == proposed[0]['source_quote']
    assert client.delete(first + '/memories/' + entry['id']).is_success
    identity.owner_profile_id = 'other'
    assert client.get(first + '/companion').status_code == 404
    assert client.put(first + '/companion', json=snapshot).status_code == 404
    assert client.get(first + '/recall').status_code == 404
    assert client.delete(memory).status_code == 404
    identity.owner_profile_id = 'first'
    assert client.get(first + '/recall').json() == ['新地点']
    assert client.delete(memory).is_success
    assert client.get(first + '/memories').json() == []

    for index in range(31):
        assert client.post(first + '/memories', json={'content': f'写作偏好第{index}条'}).is_success
    assert client.post(first + '/memories', json={'content': '牛肉面馆就在学校对面'}).is_success
    for index in range(31):
        assert client.post(first + '/memories', json={'content': f'绘画风格第{index}条'}).is_success
    query = {'question': '那家面馆在哪儿？'}
    assert client.post(first + '/recall', json=query).json()[0] == '牛肉面馆就在学校对面'
    assert client.post(second + '/recall', json=query).json() == []
    assert client.patch(first + '/memory-settings', json={'enabled': False}).is_success
    assert client.post(first + '/recall', json=query).json() == []


def check_voice_switch(client, first, second, identity, restored):
    path = first + '/companion/voice-mode'
    initial = {'mode': 'cloud', 'mode_epoch': 0}
    assert client.get(path).json() == initial
    hybrid = {'mode': 'hybrid', 'expected_epoch': 0, 'operation_id': 'switch-1',
              'local_ready': True, 'transcript_allowed': True}
    for missing in ('local_ready', 'transcript_allowed'):
        assert client.put(path, json={**hybrid, missing: False}).status_code == 412
    assert client.put(path, json={**hybrid, 'mode': 'offline'}).status_code == 422
    receipt = {'mode': 'hybrid', 'mode_epoch': 1}
    assert client.put(path, json=hybrid).json() == receipt
    assert client.get(second + '/companion/voice-mode').json() == initial
    cloud = {'mode': 'cloud', 'expected_epoch': 1, 'operation_id': 'switch-2'}
    assert client.put(path, json=cloud).status_code == 412
    cloud['audio_allowed'] = True
    assert client.put(path, json={**cloud, 'expected_epoch': 0}).status_code == 409
    assert client.put(path, json={**cloud, 'operation_id': 'switch-1'}).status_code == 409
    assert client.put(path, json=cloud).json() == {'mode': 'cloud', 'mode_epoch': 2}
    assert client.put(path, json=hybrid).json() == receipt
    assert client.get(path).json() == {'mode': 'cloud', 'mode_epoch': 2}
    assert client.post(first + '/companion/voice-offer', json={'epoch': 2, 'sdp': 'invalid'}).status_code == 403
    revoke = {'mode': 'text', 'operation_id': 'end-call', 'expected_epoch': 2}
    assert client.put(path, json={**revoke, 'audio_allowed': True}).status_code == 422
    assert client.put(path, json=revoke).json() == {'mode': 'text', 'mode_epoch': 3}
    assert client.put(path, json=cloud).status_code == 200
    assert client.get(path).json() == {'mode': 'text', 'mode_epoch': 3}
    assert client.get(first + '/companion').json() == restored
    identity.owner_profile_id = 'other'
    assert client.get(path).status_code == 404
    assert client.put(path, json=hybrid).status_code == 404
    identity.owner_profile_id = 'first'


def check_draft_generation(client, monkeypatch, agent_api):
    agent = client.post('/instances', json={'name': '日记'}).json()['id']
    path = '/instances/' + agent + '/companion'
    session = {'revision': 0, 'profile': {'name': '小七'}, 'turns': [
        {'question': '我问她要微信', 'reply': '她给了微信吗？', 'emotion': '平静'},
        {'question': '给了', 'reply': '加了好友后聊什么？', 'emotion': '平静'}]}
    assert client.put(path, json=session).is_success
    calls = []
    payload = {'revision': 1, 'question': '写日记', 'generate_draft': True}

    def model(body, ctx):
        calls.append(body.messages)
        if '第一人称正文' in body.messages[0].content:
            return {'reply': '{"line":"她给了我微信。","emotion":"平静"}', 'finish_reason': 'stop'}
        return {'reply': '{"topic":"微信","transition":"follow","mode":"keep","intent":"draft","floor":"yielded","participation":"reply","narrating":false,"open_event":false}'}

    monkeypatch.setattr(agent_api, 'tavern_chat', model)
    response = client.post(path + '/plan', json=payload)
    assert response.status_code == 200, response.text
    assert response.json()['draft_reply']['line'] == '她给了我微信。'
    assert '她给了微信吗？' in calls[-1][-3].content
    assert calls[-1][-2].content.endswith('给了')
    assert '加了好友' not in str(calls[-1])
    assert client.get(path).json()['revision'] == 1

    def conversation(body, ctx):
        if '一对一日常交流' in body.messages[0].content:
            assert '小七' in body.messages[0].content
            assert '给了' in body.messages[-3].content
            assert body.messages[-1].content == '我刚才说了什么？'
            return {'reply': '{"line":"你说给了。","emotion":"平静"}', 'finish_reason': 'stop'}
        return {'reply': '{"topic":"微信","transition":"follow","mode":"keep","intent":"opinion","floor":"yielded","participation":"reply","narrating":false,"open_event":false}'}

    monkeypatch.setattr(agent_api, 'tavern_chat', conversation)
    ordinary = {'revision': 1, 'question': '我刚才说了什么？', 'generate_reply': True}
    response = client.post(path + '/plan', json=ordinary)
    assert response.is_success, response.text
    assert '你说给了' in response.json()['generated_reply']
    assert client.get(path).json()['revision'] == 1

    other = client.post('/instances', json={'name': '单轮'}).json()['id']
    target = '/instances/' + other + '/companion'
    assert client.put(target, json=session).is_success
    request = {**ordinary, 'submission_id': 'ordinary-1'}
    cancelled = {**request, 'submission_id': 'stopped'}
    assert client.post(target + '/turn/cancel', json=cancelled).json() == {'cancelled': True}
    assert client.post(target + '/turn', json=cancelled).status_code == 410

    def stop_during_generation(body, ctx):
        if '一对一日常交流' in body.messages[0].content:
            assert client.post(target + '/turn/cancel', json=running).json() == {'cancelled': True}
        return conversation(body, ctx)

    running = {**request, 'submission_id': 'running'}
    monkeypatch.setattr(agent_api, 'tavern_chat', stop_during_generation)
    assert client.post(target + '/turn', json=running).status_code == 410
    assert client.get(target).json()['revision'] == 1
    monkeypatch.setattr(agent_api, 'tavern_chat', conversation)
    def fenced_model(body, ctx):
        result = conversation(body, ctx)
        return {**result, 'reply': '```JSON\n' + result['reply'] + '\n```'}

    monkeypatch.setattr(agent_api, 'tavern_chat', fenced_model)
    from src.apps.cognitive_tools import RelationshipSignal
    signal = RelationshipSignal(kind='respect', reason='尊重你的决定')
    monkeypatch.setattr('src.apps.interview_policy.appraise', lambda *_: signal)
    result = client.post(target + '/turn', json=request)
    assert client.post(target + '/turn/cancel', json=request).json() == {'cancelled': False}
    assert result.is_success, result.text
    assert result.json()['turn']['reply'] == '你说给了。'
    assert result.json()['turn']['relationship'] == signal.model_dump()
    assert result.json()['revision'] == 2
    monkeypatch.setattr(agent_api, 'tavern_chat', lambda *_: pytest.fail('重复生成'))
    assert client.post(target + '/turn', json=request).json() == result.json()
    assert client.post(target + '/turn', json={**request, 'question': '别的内容'}).status_code == 409
    restored = client.get(target).json()
    assert len(restored['turns']) == 3
    assert restored['last_submission_id'] == request['submission_id']
    assert restored['turns'][-1]['relationship'] == signal.model_dump()
    assert '_last_save' not in restored['profile']
    monkeypatch.setattr(agent_api, 'tavern_chat', model)
    diary = client.post(target + '/turn', json={'question': '写日记', 'revision': 2, 'submission_id': 'draft-2'})
    assert diary.is_success, diary.text
    assert diary.json()['turn']['reply'] == '她给了我微信。'
    assert client.get(target).json()['revision'] == 3

    def selected_model(body, ctx):
        content = body.messages[-1].content
        assert '她给了微信吗？' in content and '给了' in content
        assert '加了好友' not in content and '我问她要微信' not in content
        return {'reply': '她给了我微信。'}

    monkeypatch.setattr(agent_api, 'tavern_chat', selected_model)
    selection = {'revision': 1, 'messages': [1, 2]}
    assert client.post(path + '/diary', json=selection).json() == {'draft': '她给了我微信。'}
    assert client.post(path + '/diary', json={**selection, 'revision': 0}).status_code == 422
    assert client.post(path + '/diary', json={**selection, 'revision': 2}).status_code == 409
    assert client.post(path + '/diary', json={**selection, 'messages': [1]}).status_code == 422
    assert client.post(path + '/diary', json={**selection, 'messages': [40]}).status_code == 412
    assert client.get(path).json()['revision'] == 1

    from datetime import datetime, timedelta, timezone
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    diary_agent = client.post('/instances', json={'name': '回顾'}).json()['id']
    dated_path = '/instances/' + diary_agent + '/companion'
    seed = {**session, 'turns': [{**session['turns'][0], 'created_at': yesterday}]}
    assert client.put(dated_path, json=seed).is_success
    monkeypatch.setattr(agent_api, 'tavern_chat', lambda *_: pytest.fail('日期查询不应调用云端模型'))
    query = {'revision': 1, 'question': '昨天我们聊了什么？', 'submission_id': 'recall-test', 'local_timezone': 'UTC'}
    answer = client.post(dated_path + '/turn', json=query)
    assert answer.is_success, answer.text
    assert '我问她要微信' in answer.json()['turn']['reply']
    assert client.post(dated_path + '/turn', json=query).json() == answer.json()
    assert len(client.get(dated_path).json()['turns']) == 2

    from pathlib import Path
    import os
    if model_dir := os.getenv('IFRAME_VOICE_REPLAY_DIR'):
        from tests.voice_recall_replay import replay
        replay(client, dated_path, Path(model_dir))

    def concurrent_model(body, ctx):
        if '第一人称正文' in body.messages[0].content:
            assert client.put(path, json={**session, 'revision': 1}).is_success
        return model(body, ctx)

    monkeypatch.setattr(agent_api, 'tavern_chat', concurrent_model)
    assert client.post(path + '/plan', json=payload).status_code == 409
