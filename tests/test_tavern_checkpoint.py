from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.apps.agent_api import TavernCheckpoint, read_tavern_save, write_tavern_save


def test_tavern_saved_progress_is_scoped_and_versioned(tmp_path, monkeypatch):
    monkeypatch.setenv('LUMENX_AGENT_DB', str(tmp_path / 'agent.sqlite3'))
    owner = SimpleNamespace(owner_profile_id='one')
    other = SimpleNamespace(owner_profile_id='two')
    slot = 'a' * 64
    body = TavernCheckpoint(turns=[{'question': '登船', 'reply': '', 'messages': ['private']}],
                            place='船上', timeline=[], positions={}, ended=False)
    initial = write_tavern_save(slot, body, ctx=owner)
    with pytest.raises(HTTPException) as missing:
        read_tavern_save(slot, other)
    assert missing.value.status_code == 404
    saved = read_tavern_save(slot, owner)
    assert saved['state']['place'] == '船上'
    assert 'messages' not in saved['state']['turns'][0]
    body.place = '江宁城'
    write_tavern_save(slot, body, initial['version'], owner)
    with pytest.raises(HTTPException) as stale:
        write_tavern_save(slot, body, initial['version'], owner)
    assert stale.value.status_code == 409
    assert read_tavern_save(slot, owner)['state']['place'] == '江宁城'
