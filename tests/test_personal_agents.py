import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.apps import personal_agents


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
    assert client.get(second + '/companion').json()['turns'] == []
    from src.apps import agent_api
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
