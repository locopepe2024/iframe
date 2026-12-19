import json
from types import SimpleNamespace

import pytest

from src.apps import platform_reference_catalog as catalog


@pytest.fixture(autouse=True)
def projects(monkeypatch):
    scripts = {episode: SimpleNamespace(id=episode, owner_profile_id='author', series_id='fog',
               characters=[SimpleNamespace(id='captain', name='船员')], props=[SimpleNamespace(id='key')])
               for episode in ('pier', 'one', 'two')}
    series = SimpleNamespace(id='fog', characters=[SimpleNamespace(id='sailor', name='船员')])
    monkeypatch.setattr(catalog, '_worldbook_project', lambda episode: (scripts.get(episode), series))
    return scripts


def test_recheck_project_membership_at_review(tmp_path, projects):
    path = tmp_path / 'manifest.json'

    def submit(binding, owner='author'):
        return catalog.submit_worldbook_candidate(creator_profile_id=owner, series_id='series:fog',
            episode_id='pier', title='雾港夜航', rights_confirmed=True, path=path,
            snapshot={'episodeId':'pier', 'name':'船员', 'leadAsset':json.dumps(binding), 'confirmedLeadAsset':json.dumps(binding)})

    lead = ['pier', 'episode', 'captain', 'pier']
    for invalid in (['one', 'episode', 'captain', 'one'], ['pier', 'episode', 'key', 'pier'],
                    ['pier', 'episode', 'captain', 'two'], ['pier', 'global', 'captain', None]):
        with pytest.raises(ValueError, match='主角色'):
            submit(invalid)
    with pytest.raises(ValueError, match='主角色'):
        submit(lead, 'other')
    item = submit(lead)
    projects['pier'].characters.clear()
    with pytest.raises(ValueError, match='主角色'):
        submit(lead)
    with pytest.raises(ValueError, match='主角色'):
        catalog.promote_resource(item['platform_resource_id'], 'reviewer', item['provenance']['content_sha256'], path)
    assert not catalog.list_resources(path=path)['resources']
    assert submit(['pier', 'series', 'sailor', 'fog'])['status'] == 'candidate'


@pytest.mark.parametrize('asset', [None, ' ', '[]', '["pier","episode","captain","pier"]', '["pier","project","",null]'])
def test_reject_unbound_lead(tmp_path, asset):
    with pytest.raises(ValueError, match='主角色'):
        catalog.submit_worldbook_candidate(creator_profile_id='author', series_id='series:fog', episode_id='pier',
            title='码头', snapshot={'episodeId':'pier', 'leadAsset':asset}, rights_confirmed=True, path=tmp_path/'manifest.json')


def test_regular_account_can_submit_but_candidate_is_private(tmp_path, monkeypatch, projects):
    projects["pier"].owner_profile_id = "player"
    monkeypatch.setattr(catalog, 'publisher_is_authorized', lambda owner: False)
    path = tmp_path / 'manifest.json'
    candidate = catalog.submit_worldbook_candidate(
        creator_profile_id='player', series_id='series:fog', episode_id='pier', title='码头',
        snapshot={'episodeId': 'pier', 'name':'船员', 'confirmedLeadAsset':'["pier","episode","captain","pier"]', 'leadAsset':'["pier","episode","captain","pier"]'}, rights_confirmed=True, path=path,
    )
    assert candidate['status'] == 'candidate'
    assert not catalog.list_resources(path=path)['resources']


def test_incremental_release(tmp_path, monkeypatch):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"schema_version": 1, "resources": []}))
    monkeypatch.setattr(catalog, "publisher_is_authorized", lambda owner: owner == "author")

    def submit(episode, secret, owner="author"):
        return catalog.submit_worldbook_candidate(
            creator_profile_id=owner, series_id="series:fog", episode_id=episode, title="雾港夜航",
            snapshot={"episodeId": episode, "name":"船员", "facts": [secret], 'confirmedLeadAsset':json.dumps([episode,'episode','captain',episode]), 'leadAsset':json.dumps([episode,'episode','captain',episode])}, rights_confirmed=True, path=path,
        )

    def approve(item):
        catalog.promote_resource(item["platform_resource_id"], "reviewer", item["provenance"]["content_sha256"], path)

    with pytest.raises(PermissionError):
        submit("one", "秘密", "")
    first = submit("one", "秘密")
    assert first["provenance"]["rights_confirmed"] is True
    with pytest.raises(ValueError):
        catalog.promote_resource(first["platform_resource_id"], "reviewer", "stale", path)
    assert not catalog.list_resources(path=path)["resources"]
    assert submit("one", "秘密") == first
    approve(first)
    second = submit("two", "私密")
    approve(second)
    update = submit("one", "修订")
    assert [item["status"] for item in catalog._read_manifest(path)["resources"]] == ["active", "active", "candidate"]
    approve(update)
    assert [item["status"] for item in catalog._read_manifest(path)["resources"]] == ["retired", "active", "active"]
    assert "秘密" not in path.read_text()
    assert len(list((tmp_path / "private-worldbooks").glob("*.json"))) == 3
    assert "秘密" not in json.dumps(catalog.list_resources(path=path), ensure_ascii=False)
    candidate = submit("one", "审核专用")
    preview = catalog.list_review_candidates(path=path)["resources"][0]
    assert "审核专用" in preview["worldbook_preview"]
    snapshot = tmp_path / "private-worldbooks" / (candidate["provenance"]["content_sha256"] + ".json")
    snapshot.write_text('{}')
    assert "worldbook_error" in catalog.list_review_candidates(path=path)["resources"][0]
    with pytest.raises(ValueError, match="不一致"):
        approve(candidate)
    snapshot.unlink()
    with pytest.raises(ValueError, match="无法读取"):
        approve(candidate)
    assert len(catalog.list_resources(path=path)["resources"]) == 2
    assert all("worldbook_preview" not in item for item in catalog.list_resources(path=path)["resources"])


def test_author_and_player_restore_separately(tmp_path, monkeypatch):
    import sqlite3
    from src.apps import agent_api

    path = tmp_path / 'manifest.json'
    database = sqlite3.connect(':memory:')
    database.row_factory = sqlite3.Row
    monkeypatch.setattr(agent_api, 'database', lambda: database)
    original = catalog.published_opening
    monkeypatch.setattr(catalog, 'published_opening', lambda episode, pinned: original(episode, pinned, path))
    monkeypatch.setattr(catalog, 'publisher_is_authorized', lambda owner: owner == 'author')
    def release(text):
        item = catalog.submit_worldbook_candidate(creator_profile_id='author', series_id='series:fog', episode_id='pier',
            title='码头', snapshot={'episodeId':'pier', 'confirmedLeadAsset':'["pier","episode","captain","pier"]', 'leadAsset':'["pier","episode","captain","pier"]', 'name':'船员', 'player':'访客', 'greeting':text, 'leadVoice':'voice-old' if text == '你好' else 'voice-new',
            'npcs':[
                {'id':'keeper', 'name':'掌柜', 'present':text == '你好', 'location':'粮铺', 'voiceId':'' if text == '你好' else 'keeper-new',
                 'goal':'核对账目', 'publicGoal':True, 'knowledge':'秘密账簿'},
                {'id':'visitor', 'name':'旅客', 'present':False, 'location':'秘密地点'},
                {'id':'helper', 'name':'伙计', 'present':True, 'goal':'秘密行动'},
            ], 'facts':[
                {'quote':'秘密原文', 'text':'港口有雾', 'public':True},
                {'quote':'船舱', 'text':'秘密地点'},
                {'quote':'钥匙', 'text':'秘密线索', 'public':False},
            ]},
            rights_confirmed=True, path=path)
        catalog.promote_resource(item['platform_resource_id'], 'reviewer', item['provenance']['content_sha256'], path)
        return item['episode_key']

    episode = release('你好')
    from types import SimpleNamespace
    player = SimpleNamespace(owner_profile_id='player')
    author = SimpleNamespace(owner_profile_id='author')

    def open_for(account):
        return agent_api.open_published_game(episode, account, agent_api._tavern_player(account))

    initial = open_for(player)
    assert '秘密' not in str(initial)
    assert initial['facts'] == [{'quote':'港口有雾', 'text':'港口有雾'}]
    keeper, visitor, helper = initial['npcs']
    assert keeper['present'] and keeper['location'] == '粮铺' and keeper['goal'] == '核对账目'
    assert not visitor['present'] and not helper['goal']
    assert initial['leadVoice'] == 'voice-old' and 'leadAsset' not in initial
    slot = 'a' * 64
    state = agent_api.TavernCheckpoint(turns=[{'question':'私密对话', 'reply':'回答', 'emotion':'高兴',
        'choices':['去码头','留在原地'], 'picked':True,
        'exploration':{'location':'粮铺','targets':[{'kind':'person','name':'掌柜','detail':'柜台前','action':'询问掌柜'}]}, 'motivation':{'goal':'等船'}, 'mediaIds':['image_1']}],
        place='原场景', ended=False, timeline=['到达码头'], positions={'钥匙':'甲'})
    saved = agent_api.write_tavern_save(slot, state, ctx=player)
    release('新版')
    resumed = open_for(player)
    assert resumed['id'] == initial['id']
    assert resumed['leadVoice'] == 'voice-new'
    assert resumed['npcs'][0]['voiceId'] == 'keeper-new'
    assert resumed['npcs'][0]['present']
    assert resumed['greeting'] == '你好'
    latest = open_for(author)
    assert latest['greeting'] == '新版' and not latest['npcs'][0]['present']
    assert latest['leadVoice'] == 'voice-new'
    assert agent_api.read_tavern_save(slot, player) == {**saved, 'state':state.model_dump(exclude_none=True)}
    with pytest.raises(agent_api.HTTPException) as missing:
        agent_api.read_tavern_save(slot, author)
    assert missing.value.status_code == 404
    with pytest.raises(agent_api.HTTPException) as switched:
        agent_api.open_published_game(episode, author, agent_api._tavern_player(player))
    assert switched.value.status_code == 409
    database.close()
