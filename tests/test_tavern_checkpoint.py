from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.apps.agent_api import TavernCheckpoint, read_tavern_save, write_tavern_save


def test_tavern_saved_progress_is_scoped_and_versioned(tmp_path, monkeypatch):
    monkeypatch.setenv('LUMENX_AGENT_DB', str(tmp_path / 'agent.sqlite3'))
    owner = SimpleNamespace(owner_profile_id='one')
    other = SimpleNamespace(owner_profile_id='two')
    slot = 'a' * 64
    letter = {'kind': 'letter', 'title': '密信', 'body': '桥头见。'}
    scene = {'location': '粮铺', 'targets': [{'kind': 'item', 'name': '麻袋', 'detail': '有字', 'action': '查看麻袋'}],
             'finding': '袋口有印记', 'openQuestion': '是谁留下的？'}
    event = {'kind': 'test', 'reason': '玩家承认用传言试探'}
    body = TavernCheckpoint(turns=[{'question': '登船', 'reply': '', 'emotion': '愤怒', 'feeling': '担忧', 'relationship': event, 'storyObject': letter, 'exploration': scene, 'messages': ['private']}],
                            place='船上', timeline=[], positions={}, ended=False)
    body.turns[0] = type(body.turns[0])(**{**body.turns[0].model_dump(), 'motivation': {'goal': '核对账目', 'concern': ''}})
    initial = write_tavern_save(slot, body, ctx=owner)
    with pytest.raises(HTTPException) as missing:
        read_tavern_save(slot, other)
    assert missing.value.status_code == 404
    saved = read_tavern_save(slot, owner)
    assert saved['state']['place'] == '船上'
    assert 'messages' not in saved['state']['turns'][0]
    assert saved['state']['turns'][0]['storyObject'] == letter
    assert saved['state']['turns'][0]['relationship'] == event
    assert saved['state']['turns'][0]['motivation']['goal'] == '核对账目'
    assert saved['state']['turns'][0]['motivation']['concern'] == ''
    assert saved['state']['turns'][0]['feeling'] == '担忧'
    assert saved['state']['turns'][0]['emotion'] == '愤怒'
    assert saved['state']['turns'][0]['exploration'] == scene
    body.turns[0].choices = ['留在船上', '去码头']
    body.turns.append(type(body.turns[0])(question='去码头', reply='走吧。', picked=True))
    body.place = '江宁城'
    write_tavern_save(slot, body, initial['version'], owner)
    with pytest.raises(HTTPException) as stale:
        write_tavern_save(slot, body, initial['version'], owner)
    assert stale.value.status_code == 409
    turns = read_tavern_save(slot, owner)['state']['turns']
    assert turns[0]['choices'] == ['留在船上', '去码头']
    assert turns[1]['picked'] is True
    assert read_tavern_save(slot, owner)['state']['place'] == '江宁城'
